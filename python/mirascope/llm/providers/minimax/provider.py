"""MiniMax provider implementation."""

from typing import ClassVar

from ..openai.completions._utils.feature_info import CompletionsModelFeatureInfo
from ..openai.completions.base_provider import BaseOpenAICompletionsProvider
from .model_id import model_name


class MiniMaxProvider(BaseOpenAICompletionsProvider):
    """Provider for MiniMax's OpenAI-compatible API.

    Inherits from BaseOpenAICompletionsProvider with MiniMax-specific configuration:
    - Uses MiniMax's API endpoint (https://api.minimax.io/v1)
    - Requires MINIMAX_API_KEY

    Suggested models:
    - MiniMax-M3.1-Flash
    - MiniMax-M4 (low, medium, high, xhigh, or max reasoning effort)
    - MiniMax-M3

    Explicit legacy and custom model IDs are also accepted.

    Usage:
        ```python
        from mirascope import llm

        @llm.call("minimax/MiniMax-M3.1-Flash")
        def my_prompt():
            return [llm.messages.user("Hello!")]
        ```
    """

    id: ClassVar[str] = "minimax"
    default_scope: ClassVar[str | list[str]] = "minimax/"
    default_base_url: ClassVar[str | None] = "https://api.minimax.io/v1"
    api_key_env_var: ClassVar[str] = "MINIMAX_API_KEY"
    api_key_required: ClassVar[bool] = True
    provider_name: ClassVar[str | None] = "MiniMax"

    def _model_feature_info(self, model_id: str) -> CompletionsModelFeatureInfo:
        if model_name(model_id) == "MiniMax-M4":
            return CompletionsModelFeatureInfo(
                audio_support=False, interleaved_reasoning=True
            )
        return super()._model_feature_info(model_id)

    def _model_name(self, model_id: str) -> str:
        """Strip 'minimax/' prefix from model ID for MiniMax API."""
        return model_name(model_id)
