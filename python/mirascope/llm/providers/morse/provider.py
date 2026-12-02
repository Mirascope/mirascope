"""Morse provider implementation."""

from typing import ClassVar

from ..openai.completions.base_provider import BaseOpenAICompletionsProvider


class MorseProvider(BaseOpenAICompletionsProvider):
    """Provider for Morse's OpenAI-compatible API.

    Inherits from BaseOpenAICompletionsProvider with Morse-specific configuration:
    - Uses Morse's API endpoint (https://inference.trymorse.ai/v1)
    - Requires MORSE_API_KEY

    Morse is a private inference API whose catalog includes uncensored
    open-weight models alongside standard ones. Model names are sent as-is after
    the "morse/" prefix, keeping their own vendor prefix (e.g.
    "morse/z-ai/glm-5.3-flash-uncensored" is sent as
    "z-ai/glm-5.3-flash-uncensored"). These are open-weight models, so no OpenAI
    feature info is applied.

    Usage:
        ```python
        from mirascope import llm

        @llm.call("morse/z-ai/glm-5.3-flash-uncensored")
        def my_prompt():
            return [llm.messages.user("Hello!")]
        ```
    """

    id: ClassVar[str] = "morse"
    default_scope: ClassVar[str | list[str]] = "morse/"
    default_base_url: ClassVar[str | None] = "https://inference.trymorse.ai/v1"
    api_key_env_var: ClassVar[str] = "MORSE_API_KEY"
    api_key_required: ClassVar[bool] = True
    provider_name: ClassVar[str | None] = "Morse"

    def _model_name(self, model_id: str) -> str:
        """Strip 'morse/' prefix from model ID for the Morse API."""
        return model_id.removeprefix("morse/")
