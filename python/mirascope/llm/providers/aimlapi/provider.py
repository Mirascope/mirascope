"""AI/ML API provider implementation."""

from __future__ import annotations

from typing import ClassVar

from ..openai.completions._utils import (
    CompletionsModelFeatureInfo,
    feature_info_for_openai_model,
)
from ..openai.completions.base_provider import BaseOpenAICompletionsProvider
from ..openai.model_id import model_name as openai_model_name


class AIMLAPIProvider(BaseOpenAICompletionsProvider):
    """Provider for AI/ML API's OpenAI-compatible Chat Completions API.

    Uses AIMLAPI_API_KEY and https://api.aimlapi.com/v1 by default.
    Both can be overridden with the api_key and base_url parameters.

    Prefix an AI/ML API model ID with "aimlapi/" to select this provider.
    Only this routing prefix is removed, so vendor prefixes such as "openai/"
    remain part of the model ID sent to the API.

    Example:
        ```python
        from mirascope import llm

        @llm.call("aimlapi/openai/gpt-4.1-mini")
        def greet():
            return "Hello!"
        ```
    """

    id: ClassVar[str] = "aimlapi"
    default_scope: ClassVar[str | list[str]] = "aimlapi/"
    default_base_url: ClassVar[str | None] = "https://api.aimlapi.com/v1"
    api_key_env_var: ClassVar[str] = "AIMLAPI_API_KEY"
    api_key_required: ClassVar[bool] = True
    provider_name: ClassVar[str | None] = "AI/ML API"

    def _model_name(self, model_id: str) -> str:
        """Strip only the 'aimlapi/' prefix from the model ID."""
        return model_id.removeprefix("aimlapi/")

    def _model_feature_info(self, model_id: str) -> CompletionsModelFeatureInfo:
        """Return OpenAI feature info for openai/* models, empty info otherwise."""
        model_name = self._model_name(model_id)
        if model_name.startswith("openai/"):
            return feature_info_for_openai_model(openai_model_name(model_name, None))
        return CompletionsModelFeatureInfo()
