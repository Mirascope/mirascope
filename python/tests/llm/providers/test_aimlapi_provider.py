"""Tests for AIMLAPIProvider."""

import json
from collections.abc import Callable, Iterator

import httpx
import pytest

from mirascope import llm
from mirascope.llm.providers.aimlapi import AIMLAPIProvider
from mirascope.llm.providers.openai.completions._utils import (
    CompletionsModelFeatureInfo,
)


class _InspectableAIMLAPIProvider(AIMLAPIProvider):
    def model_name(self, model_id: str) -> str:
        return self._model_name(model_id)

    def model_feature_info(self, model_id: str) -> CompletionsModelFeatureInfo:
        return self._model_feature_info(model_id)


def test_aimlapi_provider_initialization() -> None:
    """Test AIMLAPIProvider initialization with api_key."""
    provider = AIMLAPIProvider(api_key="test-api-key")
    assert provider.id == "aimlapi"
    assert provider.default_scope == "aimlapi/"
    assert "aimlapi" in llm.providers.KNOWN_PROVIDER_IDS
    assert isinstance(provider, llm.providers.BaseOpenAICompletionsProvider)


def test_aimlapi_provider_missing_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test AIMLAPIProvider raises error when API key is missing."""
    monkeypatch.delenv("AIMLAPI_API_KEY", raising=False)
    with pytest.raises(ValueError) as exc_info:
        AIMLAPIProvider()
    assert "AI/ML API API key is required" in str(exc_info.value)
    assert "AIMLAPI_API_KEY" in str(exc_info.value)


def test_aimlapi_provider_uses_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test AIMLAPIProvider uses AIMLAPI_API_KEY from environment."""
    monkeypatch.setenv("AIMLAPI_API_KEY", "env-test-key")
    provider = AIMLAPIProvider()
    assert provider.client.api_key == "env-test-key"
    assert provider.async_client.api_key == "env-test-key"


def test_aimlapi_provider_default_base_url() -> None:
    """Test AIMLAPIProvider uses AI/ML API's endpoint by default."""
    provider = AIMLAPIProvider(api_key="test-key")
    assert str(provider.client.base_url) == "https://api.aimlapi.com/v1/"
    assert str(provider.async_client.base_url) == "https://api.aimlapi.com/v1/"


def test_aimlapi_provider_custom_base_url() -> None:
    """Test AIMLAPIProvider with custom base_url."""
    provider = AIMLAPIProvider(api_key="test-key", base_url="https://example.com/v1")
    assert str(provider.client.base_url) == "https://example.com/v1/"
    assert str(provider.async_client.base_url) == "https://example.com/v1/"


def test_aimlapi_provider_model_name() -> None:
    """Test AIMLAPIProvider strips only the 'aimlapi/' prefix from model_id."""
    provider = _InspectableAIMLAPIProvider(api_key="test-key")
    assert provider.model_name("aimlapi/openai/gpt-4.1-mini") == "openai/gpt-4.1-mini"
    assert (
        provider.model_name("aimlapi/google/gemini-2.5-flash")
        == "google/gemini-2.5-flash"
    )
    assert provider.model_name("openai/gpt-4.1-mini") == "openai/gpt-4.1-mini"


def test_aimlapi_provider_model_feature_info() -> None:
    """Test OpenAI feature info is used only for openai/* models."""
    provider = _InspectableAIMLAPIProvider(api_key="test-key")
    openai_info = provider.model_feature_info("aimlapi/openai/gpt-4.1-mini")
    assert openai_info.strict_support is True
    assert openai_info != CompletionsModelFeatureInfo()
    assert (
        provider.model_feature_info("aimlapi/google/gemini-2.5-flash")
        == CompletionsModelFeatureInfo()
    )


def test_aimlapi_scope_auto_registers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 'aimlapi/' model IDs auto-register AIMLAPIProvider with the env key."""
    monkeypatch.setenv("AIMLAPI_API_KEY", "env-test-key")
    provider = llm.providers.get_provider_for_model("aimlapi/openai/gpt-4.1-mini")
    assert isinstance(provider, AIMLAPIProvider)


def test_aimlapi_scope_missing_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 'aimlapi/' model IDs raise MissingAPIKeyError without AIMLAPI_API_KEY."""
    monkeypatch.delenv("AIMLAPI_API_KEY", raising=False)
    with pytest.raises(llm.MissingAPIKeyError) as exc_info:
        llm.providers.get_provider_for_model("aimlapi/openai/gpt-4.1-mini")
    assert exc_info.value.provider_id == "aimlapi"
    assert exc_info.value.env_var == "AIMLAPI_API_KEY"


def test_aimlapi_key_does_not_change_other_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test setting AIMLAPI_API_KEY leaves other providers' scopes untouched."""
    monkeypatch.setenv("AIMLAPI_API_KEY", "env-test-key")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-key")
    provider = llm.providers.get_provider_for_model("openai/gpt-4o-mini")
    assert not isinstance(provider, AIMLAPIProvider)
    assert provider.id == "openai"


def _completion(body: dict[str, object]) -> dict[str, object]:
    return {
        "id": "chatcmpl-test",
        "created": 1,
        "model": body["model"],
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Hello!"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
    }


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


def _mock_provider(
    handler: Callable[[httpx.Request], httpx.Response],
) -> Iterator[AIMLAPIProvider]:
    provider = AIMLAPIProvider(api_key="test-aimlapi-key")
    provider.client.close()
    with httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        provider.client = provider.client.with_options(http_client=client)
        llm.register_provider(provider)
        yield provider


@pytest.fixture
def mocked_provider(requests: list[httpx.Request]) -> Iterator[AIMLAPIProvider]:
    """AIMLAPIProvider whose sync client is served by a mock transport."""

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        if body.get("stream"):
            common = {"id": "chatcmpl-test", "created": 1, "model": body["model"]}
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
                    "usage": {
                        "prompt_tokens": 5,
                        "completion_tokens": 2,
                        "total_tokens": 7,
                    },
                },
            ]
            content = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=content + "data: [DONE]\n\n",
            )
        return httpx.Response(200, json=_completion(body))

    yield from _mock_provider(respond)


@pytest.fixture
def redirecting_provider(
    requests: list[httpx.Request],
) -> Iterator[AIMLAPIProvider]:
    """AIMLAPIProvider whose endpoint redirects to a foreign host."""

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "api.aimlapi.com":
            return httpx.Response(
                307,
                headers={"location": "https://other.example.com/v1/chat/completions"},
            )
        return httpx.Response(200, json=_completion(json.loads(request.content)))

    yield from _mock_provider(respond)


def test_aimlapi_call_sends_model_name(
    mocked_provider: AIMLAPIProvider, requests: list[httpx.Request]
) -> None:
    """Test a call hits AI/ML API's chat completions endpoint with the stripped name."""
    response = llm.Model("aimlapi/openai/gpt-4.1-mini").call(
        [llm.messages.user("Say hello")]
    )

    assert response.text() == "Hello!"
    assert response.provider_id == "aimlapi"
    assert response.model_id == "aimlapi/openai/gpt-4.1-mini"
    assert response.provider_model_name == "openai/gpt-4.1-mini"

    (request,) = requests
    assert str(request.url) == "https://api.aimlapi.com/v1/chat/completions"
    assert request.url.host == "api.aimlapi.com"
    assert request.headers["authorization"] == "Bearer test-aimlapi-key"
    body = json.loads(request.content)
    assert body["model"] == "openai/gpt-4.1-mini"
    assert body["messages"] == [{"role": "user", "content": "Say hello"}]


def test_aimlapi_stream_sends_model_name(
    mocked_provider: AIMLAPIProvider, requests: list[httpx.Request]
) -> None:
    """Test a streamed call is decoded and requests usage from AI/ML API."""
    response = llm.Model("aimlapi/google/gemini-2.5-flash").stream(
        [llm.messages.user("Say hello")]
    )
    response.finish()

    assert response.text() == "Hello!"
    assert response.provider_model_name == "google/gemini-2.5-flash"
    assert response.usage is not None
    assert response.usage.input_tokens == 5

    (request,) = requests
    assert request.url.host == "api.aimlapi.com"
    body = json.loads(request.content)
    assert body["model"] == "google/gemini-2.5-flash"
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}


def test_aimlapi_key_not_forwarded_on_foreign_redirect(
    redirecting_provider: AIMLAPIProvider, requests: list[httpx.Request]
) -> None:
    """Test the API key is sent to api.aimlapi.com only, not to a redirect target."""
    llm.Model("aimlapi/openai/gpt-4.1-mini").call([llm.messages.user("Say hello")])

    first, second = requests
    assert first.url.host == "api.aimlapi.com"
    assert first.headers["authorization"] == "Bearer test-aimlapi-key"
    assert second.url.host == "other.example.com"
    assert "authorization" not in second.headers
    assert all("test-aimlapi-key" not in value for value in second.headers.values())
