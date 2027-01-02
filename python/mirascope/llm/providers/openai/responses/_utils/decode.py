"""OpenAI Responses response decoding."""

from typing import Any, Literal

from openai import AsyncStream, Stream
from openai.types import responses as openai_types
from openai.types.responses.response_stream_event import ResponseStreamEvent

from .....content import (
    AssistantContentPart,
    Text,
    TextChunk,
    TextEndChunk,
    TextStartChunk,
    Thought,
    ThoughtChunk,
    ThoughtEndChunk,
    ThoughtStartChunk,
    ToolCall,
    ToolCallChunk,
    ToolCallEndChunk,
    ToolCallStartChunk,
)
from .....exceptions import APIError
from .....messages import AssistantMessage
from .....responses import (
    AsyncChunkIterator,
    ChunkIterator,
    FinishReason,
    FinishReasonChunk,
    ProviderToolUsage,
    RawMessageChunk,
    RawStreamEventChunk,
    Usage,
    UsageDeltaChunk,
)
from ...model_id import OpenAIModelId, model_name

INCOMPLETE_DETAILS_TO_FINISH_REASON = {
    "max_output_tokens": FinishReason.MAX_TOKENS,
    "content_filter": FinishReason.REFUSAL,
}


def _extract_tool_usage(
    output: list[openai_types.ResponseOutputItem],
) -> list[ProviderToolUsage] | None:
    """Extract provider tool usage from OpenAI Responses output."""
    web_search_count = sum(1 for item in output if item.type == "web_search_call")

    if web_search_count == 0:
        return None

    return [ProviderToolUsage(name="web_search", call_count=web_search_count)]


def _cache_write_tokens(details: object | None) -> int:
    """Read `cache_write_tokens` from the usage details, 0 if the SDK doesn't report it."""
    value = getattr(details, "cache_write_tokens", None)
    return value if isinstance(value, int) else 0


def _decode_usage(
    usage: openai_types.ResponseUsage | None,
    output: list[openai_types.ResponseOutputItem] | None = None,
) -> Usage | None:
    """Convert OpenAI ResponseUsage to Mirascope Usage."""
    if usage is None:  # pragma: no cover
        return None

    return Usage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=(
            usage.input_tokens_details.cached_tokens
            if usage.input_tokens_details
            else None
        )
        or 0,
        cache_write_tokens=_cache_write_tokens(usage.input_tokens_details),
        reasoning_tokens=(
            usage.output_tokens_details.reasoning_tokens
            if usage.output_tokens_details
            else None
        )
        or 0,
        provider_tool_usage=_extract_tool_usage(output) if output else None,
        raw=usage,
    )


def _serialize_output_item(
    item: openai_types.ResponseOutputItem,
) -> dict[str, Any]:
    """Returns the item serialized as a dictionary."""
    return {key: value for key, value in item.model_dump().items() if value is not None}


def _failed_response_error(response: openai_types.Response) -> APIError:
    """Build the same provider error for failed calls and streams."""
    error = response.error
    code = error.code if error else "unknown_error"
    message = error.message if error else "no error message"
    return APIError(f"OpenAI response failed: {code}: {message}", provider="openai")


def decode_response(
    response: openai_types.Response,
    model_id: OpenAIModelId,
    provider_id: str,
    *,
    include_thoughts: bool,
) -> tuple[AssistantMessage, FinishReason | None, Usage | None]:
    """Convert OpenAI Responses Response to mirascope AssistantMessage and usage."""
    if response.status == "failed":
        raise _failed_response_error(response)

    parts: list[AssistantContentPart] = []
    finish_reason: FinishReason | None = None
    refused = False

    for output_item in response.output:
        if output_item.type == "message":
            for content in output_item.content:
                if content.type == "output_text":
                    parts.append(Text(text=content.text))
                elif content.type == "refusal":
                    parts.append(Text(text=content.refusal))
                    refused = True
        elif output_item.type == "function_call":
            args = (
                output_item.arguments
                if output_item.arguments and output_item.arguments.strip()
                else "{}"
            )
            parts.append(
                ToolCall(
                    id=output_item.call_id,
                    name=output_item.name,
                    args=args,
                )
            )
        elif output_item.type == "reasoning":
            for summary_part in output_item.summary:
                if summary_part.type == "summary_text":
                    parts.append(Thought(thought=summary_part.text))
            if output_item.content:  # pragma: no cover
                # TODO: Add test case covering this
                # (Likely their open-source models output reasoning_text rather than summaries)
                for reasoning_content in output_item.content:
                    if reasoning_content.type == "reasoning_text":
                        parts.append(Thought(thought=reasoning_content.text))
        elif output_item.type == "web_search_call":
            pass  # Skip, preserved in raw_message
        else:
            raise NotImplementedError(f"Unsupported output item: {output_item.type}")

    if not include_thoughts:
        parts = [part for part in parts if part.type != "thought"]

    if refused:
        finish_reason = FinishReason.REFUSAL
    elif details := response.incomplete_details:
        finish_reason = INCOMPLETE_DETAILS_TO_FINISH_REASON.get(details.reason or "")

    assistant_message = AssistantMessage(
        content=parts,
        provider_id=provider_id,
        model_id=model_id,
        provider_model_name=model_name(model_id, "responses"),
        raw_message=[
            _serialize_output_item(output_item) for output_item in response.output
        ],
    )

    usage = _decode_usage(response.usage, response.output)
    return assistant_message, finish_reason, usage


class _OpenAIResponsesChunkProcessor:
    """Processes OpenAI Responses streaming events and maintains state across chunks."""

    def __init__(self, *, include_thoughts: bool) -> None:
        self.current_content_type: Literal["text", "tool_call", "thought"] | None = None
        self.refusal_encountered = False
        self.include_thoughts = include_thoughts
        self.web_search_count = 0
        self.item_call_ids: dict[str, str] = {}
        self.unnamed_call_ids: dict[int, str] = {}

    def _call_id(self, item_id: str, output_index: int) -> str | None:
        call_id = self.item_call_ids.get(item_id)
        if call_id is None:
            # Only an add without an item ID can bind its output slot later.
            call_id = self.unnamed_call_ids.pop(output_index, None)
            if call_id is not None:
                self.item_call_ids[item_id] = call_id
        return call_id

    def _close_open_content(self) -> ChunkIterator:
        """Close any currently open text, thought, or tool call block."""
        if self.current_content_type == "text":
            yield TextEndChunk()
        elif self.current_content_type == "thought":
            if self.include_thoughts:
                yield ThoughtEndChunk()
        elif self.current_content_type == "tool_call":
            for call_id in (
                *self.item_call_ids.values(),
                *self.unnamed_call_ids.values(),
            ):
                yield ToolCallEndChunk(id=call_id)
            self.item_call_ids.clear()
            self.unnamed_call_ids.clear()
        self.current_content_type = None

    def process_chunk(self, event: ResponseStreamEvent) -> ChunkIterator:
        """Process a single OpenAI Responses stream event and yield the appropriate content chunks."""
        yield RawStreamEventChunk(raw_stream_event=event)

        if hasattr(event, "type"):
            if event.type == "response.output_text.delta":
                if self.current_content_type != "text":
                    yield from self._close_open_content()
                    yield TextStartChunk()
                    self.current_content_type = "text"
                yield TextChunk(delta=event.delta)
            elif event.type == "response.output_text.done":
                if self.current_content_type == "text":
                    yield TextEndChunk()
                    self.current_content_type = None
                elif event.text:
                    yield from self._close_open_content()
                    yield TextStartChunk()
                    yield TextChunk(delta=event.text)
                    yield TextEndChunk()
            elif event.type == "response.refusal.delta":
                if self.current_content_type != "text":
                    yield from self._close_open_content()
                    yield TextStartChunk()
                    self.current_content_type = "text"
                yield TextChunk(delta=event.delta)
            elif event.type == "response.refusal.done":
                self.refusal_encountered = True
                if self.current_content_type == "text":
                    yield TextEndChunk()
                    self.current_content_type = None
                elif event.refusal:
                    yield from self._close_open_content()
                    yield TextStartChunk()
                    yield TextChunk(delta=event.refusal)
                    yield TextEndChunk()
            elif event.type == "response.output_item.added":
                item = event.item
                if item.type == "function_call":
                    if self.current_content_type != "tool_call":
                        yield from self._close_open_content()
                    if item.id is not None:
                        self.item_call_ids[item.id] = item.call_id
                    else:
                        self.unnamed_call_ids[event.output_index] = item.call_id
                    yield ToolCallStartChunk(
                        id=item.call_id,
                        name=item.name,
                    )
                    self.current_content_type = "tool_call"
                elif item.type == "web_search_call":
                    self.web_search_count += 1
            elif event.type == "response.function_call_arguments.delta":
                call_id = self._call_id(event.item_id, event.output_index)
                if call_id is not None:
                    yield ToolCallChunk(id=call_id, delta=event.delta)
            elif event.type == "response.function_call_arguments.done":
                call_id = self._call_id(event.item_id, event.output_index)
                if call_id is not None:
                    del self.item_call_ids[event.item_id]
                    yield ToolCallEndChunk(id=call_id)
                    if not self.item_call_ids and not self.unnamed_call_ids:
                        self.current_content_type = None
            elif (
                event.type == "response.reasoning_text.delta"
                or event.type == "response.reasoning_summary_text.delta"
            ):
                if self.current_content_type != "thought":
                    yield from self._close_open_content()
                    if self.include_thoughts:
                        yield ThoughtStartChunk()
                    self.current_content_type = "thought"
                if self.include_thoughts:
                    yield ThoughtChunk(delta=event.delta)
            elif (
                event.type == "response.reasoning_summary_text.done"
                or event.type == "response.reasoning_text.done"
            ):
                if self.current_content_type == "thought":
                    if self.include_thoughts:
                        yield ThoughtEndChunk()
                    self.current_content_type = None
                elif event.text and self.include_thoughts:
                    yield from self._close_open_content()
                    yield ThoughtStartChunk()
                    yield ThoughtChunk(delta=event.text)
                    yield ThoughtEndChunk()
            elif event.type == "response.incomplete":
                yield from self._close_open_content()
                details = event.response.incomplete_details
                reason = (details and details.reason) or ""
                finish_reason = INCOMPLETE_DETAILS_TO_FINISH_REASON.get(reason)
                if finish_reason:
                    yield FinishReasonChunk(finish_reason=finish_reason)
                yield from self._finalize(event.response)
            elif event.type == "response.completed":
                yield from self._close_open_content()
                yield from self._finalize(event.response)
            elif event.type == "response.failed":
                raise _failed_response_error(event.response)

    def _finalize(self, response: openai_types.Response) -> ChunkIterator:
        """Emit the raw message, refusal finish reason and usage of a final response."""
        yield RawMessageChunk(
            raw_message=[_serialize_output_item(item) for item in response.output]
        )
        if self.refusal_encountered:
            yield FinishReasonChunk(finish_reason=FinishReason.REFUSAL)

        if response.usage:
            usage = response.usage
            provider_tool_usage = (
                [ProviderToolUsage(name="web_search", call_count=self.web_search_count)]
                if self.web_search_count > 0
                else None
            )
            yield UsageDeltaChunk(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=(
                    usage.input_tokens_details.cached_tokens
                    if usage.input_tokens_details
                    else None
                )
                or 0,
                cache_write_tokens=_cache_write_tokens(usage.input_tokens_details),
                reasoning_tokens=(
                    usage.output_tokens_details.reasoning_tokens
                    if usage.output_tokens_details
                    else None
                )
                or 0,
                provider_tool_usage=provider_tool_usage,
            )


def decode_stream(
    openai_stream: Stream[ResponseStreamEvent],
    *,
    include_thoughts: bool,
) -> ChunkIterator:
    """Returns a ChunkIterator converted from an OpenAI Stream[ResponseStreamEvent]"""
    processor = _OpenAIResponsesChunkProcessor(include_thoughts=include_thoughts)
    for event in openai_stream:
        yield from processor.process_chunk(event)


async def decode_async_stream(
    openai_stream: AsyncStream[ResponseStreamEvent],
    *,
    include_thoughts: bool,
) -> AsyncChunkIterator:
    """Returns an AsyncChunkIterator converted from an OpenAI AsyncStream[ResponseStreamEvent]"""
    processor = _OpenAIResponsesChunkProcessor(include_thoughts=include_thoughts)
    async for event in openai_stream:
        for item in processor.process_chunk(event):
            yield item
