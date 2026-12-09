"""Exercise failure scope when distinct async consumers share one response."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from mirascope import llm


@pytest.mark.asyncio
async def test_overlapping_source_advance_does_not_poison_replay() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    pulls: list[str] = []

    async def source() -> AsyncIterator[llm.StreamResponseChunk]:
        pulls.append("start")
        yield llm.TextStartChunk()
        entered.set()
        await release.wait()
        pulls.append("A")
        yield llm.TextChunk(delta="A")
        pulls.append("B")
        yield llm.TextChunk(delta="B")
        yield llm.TextEndChunk()

    response = llm.AsyncStreamResponse(
        provider_id="openai",
        model_id="openai/gpt-5-mini",
        provider_model_name="gpt-5-mini",
        params={},
        input_messages=[llm.messages.user("offline fixture")],
        chunk_iterator=source(),
        format=None,
    )
    owner = response.chunk_stream()
    contender = response.chunk_stream()
    start = await anext(owner)
    pending = asyncio.ensure_future(anext(owner))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert await anext(contender) is start
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(anext(contender), timeout=2)
    finally:
        release.set()
        first = await asyncio.wait_for(pending, timeout=2)
    rest = [chunk async for chunk in owner]
    replay = [chunk async for chunk in response.chunk_stream()]
    assert replay == [start, first, *rest]
    assert [chunk.delta for chunk in replay if chunk.type == "text_chunk"] == ["A", "B"]
    assert pulls == ["start", "A", "B"]
    assert response.consumed


@pytest.mark.asyncio
async def test_real_source_runtime_error_with_collision_wording_still_replays() -> None:
    failure = RuntimeError("anext(): asynchronous generator is already running")

    async def source() -> AsyncIterator[llm.StreamResponseChunk]:
        yield llm.TextStartChunk()
        yield llm.TextChunk(delta="A")
        raise failure

    response = llm.AsyncStreamResponse(
        provider_id="openai",
        model_id="openai/gpt-5-mini",
        provider_model_name="gpt-5-mini",
        params={},
        input_messages=[llm.messages.user("offline fixture")],
        chunk_iterator=source(),
        format=None,
    )
    original = response.chunk_stream()
    first = [await anext(original), await anext(original)]
    with pytest.raises(RuntimeError) as original_error:
        await anext(original)
    replay = response.chunk_stream()
    assert [await anext(replay), await anext(replay)] == first
    with pytest.raises(RuntimeError) as replay_error:
        await anext(replay)
    assert original_error.value is replay_error.value is failure
    assert not response.consumed


@pytest.mark.asyncio
async def test_source_read_guard_releases_after_native_generator_cancellation() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def source() -> AsyncIterator[llm.StreamResponseChunk]:
        yield llm.TextStartChunk()
        entered.set()
        await release.wait()
        yield llm.TextChunk(delta="unreached")

    response = llm.AsyncStreamResponse(
        provider_id="openai",
        model_id="openai/gpt-5-mini",
        provider_model_name="gpt-5-mini",
        params={},
        input_messages=[llm.messages.user("offline fixture")],
        chunk_iterator=source(),
        format=None,
    )
    owner = response.chunk_stream()
    start = await anext(owner)
    task = asyncio.ensure_future(anext(owner))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert [chunk async for chunk in response.chunk_stream()] == [start]
    assert response.consumed
