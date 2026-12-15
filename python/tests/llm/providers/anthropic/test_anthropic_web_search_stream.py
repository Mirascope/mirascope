"""Tests that streamed web search blocks are kept in `raw_message`.

With the web search tool, Anthropic returns `server_tool_use` and
`web_search_tool_result` blocks, and text blocks that cite the results. The raw
message is what gets sent back on the next turn, so a streamed response must keep
these blocks, as a non-streamed one does, or the model loses the search results.
"""

import json

import httpx
from anthropic import Anthropic

from mirascope import llm
from mirascope.llm.providers.anthropic._utils import beta_decode, decode

SEARCH_RESULT = {
    "type": "web_search_result",
    "title": "Bitcoin price",
    "url": "https://example.com/btc",
    "encrypted_content": "ENCRYPTED",
    "page_age": "2 days ago",
}

CITATION = {
    "type": "web_search_result_location",
    "cited_text": "Bitcoin traded near $87,000.",
    "url": "https://example.com/btc",
    "title": "Bitcoin price",
    "encrypted_index": "INDEX",
}


def _stream_response(request: httpx.Request) -> httpx.Response:
    events = [
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "server_tool_use",
                "id": "srvtoolu_1",
                "name": "web_search",
                "input": {},
            },
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"query": "bit'},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": 'coin price"}'},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {
                "type": "web_search_tool_result",
                "tool_use_id": "srvtoolu_1",
                "content": [SEARCH_RESULT],
            },
        },
        {"type": "content_block_stop", "index": 1},
        {
            "type": "content_block_start",
            "index": 2,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 2,
            "delta": {"type": "citations_delta", "citation": CITATION},
        },
        {
            "type": "content_block_delta",
            "index": 2,
            "delta": {"type": "text_delta", "text": "It was about $87,000."},
        },
        {"type": "content_block_stop", "index": 2},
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
            {
                "type": "server_tool_use",
                "id": "srvtoolu_1",
                "name": "web_search",
                "input": {"query": "bitcoin price"},
            },
            {
                "type": "web_search_tool_result",
                "tool_use_id": "srvtoolu_1",
                "content": [SEARCH_RESULT],
            },
            {
                "type": "text",
                "text": "It was about $87,000.",
                "citations": [CITATION],
            },
        ],
    }
)


def test_decode_stream_keeps_web_search_blocks_in_raw_message() -> None:
    with _client() as client:
        stream = client.messages.stream(
            model="claude-sonnet-4-5", max_tokens=10, messages=[]
        )
        chunks = list(decode.decode_stream(stream, include_thoughts=False))

    assert chunks[-1] == EXPECTED_RAW_MESSAGE
    # The server tool call is not surfaced as a regular tool call.
    assert not any(isinstance(chunk, llm.ToolCallStartChunk) for chunk in chunks)


def test_beta_decode_stream_keeps_web_search_blocks_in_raw_message() -> None:
    with _client() as client:
        stream = client.beta.messages.stream(
            model="claude-sonnet-4-5", max_tokens=10, messages=[]
        )
        chunks = list(beta_decode.beta_decode_stream(stream, include_thoughts=False))

    assert chunks[-1] == EXPECTED_RAW_MESSAGE
    assert not any(isinstance(chunk, llm.ToolCallStartChunk) for chunk in chunks)
