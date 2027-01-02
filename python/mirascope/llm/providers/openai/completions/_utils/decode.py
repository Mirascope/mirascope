"""OpenAI completions response decoding."""

from typing import Literal

from openai import AsyncStream, Stream
from openai.types import chat as openai_types
from openai.types.completion_usage import CompletionUsage

from .....content import (
    AssistantContentPart,
    Text,
    TextChunk,
    TextEndChunk,
    TextStartChunk,
    ToolCall,
    ToolCallChunk,
    ToolCallEndChunk,
    ToolCallStartChunk,
)
from .....messages import AssistantMessage
from .....responses import (
    AsyncChunkIterator,
    ChunkIterator,
    FinishReason,
    FinishReasonChunk,
    RawMessageChunk,
    RawStreamEventChunk,
    Usage,
    UsageDeltaChunk,
)
from ...model_id import OpenAIModelId, model_name

OPENAI_FINISH_REASON_MAP = {
    "length": FinishReason.MAX_TOKENS,
    "content_filter": FinishReason.REFUSAL,
}


def _cache_write_tokens(details: object | None) -> int:
    """Read `cache_write_tokens` from the usage details, 0 if the SDK doesn't report it."""
    value = getattr(details, "cache_write_tokens", None)
    return value if isinstance(value, int) else 0


def _decode_usage(
    usage: CompletionUsage | None,
) -> Usage | None:
    """Convert OpenAI CompletionUsage to Mirascope Usage."""
    if usage is None:  # pragma: no cover
        return None

    return Usage(
        input_tokens=usage.prompt_tokens,
        output_tokens=usage.completion_tokens,
        cache_read_tokens=(
            usage.prompt_tokens_details.cached_tokens
            if usage.prompt_tokens_details
            else None
        )
        or 0,
        cache_write_tokens=_cache_write_tokens(usage.prompt_tokens_details),
        reasoning_tokens=(
            usage.completion_tokens_details.reasoning_tokens
            if usage.completion_tokens_details
            else None
        )
        or 0,
        raw=usage,
    )


def decode_response(
    response: openai_types.ChatCompletion,
    model_id: OpenAIModelId,
    provider_id: str,
    provider_model_name: str | None = None,
) -> tuple[AssistantMessage, FinishReason | None, Usage | None]:
    """Convert OpenAI ChatCompletion to mirascope AssistantMessage and usage."""
    choice = response.choices[0]
    message = choice.message
    refused = False

    parts: list[AssistantContentPart] = []
    if message.content:
        parts.append(Text(text=message.content))
    if message.refusal:
        parts.append(Text(text=message.refusal))
        refused = True
    if message.tool_calls:
        for tool_call in message.tool_calls:
            if tool_call.type == "custom":
                # This should never happen, because we never create "custom" tools
                # https://platform.openai.com/docs/guides/function-calling#custom-tools
                raise NotImplementedError("OpenAI custom tools are not supported.")
            args = (
                tool_call.function.arguments
                if tool_call.function.arguments and tool_call.function.arguments.strip()
                else "{}"
            )
            parts.append(
                ToolCall(
                    id=tool_call.id,
                    name=tool_call.function.name,
                    args=args,
                )
            )

    finish_reason = (
        FinishReason.REFUSAL
        if refused
        else OPENAI_FINISH_REASON_MAP.get(choice.finish_reason)
    )

    assistant_message = AssistantMessage(
        content=parts,
        provider_id=provider_id,
        model_id=model_id,
        provider_model_name=provider_model_name or model_name(model_id, "completions"),
        raw_message=message.model_dump(exclude_none=True),
    )

    usage = _decode_usage(response.usage)
    return assistant_message, finish_reason, usage


class _OpenAIChunkProcessor:
    """Processes OpenAI chat completion chunks and maintains state across chunks."""

    def __init__(self) -> None:
        self.current_content_type: Literal["text", "tool_call"] | None = None
        self.current_tools: dict[int, tuple[str, str]] = {}
        self.index_slots: dict[int, int] = {}
        self.last_tool_slot = 0
        self.refusal_encountered = False
        self.reasoning_parts: list[str] = []

    def raw_message_chunk(self) -> RawMessageChunk | None:
        """Build a RawMessageChunk for accumulated reasoning_content, if any."""
        if not self.reasoning_parts:
            return None
        return RawMessageChunk(
            raw_message={"reasoning_content": "".join(self.reasoning_parts)}
        )

    def _tool_call_index(
        self, tool_call_delta: openai_types.chat_completion_chunk.ChoiceDeltaToolCall
    ) -> int:
        """Returns the slot of a streamed tool call delta.

        A provider may reuse one index for several calls, so map its index to a
        separate slot when a new id arrives. Gemini's OpenAI-compatible endpoint
        also omits indexes; those fragments continue the latest call unless a new
        id starts another one.
        """
        index = getattr(tool_call_delta, "index", None)
        # Interleaved fragments can return to an earlier call even if the
        # provider omits or reuses indexes. Its explicit id is unambiguous.
        if tool_call_delta.id:
            for slot, (call_id, _) in self.current_tools.items():
                if call_id == tool_call_delta.id:
                    if index is not None:
                        self.index_slots[index] = slot
                    return slot

        latest = max(self.current_tools, default=-1)
        if index is not None:
            mapped = self.index_slots.get(index)
            if mapped is None:
                slot = latest + 1 if index in self.current_tools else index
            elif (
                tool_call_delta.id
                and mapped in self.current_tools
                and tool_call_delta.id != self.current_tools[mapped][0]
            ):
                slot = latest + 1
            else:
                slot = mapped
            self.index_slots[index] = slot
            return slot
        if latest < 0:
            return 0
        if tool_call_delta.id and tool_call_delta.id != self.current_tools[latest][0]:
            return latest + 1
        return self.last_tool_slot

    def process_chunk(self, chunk: openai_types.ChatCompletionChunk) -> ChunkIterator:
        """Process a single OpenAI chunk and yield the appropriate content chunks."""
        yield RawStreamEventChunk(raw_stream_event=chunk)

        if chunk.usage:
            usage = chunk.usage
            yield UsageDeltaChunk(
                input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens,
                cache_read_tokens=(
                    usage.prompt_tokens_details.cached_tokens
                    if usage.prompt_tokens_details
                    else None
                )
                or 0,
                cache_write_tokens=_cache_write_tokens(usage.prompt_tokens_details),
                reasoning_tokens=(
                    usage.completion_tokens_details.reasoning_tokens
                    if usage.completion_tokens_details
                    else None
                )
                or 0,
            )

        choice = chunk.choices[0] if chunk.choices else None
        if not choice:
            return  # pragma: no cover

        delta = choice.delta

        reasoning_content = getattr(delta, "reasoning_content", None)
        if isinstance(reasoning_content, str) and reasoning_content:
            self.reasoning_parts.append(reasoning_content)

        content = delta.content or delta.refusal
        if delta.refusal:
            self.refusal_encountered = True
        if content is not None:
            if self.current_content_type == "tool_call":
                # OpenAI-compatible servers (e.g. vLLM, SGLang) can stream text after
                # a tool call. Finish the open calls so the text starts its own part.
                for tool_id, _tool_name in self.current_tools.values():
                    yield ToolCallEndChunk(id=tool_id)
                self.current_tools.clear()
                self.index_slots.clear()
                self.last_tool_slot = 0
                self.current_content_type = None
            if self.current_content_type is None:
                yield TextStartChunk()
                self.current_content_type = "text"
            yield TextChunk(delta=content)

        if delta.tool_calls:
            if self.current_content_type == "text":
                # In testing, I can't get OpenAI to emit text and tool calls in the same chunk
                # But we handle this defensively.
                yield TextEndChunk()  # pragma: no cover
            self.current_content_type = "tool_call"

            for tool_call_delta in delta.tool_calls:
                index = self._tool_call_index(tool_call_delta)
                self.last_tool_slot = index

                if index not in self.current_tools:
                    if not tool_call_delta.function or not (
                        name := tool_call_delta.function.name
                    ):
                        raise RuntimeError(
                            f"Missing name for tool call at index {index}"
                        )  # pragma: no cover

                    if not (tool_id := tool_call_delta.id):
                        raise RuntimeError(
                            f"Missing id for tool call at index {index}"
                        )  # pragma: no cover

                    self.current_tools[index] = (tool_id, name)
                    yield ToolCallStartChunk(
                        id=tool_id,
                        name=name,
                    )
                if tool_call_delta.function and tool_call_delta.function.arguments:
                    yield ToolCallChunk(
                        id=self.current_tools[index][0],
                        delta=tool_call_delta.function.arguments,
                    )

        if choice.finish_reason:
            if self.current_content_type == "text":
                yield TextEndChunk()
            elif self.current_content_type == "tool_call":
                for tool_id, _tool_name in self.current_tools.values():
                    yield ToolCallEndChunk(id=tool_id)
                self.current_tools.clear()
                self.index_slots.clear()
                self.last_tool_slot = 0
            elif self.current_content_type is not None:  # pragma: no cover
                raise NotImplementedError()

            finish_reason = (
                FinishReason.REFUSAL
                if self.refusal_encountered
                else OPENAI_FINISH_REASON_MAP.get(choice.finish_reason)
            )
            if finish_reason is not None:
                yield FinishReasonChunk(finish_reason=finish_reason)


def decode_stream(
    openai_stream: Stream[openai_types.ChatCompletionChunk],
) -> ChunkIterator:
    """Returns a ChunkIterator converted from an OpenAI Stream[ChatCompletionChunk]"""
    processor = _OpenAIChunkProcessor()
    for chunk in openai_stream:
        yield from processor.process_chunk(chunk)
    if (raw_chunk := processor.raw_message_chunk()) is not None:
        yield raw_chunk


async def decode_async_stream(
    openai_stream: AsyncStream[openai_types.ChatCompletionChunk],
) -> AsyncChunkIterator:
    """Returns an AsyncChunkIterator converted from an OpenAI AsyncStream[ChatCompletionChunk]"""
    processor = _OpenAIChunkProcessor()
    async for chunk in openai_stream:
        for item in processor.process_chunk(chunk):
            yield item
    if (raw_chunk := processor.raw_message_chunk()) is not None:
        yield raw_chunk
