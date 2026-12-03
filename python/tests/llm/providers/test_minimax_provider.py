"""Tests for MiniMaxProvider."""

import json
import os
from dataclasses import replace
from typing import get_args
from unittest.mock import patch

import httpx
import pytest

from mirascope import llm
from mirascope.llm.providers.minimax import MiniMaxModelId, MiniMaxProvider
from mirascope.llm.providers.minimax.model_id import (
    MINIMAX_KNOWN_MODELS,
    MiniMaxKnownModels,
    model_name,
)


def test_minimax_provider_initialization() -> None:
    """Test MiniMaxProvider initialization with api_key."""
    provider = MiniMaxProvider(api_key="test-api-key")
    assert provider.id == "minimax"
    assert provider.default_scope == "minimax/"


def test_minimax_provider_missing_api_key() -> None:
    """Test MiniMaxProvider raises error when API key is missing."""
    original_key = os.environ.pop("MINIMAX_API_KEY", None)
    try:
        with pytest.raises(ValueError) as exc_info:
            MiniMaxProvider()
        assert "MiniMax API key is required" in str(exc_info.value)
        assert "MINIMAX_API_KEY" in str(exc_info.value)
    finally:
        if original_key is not None:
            os.environ["MINIMAX_API_KEY"] = original_key


def test_minimax_provider_uses_env_var() -> None:
    """Test MiniMaxProvider uses MINIMAX_API_KEY from environment."""
    original_key = os.environ.get("MINIMAX_API_KEY")
    os.environ["MINIMAX_API_KEY"] = "env-test-key"
    try:
        provider = MiniMaxProvider()
        assert provider.id == "minimax"
    finally:
        if original_key is not None:
            os.environ["MINIMAX_API_KEY"] = original_key
        else:
            os.environ.pop("MINIMAX_API_KEY", None)


def test_minimax_provider_custom_base_url() -> None:
    """Test MiniMaxProvider with custom base_url."""
    provider = MiniMaxProvider(
        api_key="test-key", base_url="https://custom.minimax.io/v1"
    )
    assert provider.id == "minimax"


def test_minimax_provider_default_base_url() -> None:
    """Test MiniMaxProvider uses MiniMax API endpoint by default."""
    assert MiniMaxProvider.default_base_url == "https://api.minimax.io/v1"


def test_minimax_provider_call_strips_model_prefix() -> None:
    """The public call path passes the provider-specific model name to the SDK."""
    provider = MiniMaxProvider(api_key="test-key")
    with (
        patch.object(
            provider.client.chat.completions,
            "create",
            side_effect=RuntimeError("request captured"),
        ) as create,
        pytest.raises(RuntimeError, match="request captured"),
    ):
        provider.call(
            model_id="minimax/MiniMax-M2.7",
            messages=[llm.messages.user("Hello")],
            toolkit=llm.Toolkit([]),
        )
    assert create.call_args.kwargs["model"] == "MiniMax-M2.7"


def test_minimax_provider_api_key_required() -> None:
    """Test that api_key_required is True."""
    assert MiniMaxProvider.api_key_required is True


def test_minimax_provider_api_key_env_var() -> None:
    """Test that api_key_env_var is set correctly."""
    assert MiniMaxProvider.api_key_env_var == "MINIMAX_API_KEY"


def test_minimax_provider_name() -> None:
    """Test that provider_name is 'MiniMax'."""
    assert MiniMaxProvider.provider_name == "MiniMax"


def test_minimax_known_models_suggests_current_models() -> None:
    """Suggest Flash first without advertising legacy models."""
    assert get_args(MiniMaxKnownModels) == (
        "minimax/MiniMax-M3.1-Flash",
        "minimax/MiniMax-M4",
        "minimax/MiniMax-M3",
    )
    assert set(get_args(MiniMaxKnownModels)) == MINIMAX_KNOWN_MODELS


def test_minimax_model_name_helper_strips_prefix() -> None:
    """Test that model_name helper strips the 'minimax/' prefix."""
    assert model_name("minimax/MiniMax-M3") == "MiniMax-M3"
    assert model_name("minimax/MiniMax-M2.7") == "MiniMax-M2.7"


def test_minimax_model_name_helper_no_prefix() -> None:
    """Test that model_name helper passes through IDs without the prefix."""
    assert model_name("MiniMax-M3") == "MiniMax-M3"


def test_minimax_model_id_accepts_arbitrary_string() -> None:
    """Test that MiniMaxModelId accepts arbitrary strings (as `str` fallback)."""
    custom: MiniMaxModelId = "minimax/custom-future-model"
    assert custom == "minimax/custom-future-model"


@pytest.mark.parametrize(
    "model_id",
    [
        "minimax/MiniMax-M3.1-Flash",
        "minimax/MiniMax-M4",
        "minimax/MiniMax-M3",
        "minimax/MiniMax-M2.7",
        "minimax/MiniMax-M2.7-highspeed",
        "minimax/custom-future-model",
    ],
)
@pytest.mark.parametrize("base_url", [None, "https://custom.example/v1"])
def test_minimax_model_serializes_request(model_id: str, base_url: str | None) -> None:
    """Exercise registry dispatch and SDK serialization without network access."""
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "test-completion",
                "object": "chat.completion",
                "created": 0,
                "model": model_name(model_id),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Hello"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    provider = MiniMaxProvider(api_key="test-key", base_url=base_url)
    llm.register_provider(provider)
    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        patch.object(provider.client, "_client", client),
    ):
        response = llm.Model(model_id).call("Hello")
    assert response.model_id == model_id
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == (
        f"{base_url or 'https://api.minimax.io/v1'}/chat/completions"
    )
    payload = json.loads(request.content)
    assert payload == {
        "model": model_name(model_id),
        "messages": [{"role": "user", "content": "Hello"}],
    }


@pytest.mark.parametrize(
    "level", ["minimal", "low", "medium", "high", "xhigh", "max", "default", "none"]
)
def test_m4_effort(level: llm.ThinkingLevel) -> None:
    """Send the native effort, leave the default to MiniMax, and reject disabling it."""
    provider = MiniMaxProvider(api_key="test-key")
    llm.register_provider(provider)
    model = llm.Model("minimax/MiniMax-M4", thinking={"level": level})
    with patch.object(
        provider.client.chat.completions, "create", side_effect=RuntimeError("captured")
    ) as create:
        if level == "none":
            with pytest.raises(
                llm.FeatureNotSupportedError, match="Disabling thinking"
            ):
                model.call("Hello")
            create.assert_not_called()
        else:
            with pytest.raises(RuntimeError, match="captured"):
                model.call("Hello")
            kwargs = create.call_args.kwargs
            if level == "default":
                assert "extra_body" not in kwargs
                assert "reasoning_effort" not in kwargs
            else:
                assert kwargs["extra_body"] == {
                    "reasoning_effort": "low" if level == "minimal" else level
                }


@pytest.mark.parametrize("stream", [False, True])
def test_m4_tool_continuation(stream: bool) -> None:
    """Keep provider reasoning on the assistant tool call even if it arrives in pieces."""

    @llm.tool
    def lookup_color(slot: int) -> str:
        """Look up the color at a slot."""
        assert slot == 23
        return "cobalt"

    call = {
        "id": "call_23",
        "type": "function",
        "function": {"name": "lookup_color", "arguments": '{"slot":23}'},
    }
    reasoning = "synthetic fixture"
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        first = len(seen) == 1
        info = {"id": "completion", "created": 0, "model": "MiniMax-M4"}
        finish = "tool_calls" if first else "stop"
        message = (
            {"reasoning_content": reasoning, "tool_calls": [call]}
            if first
            else {"content": "cobalt"}
        )
        if not payload.get("stream"):
            return httpx.Response(
                200,
                json={
                    **info,
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", **message},
                            "finish_reason": finish,
                        }
                    ],
                },
            )
        deltas = (
            [
                {"reasoning_content": "synthetic "},
                {"reasoning_content": "fixture"},
                {"tool_calls": [{**call, "index": 0}]},
            ]
            if first
            else [message]
        )
        chunks = [
            {
                **info,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            for delta in deltas
        ]
        chunks.append(
            {
                **info,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
            }
        )
        events = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
        return httpx.Response(
            200,
            text=events + "data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    provider = MiniMaxProvider(api_key="test-key")
    llm.register_provider(provider)
    model = llm.Model("minimax/MiniMax-M4", thinking={"level": "xhigh"})
    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        patch.object(provider.client, "_client", client),
    ):
        first = (
            model.stream("Look up slot 23", tools=[lookup_color])
            if stream
            else model.call("Look up slot 23", tools=[lookup_color])
        )
        if isinstance(first, llm.StreamResponse):
            first.finish()
        outputs = first.execute_tools()
        final = first.resume(outputs)
        if isinstance(final, llm.StreamResponse):
            final.finish()
        assert final.text() == "cobalt"
        llm.Model("minimax/MiniMax-M3").call(
            [*first.messages, llm.messages.user(outputs)]
        )
        old = first.messages[-1]
        assert old.role == "assistant"
        foreign = replace(old, provider_id="openai")
        model.call([foreign, llm.messages.user(outputs)])
    assistant = seen[1]["messages"][-2]
    assert assistant["reasoning_content"] == reasoning
    assert assistant["tool_calls"] == [call]
    assert seen[1]["messages"][-1]["tool_call_id"] == call["id"]
    assert all(req["reasoning_effort"] == "xhigh" for req in seen[:2])
    assert "reasoning_content" not in seen[2]["messages"][-2]
    assert "reasoning_content" not in seen[3]["messages"][-2]


@pytest.mark.asyncio
async def test_m4_async_stream_reasoning() -> None:
    """Keep interleaved reasoning separate from user-visible text on the async path."""
    delta = {"content": "43", "reasoning_content": "synthetic fixture"}
    chunk = {
        "id": "reply",
        "created": 0,
        "model": "MiniMax-M4",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta, "finish_reason": "stop"}],
    }
    reply = httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
    )
    provider = MiniMaxProvider(api_key="test-key")
    llm.register_provider(provider)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: reply)
    ) as client:
        with patch.object(provider.async_client, "_client", client):
            response = await llm.Model("minimax/MiniMax-M4").stream_async("17+26")
            await response.finish()
    assert response.text() == "43"
    message = response.messages[-1]
    assert message.role == "assistant"
    assert message.raw_message == {"reasoning_content": "synthetic fixture"}
