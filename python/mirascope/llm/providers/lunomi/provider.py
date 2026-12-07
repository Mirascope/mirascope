"""Lunomi provider implementation."""

from __future__ import annotations

from typing import ClassVar

from ..openai.completions._utils import CompletionsModelFeatureInfo
from ..openai.completions.base_provider import BaseOpenAICompletionsProvider


class LunomiProvider(BaseOpenAICompletionsProvider):
    """Provider for Lunomi's OpenAI-compatible API.

    Inherits from BaseOpenAICompletionsProvider with Lunomi-specific
    configuration:
    - Uses Lunomi's API endpoint (`https://api.lunomi.io/v1`)
    - Requires `LUNOMI_API_KEY`

    Usage:
        Use the "lunomi/" prefix for Lunomi models:

        ```python
        from mirascope import llm

        @llm.call("lunomi/deepseek-v4.1-flash-uncensored")
        def my_prompt():
            return [llm.messages.user("Hello!")]
        ```
    """

    id: ClassVar[str] = "lunomi"
    default_scope: ClassVar[str | list[str]] = []
    default_base_url: ClassVar[str | None] = "https://api.lunomi.io/v1"
    api_key_env_var: ClassVar[str] = "LUNOMI_API_KEY"
    api_key_required: ClassVar[bool] = True
    provider_name: ClassVar[str | None] = "Lunomi"

    def _model_name(self, model_id: str) -> str:
        """Strip 'lunomi/' prefix from model ID for the Lunomi API."""
        return model_id.removeprefix("lunomi/")

    def _model_feature_info(self, model_id: str) -> CompletionsModelFeatureInfo:
        """Return default OpenAI-compatible feature info for Lunomi models."""
        return CompletionsModelFeatureInfo(strict_support=True)
