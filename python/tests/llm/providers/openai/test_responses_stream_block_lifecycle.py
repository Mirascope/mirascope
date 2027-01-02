"""Tests for OpenAI Responses stream block lifecycle edge cases."""

from typing import Any
from unittest.mock import patch

import pytest
from openai.types.responses import ResponseStreamEvent
from pydantic import TypeAdapter

from mirascope import llm

_EVENT_ADAPTER: TypeAdapter[ResponseStreamEvent] = TypeAdapter(ResponseStreamEvent)


def _response_payload(
    *,
    status: str = "completed",
    incomplete_details: dict[str, Any] | None = None,
    output: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": "resp_lifecycle",
        "object": "response",
        "created_at": 1,
        "status": status,
        "error": None,
        "incomplete_details": incomplete_details,
        "model": "gpt-5.6-terra",
        "output": output or [],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 10,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 20,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 30,
        },
    }


def _parse_events(raw_events: list[dict[str, Any]]) -> list[ResponseStreamEvent]:
    return [_EVENT_ADAPTER.validate_python(event) for event in raw_events]


def _stream_events(
    raw_events: list[dict[str, Any]],
    *,
    include_thoughts: bool = False,
) -> llm.StreamResponse:
    events = _parse_events(raw_events)
    params: llm.Params = (
        {"thinking": {"level": "medium", "include_thoughts": True}}
        if include_thoughts
        else {}
    )
    model = llm.Model("openai/gpt-5.6-terra:responses", **params)
    with patch(
        "openai.resources.responses.Responses.create", return_value=iter(events)
    ):
        response = model.stream("Say hi")
        response.finish()
    return response


@pytest.mark.asyncio
async def test_async_stream_empty_done_events_do_not_crash() -> None:
    """Async stream handles done events with no preceding delta without crashing."""
    events = _parse_events(
        [
            {
                "type": "response.output_text.done",
                "sequence_number": 1,
                "item_id": "msg_1",
                "output_index": 0,
                "content_index": 0,
                "text": "",
                "logprobs": [],
            },
            {
                "type": "response.completed",
                "sequence_number": 2,
                "response": _response_payload(),
            },
        ]
    )

    async def async_events() -> Any:  # noqa: ANN401
        for event in events:
            yield event

    async def create_stream(**kwargs: object) -> Any:  # noqa: ANN401
        return async_events()

    model = llm.Model("openai/gpt-5.6-terra:responses")
    with patch(
        "openai.resources.responses.AsyncResponses.create",
        side_effect=create_stream,
    ):
        response = await model.stream_async("Say hi")
        await response.finish()

    assert response.text() == ""
    assert response.chunks == []


@pytest.mark.parametrize(
    ("text", "expected_text"),
    [
        ("", ""),
        ("Hello from done", "Hello from done"),
    ],
)
def test_output_text_done_without_delta(text: str, expected_text: str) -> None:
    """`response.output_text.done` with no preceding delta does not crash and keeps text."""
    response = _stream_events(
        [
            {
                "type": "response.output_text.done",
                "sequence_number": 1,
                "item_id": "msg_1",
                "output_index": 0,
                "content_index": 0,
                "text": text,
                "logprobs": [],
            },
            {
                "type": "response.completed",
                "sequence_number": 2,
                "response": _response_payload(),
            },
        ]
    )

    assert response.text() == expected_text
    if expected_text:
        assert [c.type for c in response.chunks] == [
            "text_start_chunk",
            "text_chunk",
            "text_end_chunk",
        ]
    else:
        assert response.chunks == []


@pytest.mark.parametrize(
    ("refusal", "expected_text"),
    [
        ("", ""),
        ("I cannot help with that.", "I cannot help with that."),
    ],
)
def test_refusal_done_without_delta(refusal: str, expected_text: str) -> None:
    """`response.refusal.done` with no preceding delta records refusal without crashing."""
    response = _stream_events(
        [
            {
                "type": "response.refusal.done",
                "sequence_number": 1,
                "item_id": "msg_1",
                "output_index": 0,
                "content_index": 0,
                "refusal": refusal,
            },
            {
                "type": "response.completed",
                "sequence_number": 2,
                "response": _response_payload(),
            },
        ]
    )

    assert response.finish_reason == llm.FinishReason.REFUSAL
    assert response.text() == expected_text


@pytest.mark.parametrize(
    "done_event",
    [
        {
            "type": "response.reasoning_summary_text.done",
            "sequence_number": 1,
            "item_id": "rs_1",
            "output_index": 0,
            "summary_index": 0,
            "text": "",
        },
        {
            "type": "response.reasoning_text.done",
            "sequence_number": 1,
            "item_id": "rs_1",
            "output_index": 0,
            "content_index": 0,
            "text": "",
        },
    ],
)
def test_empty_reasoning_done_without_delta(done_event: dict[str, Any]) -> None:
    """Empty reasoning `.done` events without prior deltas do not crash."""
    response = _stream_events(
        [
            done_event,
            {
                "type": "response.completed",
                "sequence_number": 2,
                "response": _response_payload(),
            },
        ],
        include_thoughts=True,
    )

    assert response.thoughts == []
    assert response.chunks == []


def test_reasoning_done_with_text_and_no_delta() -> None:
    """Non-empty reasoning `.done` without prior deltas preserves the thought."""
    response = _stream_events(
        [
            {
                "type": "response.reasoning_summary_text.done",
                "sequence_number": 1,
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "text": "Thinking step",
            },
            {
                "type": "response.completed",
                "sequence_number": 2,
                "response": _response_payload(),
            },
        ],
        include_thoughts=True,
    )

    assert [t.thought for t in response.thoughts] == ["Thinking step"]
    assert [c.type for c in response.chunks] == [
        "thought_start_chunk",
        "thought_chunk",
        "thought_end_chunk",
    ]


def test_incomplete_stream_closes_open_text_thought_and_tool_call() -> None:
    """`response.incomplete` closes open blocks before emitting finish_reason."""
    text_response = _stream_events(
        [
            {
                "type": "response.output_text.delta",
                "sequence_number": 1,
                "item_id": "msg_1",
                "output_index": 0,
                "content_index": 0,
                "delta": "Partial",
                "logprobs": [],
            },
            {
                "type": "response.incomplete",
                "sequence_number": 2,
                "response": _response_payload(
                    status="incomplete",
                    incomplete_details={"reason": "max_output_tokens"},
                ),
            },
        ]
    )
    assert text_response.finish_reason == llm.FinishReason.MAX_TOKENS
    assert text_response.text() == "Partial"
    assert [c.type for c in text_response.chunks] == [
        "text_start_chunk",
        "text_chunk",
        "text_end_chunk",
    ]

    thought_response = _stream_events(
        [
            {
                "type": "response.reasoning_summary_text.delta",
                "sequence_number": 1,
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "delta": "Partial thought",
            },
            {
                "type": "response.incomplete",
                "sequence_number": 2,
                "response": _response_payload(
                    status="incomplete",
                    incomplete_details={"reason": "max_output_tokens"},
                ),
            },
        ],
        include_thoughts=True,
    )
    assert thought_response.finish_reason == llm.FinishReason.MAX_TOKENS
    assert [t.thought for t in thought_response.thoughts] == ["Partial thought"]
    assert [c.type for c in thought_response.chunks] == [
        "thought_start_chunk",
        "thought_chunk",
        "thought_end_chunk",
    ]

    tool_response = _stream_events(
        [
            {
                "type": "response.output_item.added",
                "sequence_number": 1,
                "output_index": 0,
                "item": {
                    "id": "fc_1",
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "get_weather",
                    "arguments": "",
                    "status": "in_progress",
                },
            },
            {
                "type": "response.function_call_arguments.delta",
                "sequence_number": 2,
                "item_id": "fc_1",
                "output_index": 0,
                "delta": '{"city": "Par',
            },
            {
                "type": "response.incomplete",
                "sequence_number": 3,
                "response": _response_payload(
                    status="incomplete",
                    incomplete_details={"reason": "max_output_tokens"},
                ),
            },
        ]
    )
    assert tool_response.finish_reason == llm.FinishReason.MAX_TOKENS
    assert [(tc.id, tc.name, tc.args) for tc in tool_response.tool_calls] == [
        ("call_1", "get_weather", '{"city": "Par')
    ]
    assert [c.type for c in tool_response.chunks] == [
        "tool_call_start_chunk",
        "tool_call_chunk",
        "tool_call_end_chunk",
    ]


def test_transitions_between_block_types_without_done_events() -> None:
    """Switching from thought to text to tool call without `.done` closes prior blocks."""
    response = _stream_events(
        [
            {
                "type": "response.reasoning_summary_text.delta",
                "sequence_number": 1,
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "delta": "Plan",
            },
            {
                "type": "response.output_text.delta",
                "sequence_number": 2,
                "item_id": "msg_1",
                "output_index": 1,
                "content_index": 0,
                "delta": "Calling tool",
                "logprobs": [],
            },
            {
                "type": "response.output_item.added",
                "sequence_number": 3,
                "output_index": 2,
                "item": {
                    "type": "function_call",
                    "call_id": "call_unnamed",
                    "name": "ping",
                    "arguments": "",
                    "status": "in_progress",
                },
            },
            {
                "type": "response.completed",
                "sequence_number": 4,
                "response": _response_payload(),
            },
        ],
        include_thoughts=True,
    )

    assert [t.thought for t in response.thoughts] == ["Plan"]
    assert response.text() == "Calling tool"
    assert [(tc.id, tc.name, tc.args) for tc in response.tool_calls] == [
        ("call_unnamed", "ping", "{}")
    ]
    assert [c.type for c in response.chunks] == [
        "thought_start_chunk",
        "thought_chunk",
        "thought_end_chunk",
        "text_start_chunk",
        "text_chunk",
        "text_end_chunk",
        "tool_call_start_chunk",
        "tool_call_end_chunk",
    ]


def test_text_to_thought_and_refusal_transitions_without_done() -> None:
    """Switching from text to thought and from thought to refusal closes prior blocks."""
    response = _stream_events(
        [
            {
                "type": "response.output_text.delta",
                "sequence_number": 1,
                "item_id": "msg_1",
                "output_index": 0,
                "content_index": 0,
                "delta": "Intro",
                "logprobs": [],
            },
            {
                "type": "response.reasoning_text.delta",
                "sequence_number": 2,
                "item_id": "rs_1",
                "output_index": 1,
                "content_index": 0,
                "delta": "Checking policy",
            },
            {
                "type": "response.refusal.delta",
                "sequence_number": 3,
                "item_id": "msg_2",
                "output_index": 2,
                "content_index": 0,
                "delta": "Refused",
            },
            {
                "type": "response.refusal.done",
                "sequence_number": 4,
                "item_id": "msg_2",
                "output_index": 2,
                "content_index": 0,
                "refusal": "Refused",
            },
            {
                "type": "response.completed",
                "sequence_number": 5,
                "response": _response_payload(),
            },
        ],
        include_thoughts=True,
    )

    assert response.finish_reason == llm.FinishReason.REFUSAL
    assert [t.text for t in response.texts] == ["Intro", "Refused"]
    assert [t.thought for t in response.thoughts] == ["Checking policy"]
    assert [c.type for c in response.chunks] == [
        "text_start_chunk",
        "text_chunk",
        "text_end_chunk",
        "thought_start_chunk",
        "thought_chunk",
        "thought_end_chunk",
        "text_start_chunk",
        "text_chunk",
        "text_end_chunk",
    ]


def test_hidden_thoughts_do_not_emit_chunks_on_incomplete_or_done() -> None:
    """When include_thoughts=False, closing or finalizing thoughts emits no thought chunks."""
    response = _stream_events(
        [
            {
                "type": "response.reasoning_summary_text.done",
                "sequence_number": 1,
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "text": "Hidden summary",
            },
            {
                "type": "response.reasoning_summary_text.delta",
                "sequence_number": 2,
                "item_id": "rs_2",
                "output_index": 1,
                "summary_index": 0,
                "delta": "Cut off hidden thought",
            },
            {
                "type": "response.incomplete",
                "sequence_number": 3,
                "response": _response_payload(
                    status="incomplete",
                    incomplete_details={"reason": "max_output_tokens"},
                ),
            },
        ],
        include_thoughts=False,
    )

    assert response.finish_reason == llm.FinishReason.MAX_TOKENS
    assert response.thoughts == []
    assert response.chunks == []


@pytest.mark.parametrize("include_thoughts", [True, False])
def test_reasoning_delta_followed_by_done(include_thoughts: bool) -> None:
    """Normal reasoning delta followed by done closes the thought block cleanly."""
    response = _stream_events(
        [
            {
                "type": "response.reasoning_summary_text.delta",
                "sequence_number": 1,
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "delta": "Step 1",
            },
            {
                "type": "response.reasoning_summary_text.done",
                "sequence_number": 2,
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "text": "Step 1",
            },
            {
                "type": "response.completed",
                "sequence_number": 3,
                "response": _response_payload(),
            },
        ],
        include_thoughts=include_thoughts,
    )

    if include_thoughts:
        assert [t.thought for t in response.thoughts] == ["Step 1"]
        assert [c.type for c in response.chunks] == [
            "thought_start_chunk",
            "thought_chunk",
            "thought_end_chunk",
        ]
    else:
        assert response.thoughts == []
        assert response.chunks == []
