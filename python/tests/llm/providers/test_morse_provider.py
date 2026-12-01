"""Tests for MorseProvider."""

import json
from collections.abc import Iterator

import httpx
import pytest

from mirascope import llm
from mirascope.llm.providers.morse import MorseProvider
from mirascope.llm.providers.openai.completions._utils import (
    CompletionsModelFeatureInfo,
)


class _InspectableMorseProvider(MorseProvider):
    def model_name(self, model_id: str) -> str:
        return self._model_name(model_id)

    def model_feature_info(self, model_id: str) -> CompletionsModelFeatureInfo:
        return self._model_feature_info(model_id)


def test_morse_provider_initialization() -> None:
    """Test MorseProvider initialization with api_key."""
    provider = MorseProvider(api_key="test-api-key")
    assert provider.id == "morse"
    assert provider.default_scope == "morse/"
    assert "morse" in llm.providers.KNOWN_PROVIDER_IDS
    assert isinstance(provider, llm.providers.BaseOpenAICompletionsProvider)


def test_morse_provider_missing_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test MorseProvider raises error when API key is missing."""
    monkeypatch.delenv("MORSE_API_KEY", raising=False)
    with pytest.raises(ValueError) as exc_info:
        MorseProvider()
    assert "Morse API key is required" in str(exc_info.value)
    assert "MORSE_API_KEY" in str(exc_info.value)


def test_morse_provider_uses_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test MorseProvider uses MORSE_API_KEY from environment."""
    monkeypatch.setenv("MORSE_API_KEY", "env-test-key")
    provider = MorseProvider()
    assert provider.client.api_key == "env-test-key"
    assert provider.async_client.api_key == "env-test-key"


def test_morse_provider_default_base_url() -> None:
    """Test MorseProvider uses Morse's OpenAI-compatible endpoint by default."""
    provider = MorseProvider(api_key="test-key")
    assert str(provider.client.base_url) == "https://inference.trymorse.ai/v1/"
    assert str(provider.async_client.base_url) == "https://inference.trymorse.ai/v1/"


def test_morse_provider_custom_base_url() -> None:
    """Test MorseProvider with custom base_url."""
    provider = MorseProvider(api_key="test-key", base_url="https://example.com/v1")
    assert str(provider.client.base_url) == "https://example.com/v1/"
    assert str(provider.async_client.base_url) == "https://example.com/v1/"


def test_morse_provider_model_name() -> None:
    """Test MorseProvider strips only the 'morse/' prefix from model_id."""
    provider = _InspectableMorseProvider(api_key="test-key")
    assert (
        provider.model_name("morse/z-ai/glm-5.3-flash-uncensored")
        == "z-ai/glm-5.3-flash-uncensored"
    )
    assert (
        provider.model_name("morse/deepseek-ai/deepseek-v4.1-flash-uncensored")
        == "deepseek-ai/deepseek-v4.1-flash-uncensored"
    )
    assert provider.model_name("qwen/qwen3.8-27b") == "qwen/qwen3.8-27b"


def test_morse_provider_model_feature_info_is_empty() -> None:
    """Test Morse models never inherit OpenAI API feature info.

    Morse serves open-weight models, not OpenAI API models, so OpenAI-specific
    assumptions (audio, reasoning params) must not apply.
    """
    provider = _InspectableMorseProvider(api_key="test-key")
    assert (
        provider.model_feature_info("morse/z-ai/glm-5.3-flash-uncensored")
        == CompletionsModelFeatureInfo()
    )
    assert (
        provider.model_feature_info("morse/qwen/qwen3.8-27b")
        == CompletionsModelFeatureInfo()
    )


def test_morse_scope_auto_registers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 'morse/' model IDs auto-register MorseProvider when MORSE_API_KEY is set."""
    monkeypatch.setenv("MORSE_API_KEY", "env-test-key")
    provider = llm.providers.get_provider_for_model(
        "morse/z-ai/glm-5.3-flash-uncensored"
    )
    assert isinstance(provider, MorseProvider)


def test_morse_scope_missing_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 'morse/' model IDs raise MissingAPIKeyError without MORSE_API_KEY."""
    monkeypatch.delenv("MORSE_API_KEY", raising=False)
    with pytest.raises(llm.MissingAPIKeyError) as exc_info:
        llm.providers.get_provider_for_model("morse/z-ai/glm-5.3-flash-uncensored")
    assert exc_info.value.provider_id == "morse"
    assert exc_info.value.env_var == "MORSE_API_KEY"


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


@pytest.fixture
def mocked_provider(requests: list[httpx.Request]) -> Iterator[MorseProvider]:
    """MorseProvider whose sync client is served by a mock transport, never the network."""

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        common = {"id": "chatcmpl-test", "created": 1, "model": body["model"]}
        usage = {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}
        if body.get("stream"):
            chunks = [
                {
                    **common,
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": "Hello!"},
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    **common,
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": usage,
                },
            ]
            content = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=content + "data: [DONE]\n\n",
            )
        return httpx.Response(
            200,
            json={
                **common,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Hello!"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage,
            },
        )

    provider = MorseProvider(api_key="test-morse-key")
    provider.client.close()
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider.client = provider.client.with_options(http_client=client)
        llm.register_provider(provider)
        yield provider


def test_morse_call_sends_morse_model_name(
    mocked_provider: MorseProvider, requests: list[httpx.Request]
) -> None:
    """Test a call hits Morse's chat completions endpoint with the stripped model name."""
    response = llm.Model("morse/z-ai/glm-5.3-flash-uncensored").call(
        [llm.messages.user("Say hello")]
    )

    assert response.text() == "Hello!"
    assert response.provider_id == "morse"
    assert response.model_id == "morse/z-ai/glm-5.3-flash-uncensored"
    assert response.provider_model_name == "z-ai/glm-5.3-flash-uncensored"
    assert response.usage is not None
    assert response.usage.input_tokens == 5
    assert response.usage.output_tokens == 2

    (request,) = requests
    assert str(request.url) == "https://inference.trymorse.ai/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer test-morse-key"
    body = json.loads(request.content)
    assert body["model"] == "z-ai/glm-5.3-flash-uncensored"
    assert body["messages"] == [{"role": "user", "content": "Say hello"}]


def test_morse_stream_sends_morse_model_name(
    mocked_provider: MorseProvider, requests: list[httpx.Request]
) -> None:
    """Test a streamed call is decoded and requests usage from Morse."""
    response = llm.Model("morse/google/gemma-4-26b-a4b-uncensored").stream(
        [llm.messages.user("Say hello")]
    )
    response.finish()

    assert response.text() == "Hello!"
    assert response.provider_model_name == "google/gemma-4-26b-a4b-uncensored"
    assert response.usage is not None
    assert response.usage.input_tokens == 5

    (request,) = requests
    body = json.loads(request.content)
    assert body["model"] == "google/gemma-4-26b-a4b-uncensored"
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
