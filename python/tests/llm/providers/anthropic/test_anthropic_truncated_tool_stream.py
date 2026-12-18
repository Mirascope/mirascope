"""Tests that a stream cut off by `max_tokens` inside a tool call still decodes.

Anthropic closes the open `tool_use` block before reporting `max_tokens`, so the
block's streamed JSON input can be incomplete. The stream should still finish with
`FinishReason.MAX_TOKENS` instead of raising on the incomplete JSON.
"""

import json
from collections.abc import Sequence

import httpx
from anthropic import Anthropic

from mirascope import llm
from mirascope.llm.providers.anthropic._utils import beta_decode, decode


def _stream_response(request: httpx.Request) -> httpx.Response:
    events = [
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "list_files",
                "input": {},
            },
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_2",
                "name": "write_file",
                "input": {},
            },
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {
                "type": "input_json_delta",
                "partial_json": '{"path": "notes.md", ',
            },
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '"content": "# No'},
        },
        {"type": "content_block_stop", "index": 1},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "max_tokens", "stop_sequence": None},
            "usage": {"output_tokens": 16},
        },
    ]
    body = "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    )
    return httpx.Response(
        200,
        request=request,
        headers={"content-type": "text/event-stream"},
        content=body,
    )


def _client() -> Anthropic:
    return Anthropic(
        api_key="test",
        http_client=httpx.Client(transport=httpx.MockTransport(_stream_response)),
    )


EXPECTED_RAW_MESSAGE = llm.RawMessageChunk(
    raw_message={
        "role": "assistant",
        "content": [
            {"type": "tool_use", "id": "toolu_1", "name": "list_files", "input": {}},
            {
                "type": "tool_use",
                "id": "toolu_2",
                "name": "write_file",
                "input": {"path": "notes.md"},
            },
        ],
    }
)


def _assert_truncated_tool_call_decoded(chunks: Sequence[object]) -> None:
    assert llm.ToolCallEndChunk(id="toolu_2") in chunks
    finish_reasons = [
        getattr(chunk, "finish_reason", None)
        for chunk in chunks
        if getattr(chunk, "type", None) == "finish_reason_chunk"
    ]
    assert finish_reasons == [llm.FinishReason.MAX_TOKENS]
    assert chunks[-1] == EXPECTED_RAW_MESSAGE


def test_decode_stream_handles_tool_input_cut_off_by_max_tokens() -> None:
    with _client() as client:
        stream = client.messages.stream(
            model="claude-sonnet-4-5", max_tokens=16, messages=[]
        )
        chunks = list(decode.decode_stream(stream, include_thoughts=False))

    _assert_truncated_tool_call_decoded(chunks)


def test_beta_decode_stream_handles_tool_input_cut_off_by_max_tokens() -> None:
    with _client() as client:
        stream = client.beta.messages.stream(
            model="claude-sonnet-4-5", max_tokens=16, messages=[]
        )
        chunks = list(beta_decode.beta_decode_stream(stream, include_thoughts=False))

    _assert_truncated_tool_call_decoded(chunks)
