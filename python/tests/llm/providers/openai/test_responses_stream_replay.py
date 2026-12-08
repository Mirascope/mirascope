"""All readers of a Responses stream observe its terminal outcome."""

import json

import httpx
import pytest
from openai import AsyncOpenAI, OpenAI
from pydantic import BaseModel

from mirascope import llm
from mirascope.llm.providers.openai.responses.provider import OpenAIResponsesProvider


class Item(BaseModel):
    label: str


TEXT = '{"label":"example"}'
MODEL_ID = "openai/gpt-4o:responses"
BASE_URL = "https://provider.invalid/v1"


def _assert_item(partial: object) -> None:
    assert isinstance(partial, BaseModel)
    assert partial.model_dump() == {"label": "example"}


@pytest.fixture
def replay_source(
    failed: bool,
) -> tuple[OpenAIResponsesProvider, httpx.MockTransport, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    terminal = "failed" if failed else "completed"
    events = [
        {
            "type": "response.output_text.delta",
            "sequence_number": 1,
            "item_id": "msg_1",
            "output_index": 0,
            "content_index": 0,
            "delta": TEXT,
        },
        {
            "type": "response.output_text.done",
            "sequence_number": 2,
            "item_id": "msg_1",
            "output_index": 0,
            "content_index": 0,
            "text": TEXT,
        },
        {
            "type": f"response.{terminal}",
            "sequence_number": 3,
            "response": {
                "id": "resp_1",
                "object": "response",
                "created_at": 1,
                "status": terminal,
                "error": {"code": "server_error", "message": "fixture terminal failure"}
                if failed
                else None,
                "incomplete_details": None,
                "model": "gpt-4o",
                "output": [],
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": [],
                "usage": None,
            },
        },
    ]
    body = "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    )

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url == f"{BASE_URL}/responses"
        assert request.method == "POST"
        assert json.loads(request.content)["stream"] is True
        requests.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text=body
        )

    provider = llm.register_provider("openai:responses", api_key="fixture")
    assert isinstance(provider, OpenAIResponsesProvider)
    return provider, httpx.MockTransport(respond), requests


@pytest.mark.parametrize("failed", [True, False])
def test_sequential_responses_readers(
    failed: bool,
    replay_source: tuple[
        OpenAIResponsesProvider, httpx.MockTransport, list[httpx.Request]
    ],
) -> None:
    provider, transport, requests = replay_source
    with OpenAI(
        api_key="fixture",
        base_url=BASE_URL,
        http_client=httpx.Client(transport=transport),
    ) as client:
        provider.client = client
        response = llm.Model(MODEL_ID).stream(
            "Return an item", format=llm.format(Item, mode="strict")
        )
        text = response.text_stream()
        assert next(text) == TEXT
        if failed:
            with pytest.raises(llm.APIError, match="fixture terminal failure") as first:
                list(text)
            replay = response.structured_stream()
            _assert_item(next(replay))
            with pytest.raises(
                llm.APIError, match="fixture terminal failure"
            ) as second:
                next(replay)
            assert second.value.provider == first.value.provider
            assert not response.consumed
            with pytest.raises(llm.APIError, match="fixture terminal failure"):
                response.finish()
        else:
            assert list(text) == ["\n"]
            [partial] = response.structured_stream()
            _assert_item(partial)
            response.finish()
            assert response.consumed
        assert len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [True, False])
async def test_sequential_responses_async_readers(
    failed: bool,
    replay_source: tuple[
        OpenAIResponsesProvider, httpx.MockTransport, list[httpx.Request]
    ],
) -> None:
    provider, transport, requests = replay_source
    async with AsyncOpenAI(
        api_key="fixture",
        base_url=BASE_URL,
        http_client=httpx.AsyncClient(transport=transport),
    ) as client:
        provider.async_client = client
        response = await llm.Model(MODEL_ID).stream_async(
            "Return an item", format=llm.format(Item, mode="strict")
        )
        text = response.text_stream()
        assert await anext(text) == TEXT
        if failed:
            with pytest.raises(llm.APIError, match="fixture terminal failure") as first:
                _ = [delta async for delta in text]
            replay = response.structured_stream()
            _assert_item(await anext(replay))
            with pytest.raises(
                llm.APIError, match="fixture terminal failure"
            ) as second:
                await anext(replay)
            assert second.value.provider == first.value.provider
            assert not response.consumed
            with pytest.raises(llm.APIError, match="fixture terminal failure"):
                await response.finish()
        else:
            assert [delta async for delta in text] == ["\n"]
            [partial] = [item async for item in response.structured_stream()]
            _assert_item(partial)
            await response.finish()
            assert response.consumed
        assert len(requests) == 1
