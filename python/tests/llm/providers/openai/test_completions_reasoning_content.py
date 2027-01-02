"""Tests for preserving reasoning_content when replaying OpenAI-compatible assistant messages."""

from collections.abc import AsyncIterator
from typing import Any, cast
from unittest.mock import patch

import pytest
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from mirascope import llm
from mirascope.llm.providers.openai.completions._utils import (
    CompletionsModelFeatureInfo,
    encode_request,
)
from mirascope.llm.tools import FORMAT_TOOL_NAME, Toolkit


@llm.tool
def get_weather(city: str) -> str:
    """Return the weather for a city."""
    return f"{city}: sunny"


@llm.tool
async def async_get_weather(city: str) -> str:
    """Return the weather for a city asynchronously."""
    return f"{city}: sunny"


def _make_completion(
    *,
    model: str,
    content: str | None = "",
    reasoning_content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str = "stop",
) -> ChatCompletion:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning_content is not None:
        message["reasoning_content"] = reasoning_content
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-test",
            "created": 1,
            "model": model,
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason,
                    "message": message,
                }
            ],
        }
    )


def _make_stream_chunk(
    delta: dict[str, Any],
    *,
    model: str = "deepseek-ai/deepseek-v3.2",
    finish_reason: str | None = None,
) -> ChatCompletionChunk:
    return ChatCompletionChunk.model_validate(
        {
            "id": "chatcmpl-stream",
            "created": 1,
            "model": model,
            "object": "chat.completion.chunk",
            "choices": [
                {
                    "index": 0,
                    "delta": delta,
                    "finish_reason": finish_reason,
                }
            ],
        }
    )


def _assistant_message_with_reasoning(
    *,
    provider_id: str = "atlascloud",
    model_id: str = "atlascloud/deepseek-ai/deepseek-v3.2",
    provider_model_name: str = "deepseek-ai/deepseek-v3.2",
    reasoning_content: str = "Need to call get_weather for Paris.",
) -> llm.AssistantMessage:
    return llm.messages.assistant(
        [
            llm.ToolCall(
                id="call_paris",
                name="get_weather",
                args='{"city": "Paris"}',
            )
        ],
        model_id=model_id,
        provider_id=provider_id,
        provider_model_name=provider_model_name,
        raw_message={
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_paris",
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "arguments": '{"city": "Paris"}',
                    },
                }
            ],
            "reasoning_content": reasoning_content,
        },
    )


def test_encode_preserves_reasoning_content_for_same_provider_and_model() -> None:
    """OpenAI-compatible providers keep reasoning_content on same-provider/model replay."""
    assistant = _assistant_message_with_reasoning()
    _, _, kwargs = encode_request(
        model_id="atlascloud/deepseek-ai/deepseek-v3.2",
        messages=[llm.messages.user("Weather in Paris?"), assistant],
        tools=Toolkit(None),
        format=None,
        params={},
        feature_info=CompletionsModelFeatureInfo(),
        provider_id="atlascloud",
    )
    encoded_messages = cast(list[dict[str, Any]], kwargs.get("messages"))
    encoded_assistant = encoded_messages[1]
    assert encoded_assistant["role"] == "assistant"
    assert encoded_assistant["reasoning_content"] == (
        "Need to call get_weather for Paris."
    )
    assert encoded_assistant["tool_calls"][0]["id"] == "call_paris"


@pytest.mark.parametrize("target_provider", ["together", "openai:completions"])
def test_encode_drops_reasoning_content_across_providers(target_provider: str) -> None:
    """Switching providers must not replay the previous provider's reasoning_content."""
    assistant = _assistant_message_with_reasoning(
        provider_id="atlascloud",
        model_id="atlascloud/deepseek-ai/deepseek-v3.2",
    )
    _, _, kwargs = encode_request(
        model_id="atlascloud/deepseek-ai/deepseek-v3.2",
        messages=[llm.messages.user("Weather in Paris?"), assistant],
        tools=Toolkit(None),
        format=None,
        params={},
        feature_info=CompletionsModelFeatureInfo(),
        provider_id=target_provider,
    )
    encoded_messages = cast(list[dict[str, Any]], kwargs.get("messages"))
    assert "reasoning_content" not in encoded_messages[1]


def test_encode_drops_reasoning_content_across_models_on_same_provider() -> None:
    """Switching models on the same aggregator must not replay reasoning_content."""
    assistant = _assistant_message_with_reasoning(
        provider_id="openrouter",
        model_id="openrouter/deepseek/deepseek-r1",
        provider_model_name="deepseek/deepseek-r1",
    )
    _, _, kwargs = encode_request(
        model_id="openrouter/openai/gpt-4o",
        messages=[llm.messages.user("Weather in Paris?"), assistant],
        tools=Toolkit(None),
        format=None,
        params={},
        feature_info=CompletionsModelFeatureInfo(),
        provider_id="openrouter",
    )
    encoded_messages = cast(list[dict[str, Any]], kwargs.get("messages"))
    assert "reasoning_content" not in encoded_messages[1]


def test_encode_drops_reasoning_content_when_encode_thoughts_as_text() -> None:
    """encode_thoughts_as_text disables raw reasoning_content replay."""
    assistant = _assistant_message_with_reasoning()
    _, _, kwargs = encode_request(
        model_id="atlascloud/deepseek-ai/deepseek-v3.2",
        messages=[llm.messages.user("Weather in Paris?"), assistant],
        tools=Toolkit(None),
        format=None,
        params={"thinking": {"level": "medium", "encode_thoughts_as_text": True}},
        feature_info=CompletionsModelFeatureInfo(),
        provider_id="atlascloud",
    )
    encoded_messages = cast(list[dict[str, Any]], kwargs.get("messages"))
    assert "reasoning_content" not in encoded_messages[1]


def test_encode_preserves_reasoning_content_when_format_tool_forces_fallback() -> None:
    """Fallback encoding triggered by a format tool still preserves reasoning_content."""
    assistant = llm.messages.assistant(
        [
            llm.ToolCall(
                id="call_paris",
                name="get_weather",
                args='{"city": "Paris"}',
            )
        ],
        model_id="openai/deepseek-r1:completions",
        provider_id="openai:completions",
        provider_model_name="deepseek-r1:completions",
        raw_message={
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_fmt",
                    "type": "function",
                    "function": {
                        "name": FORMAT_TOOL_NAME,
                        "arguments": '{"answer": "sunny"}',
                    },
                }
            ],
            "reasoning_content": "Formatting the answer carefully.",
        },
    )
    _, _, kwargs = encode_request(
        model_id="openai/deepseek-r1:completions",
        messages=[llm.messages.user("Weather in Paris?"), assistant],
        tools=Toolkit(None),
        format=None,
        params={},
        feature_info=CompletionsModelFeatureInfo(),
        provider_id="openai:completions",
    )
    encoded_messages = cast(list[dict[str, Any]], kwargs.get("messages"))
    assert encoded_messages[1]["reasoning_content"] == (
        "Formatting the answer carefully."
    )


@pytest.mark.parametrize(
    "raw_message",
    [
        None,
        {"role": "assistant", "content": "Hello"},
        {"role": "assistant", "content": "Hello", "reasoning_content": None},
        {"role": "assistant", "content": "Hello", "reasoning_content": 123},
    ],
)
def test_encode_omits_reasoning_content_for_non_reasoning_messages(
    raw_message: Any,  # noqa: ANN401
) -> None:
    """Non-reasoning messages and non-string reasoning_content values are unaffected."""
    assistant = llm.messages.assistant(
        "Hello",
        model_id="atlascloud/openai/gpt-4o",
        provider_id="atlascloud",
        provider_model_name="openai/gpt-4o",
        raw_message=raw_message,
    )
    _, _, kwargs = encode_request(
        model_id="atlascloud/openai/gpt-4o",
        messages=[llm.messages.user("Hi"), assistant],
        tools=Toolkit(None),
        format=None,
        params={},
        feature_info=CompletionsModelFeatureInfo(),
        provider_id="atlascloud",
    )
    encoded_messages = cast(list[dict[str, Any]], kwargs.get("messages"))
    assert "reasoning_content" not in encoded_messages[1]


def test_encode_native_openai_fast_path_preserved() -> None:
    """Native OpenAI Chat Completions messages still reuse raw_message directly."""
    raw = {"role": "assistant", "content": "Hello from OpenAI"}
    assistant = llm.messages.assistant(
        "Hello from OpenAI",
        model_id="openai/gpt-4o:completions",
        provider_id="openai:completions",
        provider_model_name="gpt-4o:completions",
        raw_message=raw,
    )
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o:completions",
        messages=[llm.messages.user("Hi"), assistant],
        tools=Toolkit(None),
        format=None,
        params={},
        feature_info=CompletionsModelFeatureInfo(),
        provider_id="openai:completions",
    )
    encoded_messages = cast(list[dict[str, Any]], kwargs.get("messages"))
    assert encoded_messages[1] == raw
    assert "reasoning_content" not in encoded_messages[1]


def test_non_streaming_tool_loop_replays_reasoning_content() -> None:
    """Two-turn DeepSeek thinking + tool call loop on Atlas Cloud preserves reasoning_content."""
    provider = llm.register_provider(
        "atlascloud", scope="atlascloud/", api_key="test-key"
    )
    assert isinstance(provider, llm.providers.BaseOpenAICompletionsProvider)

    turn1 = _make_completion(
        model="deepseek-ai/deepseek-v3.2",
        content="",
        reasoning_content="Let me check the weather in Paris using get_weather.",
        tool_calls=[
            {
                "id": "call_paris",
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "arguments": '{"city": "Paris"}',
                },
            }
        ],
        finish_reason="tool_calls",
    )
    turn2 = _make_completion(
        model="deepseek-ai/deepseek-v3.2",
        content="It is sunny in Paris.",
        reasoning_content="The tool returned sunny, so I can answer directly.",
        finish_reason="stop",
    )

    with patch.object(
        provider.client.chat.completions,
        "create",
        side_effect=[turn1, turn2],
    ) as create:
        model = llm.Model("atlascloud/deepseek-ai/deepseek-v3.2")
        first = model.call("Weather in Paris?", tools=[get_weather])
        tool_outputs = first.execute_tools()
        second = first.resume(tool_outputs)

    assert second.text() == "It is sunny in Paris."
    assert create.call_count == 2
    second_turn_messages = create.call_args_list[1].kwargs["messages"]
    assert second_turn_messages[1]["role"] == "assistant"
    assert second_turn_messages[1]["reasoning_content"] == (
        "Let me check the weather in Paris using get_weather."
    )
    assert second_turn_messages[1]["tool_calls"][0]["id"] == "call_paris"
    assert second_turn_messages[2]["role"] == "tool"


def test_non_streaming_tool_loop_without_reasoning_content() -> None:
    """Non-thinking tool-call loops on OpenAI-compatible providers omit reasoning_content."""
    provider = llm.register_provider("together", scope="together/", api_key="test-key")
    assert isinstance(provider, llm.providers.BaseOpenAICompletionsProvider)

    turn1 = _make_completion(
        model="meta-llama/Llama-3.3-70B-Instruct-Turbo",
        content=None,
        tool_calls=[
            {
                "id": "call_paris",
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "arguments": '{"city": "Paris"}',
                },
            }
        ],
        finish_reason="tool_calls",
    )
    turn2 = _make_completion(
        model="meta-llama/Llama-3.3-70B-Instruct-Turbo",
        content="It is sunny in Paris.",
        finish_reason="stop",
    )

    with patch.object(
        provider.client.chat.completions,
        "create",
        side_effect=[turn1, turn2],
    ) as create:
        model = llm.Model("together/meta-llama/Llama-3.3-70B-Instruct-Turbo")
        first = model.call("Weather in Paris?", tools=[get_weather])
        tool_outputs = first.execute_tools()
        second = first.resume(tool_outputs)

    assert second.text() == "It is sunny in Paris."
    second_turn_messages = create.call_args_list[1].kwargs["messages"]
    assert "reasoning_content" not in second_turn_messages[1]


def test_streaming_tool_loop_replays_reasoning_content() -> None:
    """Streamed reasoning_content fragments are assembled and replayed on the next turn."""
    provider = llm.register_provider(
        "atlascloud", scope="atlascloud/", api_key="test-key"
    )
    assert isinstance(provider, llm.providers.BaseOpenAICompletionsProvider)

    turn1_chunks = [
        _make_stream_chunk({"reasoning_content": "Let me "}),
        _make_stream_chunk({"reasoning_content": "check Paris."}),
        _make_stream_chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_paris",
                        "type": "function",
                        "function": {
                            "name": "get_weather",
                            "arguments": '{"city": "Paris"}',
                        },
                    }
                ]
            }
        ),
        _make_stream_chunk({}, finish_reason="tool_calls"),
    ]
    turn2_chunks = [
        _make_stream_chunk({"content": "It is sunny in Paris."}),
        _make_stream_chunk({}, finish_reason="stop"),
    ]

    with patch.object(
        provider.client.chat.completions,
        "create",
        side_effect=[iter(turn1_chunks), iter(turn2_chunks)],
    ) as create:
        model = llm.Model("atlascloud/deepseek-ai/deepseek-v3.2")
        first = model.stream("Weather in Paris?", tools=[get_weather])
        first.finish()
        tool_outputs = first.execute_tools()
        second = first.resume(tool_outputs)
        second.finish()

    assert second.text() == "It is sunny in Paris."
    second_turn_messages = create.call_args_list[1].kwargs["messages"]
    assert second_turn_messages[1]["role"] == "assistant"
    assert second_turn_messages[1]["reasoning_content"] == "Let me check Paris."
    assert second_turn_messages[1]["tool_calls"][0]["id"] == "call_paris"


@pytest.mark.asyncio
async def test_async_streaming_tool_loop_replays_reasoning_content() -> None:
    """Async streamed reasoning_content fragments are assembled and replayed on resume."""
    provider = llm.register_provider(
        "openai:completions",
        scope="deepseek/",
        base_url="http://localhost:8000/v1",
        api_key="test-key",
    )
    assert isinstance(provider, llm.providers.BaseOpenAICompletionsProvider)

    turn1_chunks = [
        _make_stream_chunk(
            {"reasoning_content": "Step 1. "}, model="deepseek-reasoner"
        ),
        _make_stream_chunk(
            {"reasoning_content": "Call tool."}, model="deepseek-reasoner"
        ),
        _make_stream_chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_paris",
                        "type": "function",
                        "function": {
                            "name": "async_get_weather",
                            "arguments": '{"city": "Paris"}',
                        },
                    }
                ]
            },
            model="deepseek-reasoner",
        ),
        _make_stream_chunk({}, model="deepseek-reasoner", finish_reason="tool_calls"),
    ]
    turn2_chunks = [
        _make_stream_chunk(
            {"content": "It is sunny in Paris."}, model="deepseek-reasoner"
        ),
        _make_stream_chunk({}, model="deepseek-reasoner", finish_reason="stop"),
    ]

    streams = [turn1_chunks, turn2_chunks]
    recorded_messages: list[Any] = []

    async def fake_create(**kwargs: Any) -> AsyncIterator[ChatCompletionChunk]:  # noqa: ANN401
        recorded_messages.append(kwargs["messages"])
        chunks = streams.pop(0)

        async def _gen() -> AsyncIterator[ChatCompletionChunk]:
            for chunk in chunks:
                yield chunk

        return _gen()

    with patch.object(
        provider.async_client.chat.completions,
        "create",
        side_effect=fake_create,
    ):
        model = llm.Model("deepseek/deepseek-reasoner")
        first = await model.stream_async("Weather in Paris?", tools=[async_get_weather])
        await first.finish()
        tool_outputs = await first.execute_tools()
        second = await first.resume(tool_outputs)
        await second.finish()

    assert second.text() == "It is sunny in Paris."
    assert len(recorded_messages) == 2
    replayed_assistant = recorded_messages[1][1]
    assert replayed_assistant["role"] == "assistant"
    assert replayed_assistant["reasoning_content"] == "Step 1. Call tool."
    assert replayed_assistant["tool_calls"][0]["id"] == "call_paris"


def test_streaming_without_reasoning_content_leaves_raw_message_empty() -> None:
    """Non-thinking streams do not emit a RawMessageChunk or replay reasoning_content."""
    provider = llm.register_provider(
        "atlascloud", scope="atlascloud/", api_key="test-key"
    )
    assert isinstance(provider, llm.providers.BaseOpenAICompletionsProvider)

    turn1_chunks = [
        _make_stream_chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_paris",
                        "type": "function",
                        "function": {
                            "name": "get_weather",
                            "arguments": '{"city": "Paris"}',
                        },
                    }
                ]
            },
            model="openai/gpt-4o",
        ),
        _make_stream_chunk({}, model="openai/gpt-4o", finish_reason="tool_calls"),
    ]
    turn2_chunks = [
        _make_stream_chunk({"content": "It is sunny in Paris."}, model="openai/gpt-4o"),
        _make_stream_chunk({}, model="openai/gpt-4o", finish_reason="stop"),
    ]

    with patch.object(
        provider.client.chat.completions,
        "create",
        side_effect=[iter(turn1_chunks), iter(turn2_chunks)],
    ) as create:
        model = llm.Model("atlascloud/openai/gpt-4o")
        first = model.stream("Weather in Paris?", tools=[get_weather])
        first.finish()
        assert isinstance(first.messages[-1], llm.AssistantMessage)
        assert first.messages[-1].raw_message is None
        tool_outputs = first.execute_tools()
        second = first.resume(tool_outputs)
        second.finish()

    assert second.text() == "It is sunny in Paris."
    second_turn_messages = create.call_args_list[1].kwargs["messages"]
    assert "reasoning_content" not in second_turn_messages[1]
