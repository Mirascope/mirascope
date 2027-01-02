"""Tests for llm.providers.AnthropicProvider."""

from typing import NoReturn, get_args
from unittest.mock import MagicMock, patch

import pytest
from anthropic import (
    APIStatusError as AnthropicAPIStatusError,
    RateLimitError as AnthropicRateLimitError,
    types as anthropic_types,
)
from inline_snapshot import snapshot

from mirascope import llm
from mirascope.llm.providers.anthropic._utils import decode, process_params
from mirascope.llm.providers.anthropic.provider import AnthropicProvider


def test_stream_rate_limit_error() -> None:
    """Test that Anthropic RateLimitError is caught and re-wrapped during streaming."""
    # Mock the stream manager to raise RateLimitError during iteration
    mock_stream_manager = MagicMock()
    mock_stream = MagicMock()
    mock_stream_manager.__enter__.return_value = mock_stream

    # Simulate rate limit error during stream iteration
    def raise_rate_limit() -> NoReturn:
        raise AnthropicRateLimitError(
            "Rate limit exceeded",
            response=MagicMock(status_code=429),
            body=None,
        )

    mock_stream._raw_stream.__iter__ = lambda self: raise_rate_limit()

    model = llm.Model("anthropic/claude-sonnet-4-0")
    provider = model.provider
    assert isinstance(provider, AnthropicProvider)

    # Patch the client on the already-registered provider
    with patch.object(
        provider.client.messages, "stream", return_value=mock_stream_manager
    ):
        response = model.stream("test")

        # Try to finish the stream and expect RateLimitError
        with pytest.raises(llm.RateLimitError) as exc_info:
            response.finish()

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert "Rate limit exceeded" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, AnthropicRateLimitError)


@pytest.mark.asyncio
async def test_async_stream_rate_limit_error() -> None:
    """Test that Anthropic RateLimitError is caught and re-wrapped during async streaming."""
    # Mock the async stream manager to raise RateLimitError during iteration
    mock_stream_manager = MagicMock()
    mock_stream = MagicMock()

    # Make async context manager methods actually async
    async def mock_aenter(self: object) -> MagicMock:
        return mock_stream

    async def mock_aexit(self: object, *args: object) -> None:
        return None

    mock_stream_manager.__aenter__ = mock_aenter
    mock_stream_manager.__aexit__ = mock_aexit

    # Create an async iterator that raises RateLimitError
    class MockAsyncIterator:
        def __aiter__(self) -> "MockAsyncIterator":
            return self

        async def __anext__(self) -> NoReturn:
            raise AnthropicRateLimitError(
                "Rate limit exceeded",
                response=MagicMock(status_code=429),
                body=None,
            )

    mock_stream._raw_stream = MockAsyncIterator()

    model = llm.Model("anthropic/claude-sonnet-4-0")
    provider = model.provider
    assert isinstance(provider, AnthropicProvider)

    # Patch the async client on the already-registered provider
    with patch.object(
        provider.async_client.messages, "stream", return_value=mock_stream_manager
    ):
        response = await model.stream_async("test")

        # Try to finish the stream and expect RateLimitError
        with pytest.raises(llm.RateLimitError) as exc_info:
            await response.finish()

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert "Rate limit exceeded" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, AnthropicRateLimitError)


def test_call_rate_limit_error() -> None:
    """Test that Anthropic RateLimitError is caught and re-wrapped during non-streaming calls."""
    model = llm.Model("anthropic/claude-sonnet-4-0")
    provider = model.provider
    assert isinstance(provider, AnthropicProvider)

    # Patch the client to raise RateLimitError
    with patch.object(
        provider.client.messages,
        "create",
        side_effect=AnthropicRateLimitError(
            "Rate limit exceeded",
            response=MagicMock(status_code=429),
            body=None,
        ),
    ):
        # Try to call and expect RateLimitError
        with pytest.raises(llm.RateLimitError) as exc_info:
            model.call("test")

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert "Rate limit exceeded" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, AnthropicRateLimitError)


@pytest.mark.asyncio
async def test_async_call_rate_limit_error() -> None:
    """Test that Anthropic RateLimitError is caught and re-wrapped during async non-streaming calls."""
    model = llm.Model("anthropic/claude-sonnet-4-0")
    provider = model.provider
    assert isinstance(provider, AnthropicProvider)

    # Patch the async client to raise RateLimitError
    with patch.object(
        provider.async_client.messages,
        "create",
        side_effect=AnthropicRateLimitError(
            "Rate limit exceeded",
            response=MagicMock(status_code=429),
            body=None,
        ),
    ):
        # Try to call and expect RateLimitError
        with pytest.raises(llm.RateLimitError) as exc_info:
            await model.call_async("test")

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert "Rate limit exceeded" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, AnthropicRateLimitError)


def test_param_processing_thinking_levels() -> None:
    default_thinking = process_params({}, 16000)
    default_thinking = process_params({"thinking": {"level": "default"}}, 16000)
    assert default_thinking == default_thinking
    assert default_thinking == snapshot(
        {"max_tokens": 16000, "encode_thoughts_as_text": False}
    )


def test_param_processing_thinking_disabled() -> None:
    no_thinking = process_params({"thinking": {"level": "none"}}, 16000)
    assert no_thinking == snapshot(
        {
            "max_tokens": 16000,
            "encode_thoughts_as_text": False,
            "thinking": {"type": "disabled"},
        }
    )


def test_param_processing_thinking_by_level() -> None:
    result: dict[llm.ThinkingLevel, object] = {
        level: process_params({"thinking": {"level": level}}, 16000)
        for level in get_args(llm.ThinkingLevel)
    }
    assert result == snapshot(
        {
            "none": {
                "max_tokens": 16000,
                "encode_thoughts_as_text": False,
                "thinking": {"type": "disabled"},
            },
            "default": {"max_tokens": 16000, "encode_thoughts_as_text": False},
            "minimal": {
                "max_tokens": 16000,
                "encode_thoughts_as_text": False,
                "thinking": {"type": "enabled", "budget_tokens": 1024},
            },
            "low": {
                "max_tokens": 16000,
                "encode_thoughts_as_text": False,
                "thinking": {"type": "enabled", "budget_tokens": 3200},
            },
            "medium": {
                "max_tokens": 16000,
                "encode_thoughts_as_text": False,
                "thinking": {"type": "enabled", "budget_tokens": 6400},
            },
            "high": {
                "max_tokens": 16000,
                "encode_thoughts_as_text": False,
                "thinking": {"type": "enabled", "budget_tokens": 9600},
            },
            "max": {
                "max_tokens": 16000,
                "encode_thoughts_as_text": False,
                "thinking": {"type": "enabled", "budget_tokens": 12800},
            },
        }
    )


def test_decode_stream_usage_includes_cache_tokens() -> None:
    """Streamed input_tokens include cache tokens, matching decode_response."""
    stream_manager = MagicMock()
    stream = stream_manager.__enter__.return_value
    event = anthropic_types.RawMessageDeltaEvent(
        type="message_delta",
        delta=anthropic_types.raw_message_delta_event.Delta(stop_reason="end_turn"),
        usage=anthropic_types.MessageDeltaUsage(
            input_tokens=10,
            cache_read_input_tokens=200,
            cache_creation_input_tokens=30,
            output_tokens=5,
        ),
    )

    stream._raw_stream = iter([event])
    usage_chunks = [
        chunk
        for chunk in decode.decode_stream(stream_manager, include_thoughts=False)
        if isinstance(chunk, llm.UsageDeltaChunk)
    ]

    assert len(usage_chunks) == 1
    assert usage_chunks[0].input_tokens == 240
    assert usage_chunks[0].cache_read_tokens == 200
    assert usage_chunks[0].cache_write_tokens == 30


def test_decode_stream_usage_keeps_omitted_start_counts() -> None:
    """Cumulative deltas retain omitted fields and count each update once."""
    stream_manager = MagicMock()
    start = MagicMock()
    start.type = "message_start"
    start.message.usage.input_tokens = 10
    start.message.usage.output_tokens = 1
    start.message.usage.cache_read_input_tokens = 40
    start.message.usage.cache_creation_input_tokens = 5
    deltas = [
        anthropic_types.RawMessageDeltaEvent(
            type="message_delta",
            delta=anthropic_types.raw_message_delta_event.Delta(stop_reason="end_turn"),
            usage=anthropic_types.MessageDeltaUsage(
                input_tokens=None,
                cache_read_input_tokens=None,
                cache_creation_input_tokens=None,
                output_tokens=12,
            ),
        ),
        anthropic_types.RawMessageDeltaEvent(
            type="message_delta",
            delta=anthropic_types.raw_message_delta_event.Delta(stop_reason="end_turn"),
            usage=anthropic_types.MessageDeltaUsage(
                input_tokens=12,
                cache_read_input_tokens=45,
                cache_creation_input_tokens=6,
                output_tokens=15,
            ),
        ),
    ]
    stream_manager.__enter__.return_value._raw_stream = iter([start, *deltas])

    usage_chunks = [
        chunk
        for chunk in decode.decode_stream(stream_manager, include_thoughts=False)
        if isinstance(chunk, llm.UsageDeltaChunk)
    ]
    assert sum(chunk.input_tokens for chunk in usage_chunks) == 63
    assert sum(chunk.output_tokens for chunk in usage_chunks) == 15
    assert sum(chunk.cache_read_tokens for chunk in usage_chunks) == 45
    assert sum(chunk.cache_write_tokens for chunk in usage_chunks) == 6


def test_stream_payment_required_error() -> None:
    """402 APIStatusError is re-wrapped as PaymentRequiredError with status kept."""
    mock_stream_manager = MagicMock()
    mock_stream = MagicMock()
    mock_stream_manager.__enter__.return_value = mock_stream

    def raise_payment_required() -> NoReturn:
        raise AnthropicAPIStatusError(
            "Insufficient balance",
            response=MagicMock(status_code=402),
            body=None,
        )

    mock_stream._raw_stream.__iter__ = lambda self: raise_payment_required()

    model = llm.Model("anthropic/claude-sonnet-4-0")
    provider = model.provider
    assert isinstance(provider, AnthropicProvider)

    with patch.object(
        provider.client.messages, "stream", return_value=mock_stream_manager
    ):
        response = model.stream("test")

        with pytest.raises(llm.PaymentRequiredError) as exc_info:
            response.finish()

        assert exc_info.value.status_code == 402
        assert isinstance(exc_info.value.__cause__, AnthropicAPIStatusError)
