"""Failed Responses streams must not look like successful responses."""

from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
from openai.types.responses import ResponseStreamEvent
from pydantic import TypeAdapter

from mirascope import llm

_EVENT_ADAPTER: TypeAdapter[ResponseStreamEvent] = TypeAdapter(ResponseStreamEvent)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            {"code": "server_error", "message": "The model crashed."},
            "server_error: The model crashed.",
        ),
        (None, "unknown_error: no error message"),
    ],
)
def test_failed_responses_stream_raises_api_error(
    error: dict[str, str] | None, expected: str
) -> None:
    event = _EVENT_ADAPTER.validate_python(
        {
            "type": "response.failed",
            "sequence_number": 1,
            "response": {
                "id": "resp_1",
                "object": "response",
                "created_at": 1,
                "status": "failed",
                "error": error,
                "incomplete_details": None,
                "model": "gpt-5.6-terra",
                "output": [],
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": [],
            },
        }
    )

    model = llm.Model("openai/gpt-5.6-terra:responses")
    with patch(
        "openai.resources.responses.Responses.create", return_value=iter([event])
    ):
        response = model.stream("Say hi")
        with pytest.raises(llm.APIError, match=expected) as exc_info:
            response.finish()

    assert exc_info.value.provider == "openai"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["server_error", None])
async def test_error_event_interrupts_partial_response(code: str | None) -> None:
    delta = _EVENT_ADAPTER.validate_python(
        {
            "type": "response.output_text.delta",
            "sequence_number": 1,
            "item_id": "msg_1",
            "output_index": 0,
            "content_index": 0,
            "delta": "Partial",
            "logprobs": [],
        }
    )
    error = _EVENT_ADAPTER.validate_python(
        {
            "type": "error",
            "sequence_number": 2,
            "code": code,
            "message": "Stream interrupted",
            "param": None,
        }
    )

    async def events() -> AsyncIterator[ResponseStreamEvent]:
        yield delta
        yield error

    model = llm.Model("openai/gpt-4o:responses")
    with patch(
        "openai.resources.responses.Responses.create", return_value=iter([delta, error])
    ):
        response = model.stream("Say hi")
        assert next(response.text_stream()) == "Partial"
        with pytest.raises(llm.APIError) as sync_error:
            response.finish()

    with patch(
        "openai.resources.responses.AsyncResponses.create", return_value=events()
    ):
        async_response = await model.stream_async("Say hi")
        assert await anext(async_response.text_stream()) == "Partial"
        with pytest.raises(llm.APIError) as async_error:
            await async_response.finish()

    for exc in (sync_error.value, async_error.value):
        assert (
            str(exc)
            == f"OpenAI response failed: {code or 'unknown_error'}: Stream interrupted"
        )
        assert exc.provider == "openai"
        assert exc.status_code is None
