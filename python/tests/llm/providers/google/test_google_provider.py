"""Tests for llm.providers.GoogleProvider."""

from collections.abc import AsyncIterator, Iterator
from typing import get_args
from unittest.mock import MagicMock, patch

import httpx
import pytest
from google.genai import types as genai_types
from google.genai.errors import (
    ClientError as GoogleClientError,
    ServerError as GoogleServerError,
)
from google.genai.types import GenerateContentResponse, ThinkingLevel
from inline_snapshot import snapshot

from mirascope import llm
from mirascope.llm.providers.google._utils.decode import (
    _decode_usage,  # pyright: ignore[reportPrivateUsage]
    decode_async_stream,
    decode_response,
    decode_stream,
)
from mirascope.llm.providers.google._utils.encode import google_thinking_config
from mirascope.llm.providers.google._utils.errors import map_google_error
from mirascope.llm.providers.google.provider import GoogleProvider
from mirascope.llm.responses import FinishReasonChunk, Usage, UsageDeltaChunk


def test_custom_base_url() -> None:
    """Test that custom base URL is used for API requests."""
    example_url = "https://example.com"

    with patch("mirascope.llm.providers.google.provider.Client") as mock_client_class:
        mock_client_instance = MagicMock()
        mock_client_class.return_value = mock_client_instance

        google_client = llm.register_provider("google", base_url=example_url)

        mock_client_class.assert_called_once()
        call_args = mock_client_class.call_args
        assert call_args.kwargs["http_options"] is not None
        assert call_args.kwargs["http_options"].base_url == example_url

        assert google_client.client is mock_client_instance


def test_stream_rate_limit_error() -> None:
    """Test that Google ServerError with 429 is caught and re-wrapped during streaming calls."""
    model = llm.Model("google/gemini-2.0-flash")
    provider = model.provider
    assert isinstance(provider, GoogleProvider)

    # Create a mock stream that raises ServerError with 429
    def mock_stream() -> Iterator[GenerateContentResponse]:
        raise GoogleServerError(429, {"error": {"message": "Rate limit exceeded"}})
        yield  # pragma: no cover

    # Patch the client to return our mock stream
    with patch.object(
        provider.client.models,
        "generate_content_stream",
        return_value=mock_stream(),
    ):
        # Try to stream and expect RateLimitError
        response = model.stream("test")

        with pytest.raises(llm.RateLimitError) as exc_info:
            response.finish()

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert isinstance(exc_info.value.__cause__, GoogleServerError)


@pytest.mark.asyncio
async def test_async_stream_rate_limit_error() -> None:
    """Test that Google ServerError with 429 is caught and re-wrapped during async streaming calls."""
    model = llm.Model("google/gemini-2.0-flash")
    provider = model.provider
    assert isinstance(provider, GoogleProvider)

    # Create a mock async stream that raises ServerError with 429
    async def mock_async_stream() -> AsyncIterator[GenerateContentResponse]:
        raise GoogleServerError(429, {"error": {"message": "Rate limit exceeded"}})
        yield  # pragma: no cover

    # Patch the async client to return our mock stream
    with patch.object(
        provider.client.aio.models,
        "generate_content_stream",
        return_value=mock_async_stream(),
    ):
        # Try to stream and expect RateLimitError
        response = await model.stream_async("test")

        with pytest.raises(llm.RateLimitError) as exc_info:
            await response.finish()

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert isinstance(exc_info.value.__cause__, GoogleServerError)


def test_call_rate_limit_error() -> None:
    """Test that Google ServerError with 429 is caught and re-wrapped during non-streaming calls."""
    model = llm.Model("google/gemini-2.0-flash")
    provider = model.provider
    assert isinstance(provider, GoogleProvider)

    # Patch the client to raise ServerError with 429
    with patch.object(
        provider.client.models,
        "generate_content",
        side_effect=GoogleServerError(
            429, {"error": {"message": "Rate limit exceeded"}}
        ),
    ):
        # Try to call and expect RateLimitError
        with pytest.raises(llm.RateLimitError) as exc_info:
            model.call("test")

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert isinstance(exc_info.value.__cause__, GoogleServerError)


@pytest.mark.asyncio
async def test_async_call_rate_limit_error() -> None:
    """Test that Google ServerError with 429 is caught and re-wrapped during async non-streaming calls."""
    model = llm.Model("google/gemini-2.0-flash")
    provider = model.provider
    assert isinstance(provider, GoogleProvider)

    # Patch the async client to raise ServerError with 429
    with patch.object(
        provider.client.aio.models,
        "generate_content",
        side_effect=GoogleServerError(
            429, {"error": {"message": "Rate limit exceeded"}}
        ),
    ):
        # Try to call and expect RateLimitError
        with pytest.raises(llm.RateLimitError) as exc_info:
            await model.call_async("test")

        # Verify it's wrapped as mirascope RateLimitError and has proper chaining
        assert isinstance(exc_info.value, llm.RateLimitError)
        assert isinstance(exc_info.value.__cause__, GoogleServerError)


@pytest.mark.parametrize(
    ("httpx_error", "expected"),
    [
        (httpx.ConnectError("connection refused"), llm.ConnectionError),
        (httpx.ReadError("connection reset"), llm.ConnectionError),
        (httpx.ConnectTimeout("connect timed out"), llm.TimeoutError),
        (httpx.ReadTimeout("read timed out"), llm.TimeoutError),
    ],
)
def test_call_httpx_transport_error(
    httpx_error: Exception, expected: type[llm.ProviderError]
) -> None:
    """Test that httpx transport errors re-raised by google-genai are wrapped."""
    model = llm.Model("google/gemini-2.0-flash")
    provider = model.provider
    assert isinstance(provider, GoogleProvider)

    with (
        patch.object(
            provider.client.models, "generate_content", side_effect=httpx_error
        ),
        pytest.raises(expected) as exc_info,
    ):
        model.call("test")

    assert exc_info.value.__cause__ is httpx_error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("httpx_error", "expected"),
    [
        (httpx.ConnectError("connection refused"), llm.ConnectionError),
        (httpx.ReadError("connection reset"), llm.ConnectionError),
        (httpx.ReadTimeout("read timed out"), llm.TimeoutError),
    ],
)
async def test_async_call_httpx_transport_error(
    httpx_error: Exception, expected: type[llm.ProviderError]
) -> None:
    """Test that httpx transport errors are wrapped during async calls."""
    model = llm.Model("google/gemini-2.0-flash")
    provider = model.provider
    assert isinstance(provider, GoogleProvider)

    with (
        patch.object(
            provider.client.aio.models, "generate_content", side_effect=httpx_error
        ),
        pytest.raises(expected),
    ):
        await model.call_async("test")


def test_map_google_error_not_google_error() -> None:
    """Test that non-Google errors return ProviderError."""
    result = map_google_error(Exception("test"))
    assert result == llm.ProviderError


def test_map_google_error_permission_denied() -> None:
    """Test that 403 errors map to PermissionError."""
    error = GoogleClientError(403, {"error": {"message": "Permission denied"}})
    result = map_google_error(error)
    assert result == llm.PermissionError


def test_map_google_error_not_found() -> None:
    """Test that 404 errors map to NotFoundError."""
    error = GoogleClientError(404, {"error": {"message": "Not found"}})
    result = map_google_error(error)
    assert result == llm.NotFoundError


def test_map_google_error_bad_request() -> None:
    """Test that 400/422 errors map to BadRequestError."""
    error_400 = GoogleClientError(400, {"error": {"message": "Bad request"}})
    result_400 = map_google_error(error_400)
    assert result_400 == llm.BadRequestError

    error_422 = GoogleClientError(422, {"error": {"message": "Unprocessable"}})
    result_422 = map_google_error(error_422)
    assert result_422 == llm.BadRequestError


def test_map_google_error_server_error() -> None:
    """Test that 5xx server errors map to ServerError."""
    error_500 = GoogleServerError(500, {"error": {"message": "Internal server error"}})
    result_500 = map_google_error(error_500)
    assert result_500 == llm.ServerError

    error_503 = GoogleServerError(503, {"error": {"message": "Service unavailable"}})
    result_503 = map_google_error(error_503)
    assert result_503 == llm.ServerError


def test_map_google_error_fallback() -> None:
    """Test that unknown error codes fall back to APIError."""
    # Test an unknown client error code
    error = GoogleClientError(418, {"error": {"message": "I'm a teapot"}})
    result = map_google_error(error)
    assert result == llm.APIError


def test_google_thinking_config_levels_2_5() -> None:
    """Test thinking config computation for Gemini 2.5 models."""

    results = {}
    for level in get_args(llm.ThinkingLevel):
        results[level] = google_thinking_config(
            {"level": level}, max_tokens=None, model_id="google/gemini-2.5-flash"
        )
    assert results == snapshot(
        {
            "none": {"thinking_budget": 0},
            "default": {"thinking_budget": -1},
            "minimal": {"thinking_budget": 1600},
            "low": {"thinking_budget": 3200},
            "medium": {"thinking_budget": 6400},
            "high": {"thinking_budget": 9600},
            "max": {"thinking_budget": 12800},
        }
    )


def test_google_thinking_config_levels_3_flash() -> None:
    """Test thinking config computation for Gemini 3 flash models."""

    results = {}
    for level in get_args(llm.ThinkingLevel):
        results[level] = google_thinking_config(
            {"level": level}, max_tokens=None, model_id="google/gemini-3-flash"
        )
    assert results == snapshot(
        {
            "none": {"thinking_level": ThinkingLevel.MINIMAL},
            "default": {"thinking_level": ThinkingLevel.THINKING_LEVEL_UNSPECIFIED},
            "minimal": {"thinking_level": ThinkingLevel.MINIMAL},
            "low": {"thinking_level": ThinkingLevel.LOW},
            "medium": {"thinking_level": ThinkingLevel.MEDIUM},
            "high": {"thinking_level": ThinkingLevel.HIGH},
            "max": {"thinking_level": ThinkingLevel.HIGH},
        }
    )


def test_google_thinking_config_levels_3_pro() -> None:
    """Test thinking config computation for Gemini 3 pro models."""

    results = {}
    for level in get_args(llm.ThinkingLevel):
        results[level] = google_thinking_config(
            {"level": level}, max_tokens=None, model_id="google/gemini-3-pro"
        )
    assert results == snapshot(
        {
            "none": {"thinking_level": ThinkingLevel.LOW},
            "default": {"thinking_level": ThinkingLevel.THINKING_LEVEL_UNSPECIFIED},
            "minimal": {"thinking_level": ThinkingLevel.LOW},
            "low": {"thinking_level": ThinkingLevel.LOW},
            "medium": {"thinking_level": ThinkingLevel.HIGH},
            "high": {"thinking_level": ThinkingLevel.HIGH},
            "max": {"thinking_level": ThinkingLevel.HIGH},
        }
    )


def test_google_thinking_config_include_thoughts() -> None:
    """Test include_thoughts flag is respected."""
    result = google_thinking_config(
        {"level": "low", "include_thoughts": False},
        max_tokens=1000,
        model_id="google/gemini-3.0-flash",
    )
    assert result.get("include_thoughts") is False

    result = google_thinking_config(
        {"level": "low", "include_thoughts": True},
        max_tokens=1000,
        model_id="google/gemini-2.5-flash",
    )
    assert result.get("include_thoughts") is True


def test_google_thinking_config_unknown_model() -> None:
    """Test unknown model defaults to 2.5 behavior."""
    result = google_thinking_config(
        {"level": "low"}, max_tokens=1000, model_id="google/gemini-unknown-model"
    )
    assert result.get("thinking_budget") == 200  # 20% of 1000


def test_decode_response_preserves_signature_without_text() -> None:
    content = genai_types.Content(
        role="model",
        parts=[
            genai_types.Part(text="answer"),
            genai_types.Part(text="", thought_signature=b"signature"),
        ],
    )
    response = GenerateContentResponse(
        candidates=[genai_types.Candidate(content=content)]
    )

    message, _, _ = decode_response(
        response, "google/gemini-3-flash", include_thoughts=False
    )

    assert message.content == [llm.Text(text="answer")]
    assert message.raw_message == content.model_dump()


@pytest.mark.parametrize("include_thoughts", [False, True])
def test_decode_stream_preserves_signature_without_summary(
    include_thoughts: bool,
) -> None:
    content = genai_types.Content(
        role="model",
        parts=[
            genai_types.Part(thought=True, thought_signature=b"signature"),
            genai_types.Part(text="answer"),
        ],
    )
    response = GenerateContentResponse(
        candidates=[
            genai_types.Candidate(
                content=content, finish_reason=genai_types.FinishReason.STOP
            )
        ]
    )

    chunks = list(decode_stream(iter([response]), include_thoughts=include_thoughts))

    assert chunks[1:] == [
        llm.TextStartChunk(),
        llm.TextChunk(delta="answer"),
        llm.TextEndChunk(),
        llm.RawMessageChunk(raw_message=content.model_dump()),
    ]


def test_decode_usage_with_thinking_tokens() -> None:
    """Test that non-streaming _decode_usage folds thoughts_token_count into output_tokens."""
    usage_metadata = genai_types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        candidates_token_count=50,
        thoughts_token_count=30,
        cached_content_token_count=10,
    )
    usage = _decode_usage(usage_metadata)
    assert usage is not None
    assert usage.input_tokens == 100
    assert usage.output_tokens == 80  # candidates (50) + thoughts (30)
    assert usage.reasoning_tokens == 30
    assert usage.cache_read_tokens == 10
    assert usage.total_tokens == 180


def test_decode_stream_usage_with_thinking_tokens() -> None:
    """Test that streaming decode_stream folds thoughts_token_count into output_tokens."""
    usage_metadata = genai_types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        candidates_token_count=50,
        thoughts_token_count=30,
        cached_content_token_count=10,
    )
    chunk = genai_types.GenerateContentResponse(
        candidates=[
            genai_types.Candidate(
                content=genai_types.Content(parts=[genai_types.Part(text="hello")]),
                finish_reason=genai_types.FinishReason.STOP,
            )
        ],
        usage_metadata=usage_metadata,
    )
    chunks = list(decode_stream(iter([chunk]), include_thoughts=True))
    usage_chunks = [c for c in chunks if isinstance(c, UsageDeltaChunk)]
    assert len(usage_chunks) == 1
    delta = usage_chunks[0]
    assert delta.input_tokens == 100
    assert delta.output_tokens == 80  # candidates (50) + thoughts (30)
    assert delta.reasoning_tokens == 30
    assert delta.cache_read_tokens == 10


def test_decode_stream_multi_chunk_progressive_usage() -> None:
    """Test multi-chunk stream accumulating progressive thought and candidate tokens."""
    u1 = genai_types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        candidates_token_count=0,
        thoughts_token_count=25,
    )
    c1 = genai_types.GenerateContentResponse(
        candidates=[
            genai_types.Candidate(
                content=genai_types.Content(
                    parts=[genai_types.Part(thought=True, text="thinking...")]
                )
            )
        ],
        usage_metadata=u1,
    )

    u2 = genai_types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        candidates_token_count=50,
        thoughts_token_count=35,
    )
    c2 = genai_types.GenerateContentResponse(
        candidates=[
            genai_types.Candidate(
                content=genai_types.Content(parts=[genai_types.Part(text="done")]),
                finish_reason=genai_types.FinishReason.STOP,
            )
        ],
        usage_metadata=u2,
    )

    accumulated_usage = Usage()
    for item in decode_stream(iter([c1, c2]), include_thoughts=True):
        if isinstance(item, UsageDeltaChunk):
            accumulated_usage.input_tokens += item.input_tokens
            accumulated_usage.output_tokens += item.output_tokens
            accumulated_usage.reasoning_tokens += item.reasoning_tokens

    assert accumulated_usage.input_tokens == 100
    assert accumulated_usage.output_tokens == 85  # candidates (50) + thoughts (35)
    assert accumulated_usage.reasoning_tokens == 35
    assert accumulated_usage.total_tokens == 185


def _contentless_final_chunk() -> genai_types.GenerateContentResponse:
    """A final chunk that carries finish_reason and usage but no content parts."""
    return genai_types.GenerateContentResponse(
        candidates=[
            genai_types.Candidate(finish_reason=genai_types.FinishReason.MAX_TOKENS)
        ],
        usage_metadata=genai_types.GenerateContentResponseUsageMetadata(
            prompt_token_count=100,
            candidates_token_count=0,
            thoughts_token_count=50,
        ),
    )


def test_decode_stream_keeps_finish_reason_and_usage_without_content() -> None:
    """A final chunk with no content parts must still report finish reason and usage."""
    chunks = list(
        decode_stream(iter([_contentless_final_chunk()]), include_thoughts=True)
    )
    finish = [c for c in chunks if isinstance(c, FinishReasonChunk)]
    usage = [c for c in chunks if isinstance(c, UsageDeltaChunk)]
    assert [c.finish_reason for c in finish] == [llm.FinishReason.MAX_TOKENS]
    assert len(usage) == 1
    assert usage[0].input_tokens == 100
    assert usage[0].output_tokens == 50


def test_decode_stream_keeps_usage_without_candidate() -> None:
    """A usage-only stream chunk need not include a candidate."""
    chunk = genai_types.GenerateContentResponse(
        candidates=[],
        usage_metadata=genai_types.GenerateContentResponseUsageMetadata(
            prompt_token_count=100,
            candidates_token_count=25,
        ),
    )
    chunks = list(decode_stream(iter([chunk]), include_thoughts=False))
    usage = [c for c in chunks if isinstance(c, UsageDeltaChunk)]
    assert len(usage) == 1
    assert usage[0].input_tokens == 100
    assert usage[0].output_tokens == 25


@pytest.mark.asyncio
async def test_decode_async_stream_keeps_finish_reason_and_usage_without_content() -> (
    None
):
    """Async variant: a final chunk with no content parts keeps finish reason and usage."""

    async def async_chunks() -> AsyncIterator[genai_types.GenerateContentResponse]:
        yield _contentless_final_chunk()

    chunks = [
        c async for c in decode_async_stream(async_chunks(), include_thoughts=True)
    ]
    assert [c.finish_reason for c in chunks if isinstance(c, FinishReasonChunk)] == [
        llm.FinishReason.MAX_TOKENS
    ]
    assert len([c for c in chunks if isinstance(c, UsageDeltaChunk)]) == 1


@pytest.mark.asyncio
async def test_decode_async_stream_usage_with_thinking_tokens() -> None:
    """Test that async streaming folds thoughts_token_count into output_tokens."""

    async def async_chunks() -> AsyncIterator[genai_types.GenerateContentResponse]:
        u1 = genai_types.GenerateContentResponseUsageMetadata(
            prompt_token_count=100,
            candidates_token_count=0,
            thoughts_token_count=20,
        )
        yield genai_types.GenerateContentResponse(
            candidates=[
                genai_types.Candidate(
                    content=genai_types.Content(
                        parts=[genai_types.Part(thought=True, text="thinking...")]
                    )
                )
            ],
            usage_metadata=u1,
        )
        u2 = genai_types.GenerateContentResponseUsageMetadata(
            prompt_token_count=100,
            candidates_token_count=40,
            thoughts_token_count=30,
        )
        yield genai_types.GenerateContentResponse(
            candidates=[
                genai_types.Candidate(
                    content=genai_types.Content(parts=[genai_types.Part(text="done")]),
                    finish_reason=genai_types.FinishReason.STOP,
                )
            ],
            usage_metadata=u2,
        )

    accumulated_usage = Usage()
    async for item in decode_async_stream(async_chunks(), include_thoughts=True):
        if isinstance(item, UsageDeltaChunk):
            accumulated_usage.input_tokens += item.input_tokens
            accumulated_usage.output_tokens += item.output_tokens
            accumulated_usage.reasoning_tokens += item.reasoning_tokens

    assert accumulated_usage.input_tokens == 100
    assert accumulated_usage.output_tokens == 70  # candidates (40) + thoughts (30)
    assert accumulated_usage.reasoning_tokens == 30
    assert accumulated_usage.total_tokens == 170


def test_decode_response_tool_call_without_args() -> None:
    """A tool call without `args`, as Gemini sends for a no-argument tool, decodes."""
    response = genai_types.GenerateContentResponse(
        candidates=[
            genai_types.Candidate(
                content=genai_types.Content(
                    role="model",
                    parts=[
                        genai_types.Part(
                            function_call=genai_types.FunctionCall(name="get_time")
                        )
                    ],
                ),
                finish_reason=genai_types.FinishReason.STOP,
            )
        ]
    )
    message, _, _ = decode_response(
        response, "google/gemini-3.8-flash", include_thoughts=False
    )
    assert message.content == [
        llm.ToolCall(id="google_unknown_tool_id", name="get_time", args="{}")
    ]


def test_decode_usage_without_candidates_token_count() -> None:
    """Gemini omits candidates_token_count when thinking spent the whole budget."""
    usage_metadata = genai_types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        thoughts_token_count=30,
    )
    usage = _decode_usage(usage_metadata)
    assert usage is not None
    assert usage.input_tokens == 100
    assert usage.output_tokens == 30
    assert usage.reasoning_tokens == 30
