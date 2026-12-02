"""
LLM（Large Language Model）関連のサービス
Gemini APIとの連携を管理
"""

import os

# プロジェクトルートからインポート
import sys
from typing import Any, AsyncGenerator, Dict, List, Optional, Union

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI

try:  # Ollama Cloud は OpenAI 互換 API 経由で利用
    from langchain_openai import ChatOpenAI  # type: ignore
except ImportError:  # pragma: no cover - オプショナル依存
    ChatOpenAI = None  # type: ignore

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from compliant_api_manager import CompliantAPIManager
from config import Config
from utils.gemini_models import DEFAULT_GEMINI_MODEL, FALLBACK_GEMINI_MODELS, supports_sampling_parameters
from utils.helpers import message_text


class LLMService:
    """LLM連携を管理するサービス"""

    # 提供終了したモデルの接頭辞（-001 などの固定版も含めて置き換える）
    DEPRECATED_MODEL_PREFIXES = (
        "gemini-pro",
        "gemini-1.",
        "gemini-2.0-",
        "gemini-2.5-flash-preview",
        "gemini-2.5-flash-lite-preview",
        "gemini-2.5-pro-preview",
    )

    # 廃止されたモデルと代替モデルのマッピング
    DEPRECATED_MODELS = {
        name: DEFAULT_GEMINI_MODEL
        for name in (
            "gemini-pro",
            "gemini-pro-vision",
            "gemini-1.0-pro",
            "gemini-1.0-pro-vision",
            "gemini-1.5-flash",
            "gemini-1.5-pro",
            "gemini-2.0-flash",
            "gemini-2.0-flash-lite",
        )
    }

    # 利用可能なGeminiモデル（実際のAPI応答に基づく）
    AVAILABLE_MODELS = [model.split("/", 1)[1] for model in FALLBACK_GEMINI_MODELS]

    def __init__(self, config: Optional[Config] = None):
        """
        LLMServiceの初期化

        Args:
            config: 設定オブジェクト（オプション）
        """
        self.config = config or Config()
        self.api_key_manager = CompliantAPIManager()
        self.models = {}
        self.default_temperature = self.config.DEFAULT_TEMPERATURE

    @classmethod
    def resolve_deprecated_gemini_model(cls, model_name: str) -> str:
        """提供終了した Gemini モデルを移行先に置き換える。"""
        gemini_name = model_name.removeprefix("gemini/")
        if gemini_name in cls.DEPRECATED_MODELS or gemini_name.startswith(cls.DEPRECATED_MODEL_PREFIXES):
            return DEFAULT_GEMINI_MODEL
        return model_name

    def create_gemini_llm(self, model_name: str = DEFAULT_GEMINI_MODEL) -> ChatGoogleGenerativeAI:
        """
        LangChainのGemini Chat modelインスタンス生成
        廃止されたモデルを自動的に代替モデルに置き換える

        Args:
            model_name: 使用するモデル名

        Returns:
            ChatGoogleGenerativeAI: LangChainのGeminiモデルインスタンス
        """
        try:
            # 廃止されたモデルの場合は代替モデルに置き換え
            original_model = model_name
            model_name = self.resolve_deprecated_gemini_model(model_name)
            if model_name != original_model:
                print(f"Model '{original_model}' is deprecated. Using '{model_name}' instead.")

            # APIキーマネージャーからキーを取得
            current_api_key = self.api_key_manager.get_api_key()

            # モデルインスタンスを作成
            sampling = {"temperature": self.default_temperature} if supports_sampling_parameters(model_name) else {}
            llm = ChatGoogleGenerativeAI(
                model=model_name,
                google_api_key=current_api_key,
                streaming=True,
                **sampling,
            )

            # 使用回数を記録
            self.api_key_manager.record_successful_request(current_api_key)

            return llm

        except Exception as e:
            # エラーを記録
            self.api_key_manager.record_failed_request(current_api_key, e)
            print(f"Error creating Gemini LLM: {str(e)}")
            raise

    # Ollama Cloud のデフォルトエンドポイント（OpenAI互換API）
    OLLAMA_DEFAULT_BASE_URL = "https://ollama.com/v1"

    def create_ollama_llm(self, model_name: str):
        """
        Ollama Cloud（OpenAI互換API）経由の LLM インスタンスを生成。

        Args:
            model_name: ollama/プレフィックスを除いたモデル名（例: "gemma4:31b-cloud"）

        Returns:
            ChatOpenAI: LangChain の ChatOpenAI インスタンス（base_url=Ollama Cloud）

        Raises:
            RuntimeError: langchain_openai 未インストール / OLLAMA_API_KEY 未設定
        """
        if ChatOpenAI is None:
            raise RuntimeError("langchain-openai is not installed. " "Install with: pip install langchain-openai")

        api_key = (os.environ.get("OLLAMA_API_KEY") or "").strip()
        if not api_key:
            # what/why/how 形式のエラー
            raise RuntimeError(
                "OLLAMA_API_KEY is not set. "
                "Ollama Cloud モデル (ollama/*) の初期化には API キーが必須です。 "
                "https://ollama.com/settings/keys で発行し .env の OLLAMA_API_KEY に設定してください。"
            )

        base_url = (os.environ.get("OLLAMA_BASE_URL") or self.OLLAMA_DEFAULT_BASE_URL).strip()

        return ChatOpenAI(
            model=model_name,
            api_key=api_key,
            base_url=base_url,
            temperature=self.default_temperature,
            streaming=True,
        )

    def initialize_llm(self, model_name: str):
        """
        モデル名に基づいて適切なLLMを初期化（Gemini / Ollama Cloud を振り分け）

        Args:
            model_name: 使用するモデル名
                - "gemini/..." / "gemini-..." → ChatGoogleGenerativeAI
                - "ollama/..."                 → ChatOpenAI (Ollama Cloud)

        Returns:
            LangChain BaseChatModel の具象インスタンス
        """
        try:
            # Ollama Cloud プレフィックス
            if model_name.startswith("ollama/"):
                ollama_model = model_name.replace("ollama/", "", 1)
                return self.create_ollama_llm(ollama_model)

            # Gemini 経路（既存）
            if model_name.startswith("gemini/"):
                model_name = model_name.replace("gemini/", "")

            return self.create_gemini_llm(model_name)
        except Exception as e:
            print(f"Error in initialize_llm: {str(e)}")
            raise

    def get_or_create_model(self, model_name: str):
        """
        モデルを取得または作成（キャッシュ機能付き）

        Args:
            model_name: 使用するモデル名

        Returns:
            LangChain BaseChatModel の具象インスタンス（Gemini / Ollama）
        """
        if model_name not in self.models:
            self.models[model_name] = self.initialize_llm(model_name)
        return self.models[model_name]

    async def stream_chat_response(
        self,
        message: str,
        history: List[Dict[str, str]],
        model_name: str = DEFAULT_GEMINI_MODEL,
        system_prompt: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        """
        チャットレスポンスをストリーミングで生成

        Args:
            message: ユーザーからのメッセージ
            history: 会話履歴
            model_name: 使用するモデル名
            system_prompt: システムプロンプト（オプション）

        Yields:
            str: レスポンスのチャンク
        """
        try:
            # モデルを取得
            llm = self.get_or_create_model(model_name)

            # メッセージ履歴を構築
            messages = self._build_messages(history, message, system_prompt)

            # ストリーミングレスポンスを生成
            accumulated_response = ""
            async for chunk in llm.astream(messages):
                text = message_text(chunk)
                if text:
                    accumulated_response += text
                    yield text

            # レスポンスが空の場合はエラー
            if not accumulated_response:
                yield "申し訳ございません。応答の生成に失敗しました。"

        except Exception as e:
            print(f"Error in stream_chat_response: {str(e)}")
            yield f"エラーが発生しました: {str(e)}"

    def _build_messages(
        self,
        history: List[Dict[str, str]],
        current_message: str,
        system_prompt: Optional[str] = None,
    ) -> List[Union[SystemMessage, HumanMessage, AIMessage]]:
        """
        LangChain用のメッセージリストを構築

        Args:
            history: 会話履歴
            current_message: 現在のメッセージ
            system_prompt: システムプロンプト

        Returns:
            List: LangChainメッセージのリスト
        """
        messages = []

        # システムプロンプトがある場合は追加
        if system_prompt:
            messages.append(SystemMessage(content=system_prompt))

        # 履歴からメッセージを構築
        for entry in history:
            if isinstance(entry, dict):
                if "human" in entry:
                    messages.append(HumanMessage(content=entry["human"]))
                if "ai" in entry:
                    messages.append(AIMessage(content=entry["ai"]))

        # 現在のメッセージを追加
        messages.append(HumanMessage(content=current_message))

        return messages

    def invoke_sync(
        self,
        messages_or_prompt: Union[str, List],
        model_name: str = DEFAULT_GEMINI_MODEL,
        extract_content: bool = True,
    ) -> Union[str, Any]:
        """
        同期的にLLMを呼び出す（後方互換性のため）

        Args:
            messages_or_prompt: プロンプトまたはメッセージリスト
            model_name: 使用するモデル名
            extract_content: レスポンスからコンテンツを抽出するか

        Returns:
            Union[str, Any]: レスポンス
        """
        try:
            llm = self.get_or_create_model(model_name)
            response = llm.invoke(messages_or_prompt)

            if extract_content and hasattr(response, "content"):
                return message_text(response)
            return response
        except Exception as e:
            print(f"Error in invoke_sync: {str(e)}")
            raise

    def get_available_models(self) -> List[str]:
        """
        利用可能なモデルのリストを返す

        Returns:
            List[str]: 利用可能なモデル名のリスト
        """
        return self.AVAILABLE_MODELS.copy()

    def cleanup(self):
        """
        リソースのクリーンアップ
        """
        self.models.clear()
