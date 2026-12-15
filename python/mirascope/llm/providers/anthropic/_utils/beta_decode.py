"""Beta Anthropic response decoding."""

import json
from typing import Any, TypeAlias, cast

from anthropic.lib.streaming._beta_messages import (
    BetaAsyncMessageStreamManager,
    BetaMessageStreamManager,
)
from anthropic.types.beta import (
    BetaContentBlock,
    BetaRawMessageStreamEvent,
    BetaRedactedThinkingBlockParam,
    BetaServerToolUseBlockParam,
    BetaTextBlockParam,
    BetaTextCitationParam,
    BetaThinkingBlockParam,
    BetaToolUseBlockParam,
    BetaWebSearchToolResultBlockParam,
)
from anthropic.types.beta.parsed_beta_message import ParsedBetaMessage

from ....content import (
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
from ....messages import AssistantMessage
from ....responses import (
    AsyncChunkIterator,
    ChunkIterator,
    FinishReason,
    FinishReasonChunk,
    RawMessageChunk,
    RawStreamEventChunk,
    Usage,
    UsageDeltaChunk,
)
from ..model_id import model_name
from .decode import decode_usage, extract_tool_usage

BETA_FINISH_REASON_MAP = {
    "max_tokens": FinishReason.MAX_TOKENS,
    "refusal": FinishReason.REFUSAL,
    "model_context_window_exceeded": FinishReason.CONTEXT_LENGTH_EXCEEDED,
}


def _decode_beta_assistant_content(
    content: BetaContentBlock,
) -> AssistantContentPart | None:
    """Convert Beta content block to mirascope AssistantContentPart."""
    if content.type == "text":
        return Text(text=content.text)
    elif content.type == "tool_use":
        return ToolCall(
            id=content.id,
            name=content.name,
            args=json.dumps(content.input),
        )
    elif content.type == "thinking":
        return Thought(thought=content.thinking)
    elif content.type in ("server_tool_use", "web_search_tool_result"):
        return None  # Skip server-side tool content, preserved in raw_message
    elif content.type == "redacted_thinking":
        return None  # No readable text, preserved in raw_message
    else:
        raise NotImplementedError(
            f"Support for beta content type `{content.type}` is not yet implemented."
        )


def beta_decode_response(
    response: ParsedBetaMessage[Any],
    model_id: str,
    *,
    include_thoughts: bool,
) -> tuple[AssistantMessage, FinishReason | None, Usage]:
    """Convert Beta message to mirascope AssistantMessage and usage."""
    content = [
        part
        for part in (
            _decode_beta_assistant_content(block) for block in response.content
        )
        if part is not None
    ]
    if not include_thoughts:
        content = [part for part in content if part.type != "thought"]
    assistant_message = AssistantMessage(
        content=content,
        provider_id="anthropic",
        model_id=model_id,
        provider_model_name=model_name(model_id),
        raw_message={
            "role": response.role,
            "content": [
                part.model_dump(exclude_none=True) for part in response.content
            ],
        },
    )
    finish_reason = (
        BETA_FINISH_REASON_MAP.get(response.stop_reason)
        if response.stop_reason
        else None
    )
    usage = decode_usage(response.usage)
    return assistant_message, finish_reason, usage


BetaContentBlockParam: TypeAlias = (
    BetaTextBlockParam
    | BetaThinkingBlockParam
    | BetaToolUseBlockParam
    | BetaRedactedThinkingBlockParam
    | BetaServerToolUseBlockParam
    | BetaWebSearchToolResultBlockParam
)


class _BetaChunkProcessor:
    """Processes Beta stream events and maintains state across events."""

    def __init__(self, *, include_thoughts: bool) -> None:
        self.current_block_param: BetaContentBlockParam | None = None
        self.accumulated_tool_json: str = ""
        self.accumulated_blocks: list[BetaContentBlockParam] = []
        self.include_thoughts = include_thoughts
        self.previous_usage = (0, 0, 0, 0)

    def process_event(self, event: BetaRawMessageStreamEvent) -> ChunkIterator:
        """Process a single Beta event and yield the appropriate content chunks."""
        yield RawStreamEventChunk(raw_stream_event=event)

        if event.type == "message_start":
            usage = event.message.usage
            current = (
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_read_input_tokens or 0,
                usage.cache_creation_input_tokens or 0,
            )
            self.previous_usage = current
            yield UsageDeltaChunk(
                input_tokens=current[0] + current[2] + current[3],
                output_tokens=current[1],
                cache_read_tokens=current[2],
                cache_write_tokens=current[3],
            )

        elif event.type == "content_block_start":
            content_block = event.content_block

            if content_block.type == "text":
                self.current_block_param = {
                    "type": "text",
                    "text": content_block.text,
                }
                yield TextStartChunk()
            elif content_block.type == "tool_use":
                self.current_block_param = {
                    "type": "tool_use",
                    "id": content_block.id,
                    "name": content_block.name,
                    "input": {},
                }
                self.accumulated_tool_json = ""
                yield ToolCallStartChunk(
                    id=content_block.id,
                    name=content_block.name,
                )
            elif content_block.type == "thinking":
                self.current_block_param = {
                    "type": "thinking",
                    "thinking": "",
                    "signature": "",
                }
                if self.include_thoughts:
                    yield ThoughtStartChunk()
            elif content_block.type == "redacted_thinking":
                self.current_block_param = {
                    "type": "redacted_thinking",
                    "data": content_block.data,
                }
            elif content_block.type == "server_tool_use":
                # Not surfaced as content, but kept in raw_message (as in
                # beta_decode_response) so the next turn still sees the search.
                self.current_block_param = cast(
                    BetaServerToolUseBlockParam,
                    {**content_block.model_dump(exclude_none=True), "input": {}},
                )
                self.accumulated_tool_json = ""
            elif content_block.type == "web_search_tool_result":
                self.current_block_param = cast(
                    BetaWebSearchToolResultBlockParam,
                    content_block.model_dump(exclude_none=True),
                )
            else:
                raise NotImplementedError(
                    f"Support for beta content block type `{content_block.type}` "
                    "is not yet implemented."
                )

        elif event.type == "content_block_delta":
            if self.current_block_param is None:  # pragma: no cover
                return  # Every delta follows its block's content_block_start

            delta = event.delta
            if delta.type == "text_delta":
                if self.current_block_param["type"] != "text":  # pragma: no cover
                    raise RuntimeError(
                        f"Received text_delta for {self.current_block_param['type']} block"
                    )
                self.current_block_param["text"] += delta.text
                yield TextChunk(delta=delta.text)
            elif delta.type == "input_json_delta":
                block = self.current_block_param
                if block["type"] == "server_tool_use":
                    self.accumulated_tool_json += delta.partial_json
                    return
                if block["type"] != "tool_use":  # pragma: no cover
                    raise RuntimeError(
                        f"Received input_json_delta for {block['type']} block"
                    )
                self.accumulated_tool_json += delta.partial_json
                yield ToolCallChunk(id=block["id"], delta=delta.partial_json)
            elif delta.type == "thinking_delta":
                if self.current_block_param["type"] != "thinking":  # pragma: no cover
                    raise RuntimeError(
                        f"Received thinking_delta for {self.current_block_param['type']} block"
                    )
                self.current_block_param["thinking"] += delta.thinking
                if self.include_thoughts:
                    yield ThoughtChunk(delta=delta.thinking)
            elif delta.type == "signature_delta":
                if self.current_block_param["type"] != "thinking":  # pragma: no cover
                    raise RuntimeError(
                        f"Received signature_delta for {self.current_block_param['type']} block"
                    )
                self.current_block_param["signature"] += delta.signature
            elif delta.type == "citations_delta":
                block = self.current_block_param
                if block["type"] != "text":  # pragma: no cover
                    raise RuntimeError(
                        f"Received citations_delta for {block['type']} block"
                    )
                citation = cast(
                    BetaTextCitationParam,
                    delta.citation.model_dump(exclude_none=True),
                )
                block["citations"] = [*(block.get("citations") or []), citation]
            else:
                raise RuntimeError(
                    f"Received unsupported delta type: {delta.type}"
                )  # pragma: no cover

        elif event.type == "content_block_stop":
            if self.current_block_param is None:  # pragma: no cover
                return  # Every stop follows its block's content_block_start

            block_type = self.current_block_param["type"]

            if block_type == "text":
                yield TextEndChunk()
            elif block_type == "tool_use":
                if self.current_block_param["type"] != "tool_use":  # pragma: no cover
                    raise RuntimeError(
                        f"Block type mismatch: stored {self.current_block_param['type']}, expected tool_use"
                    )
                self.current_block_param["input"] = (
                    json.loads(self.accumulated_tool_json)
                    if self.accumulated_tool_json
                    else {}
                )
                yield ToolCallEndChunk(id=self.current_block_param["id"])
            elif block_type == "thinking":
                if self.include_thoughts:
                    yield ThoughtEndChunk()
            elif block_type == "redacted_thinking":
                pass  # No readable text, preserved in raw_message
            elif block_type == "server_tool_use":
                block = self.current_block_param
                if block["type"] != "server_tool_use":  # pragma: no cover
                    raise RuntimeError(
                        f"Block type mismatch: stored {block['type']}, expected server_tool_use"
                    )
                block["input"] = (
                    json.loads(self.accumulated_tool_json)
                    if self.accumulated_tool_json
                    else {}
                )
            elif block_type == "web_search_tool_result":
                pass  # Results arrive whole in content_block_start
            else:
                raise NotImplementedError

            self.accumulated_blocks.append(self.current_block_param)
            self.current_block_param = None

        elif event.type == "message_delta":
            if event.delta.stop_reason:
                finish_reason = BETA_FINISH_REASON_MAP.get(event.delta.stop_reason)
                if finish_reason is not None:
                    yield FinishReasonChunk(finish_reason=finish_reason)

            # Anthropic reports cumulative usage. Fields omitted from the final
            # event retain their value from the preceding usage event.
            usage = event.usage
            previous = self.previous_usage
            current = (
                usage.input_tokens if usage.input_tokens is not None else previous[0],
                usage.output_tokens,
                (
                    usage.cache_read_input_tokens
                    if usage.cache_read_input_tokens is not None
                    else previous[2]
                ),
                (
                    usage.cache_creation_input_tokens
                    if usage.cache_creation_input_tokens is not None
                    else previous[3]
                ),
            )
            self.previous_usage = current
            cache_read_tokens = current[2] - previous[2]
            cache_write_tokens = current[3] - previous[3]
            yield UsageDeltaChunk(
                input_tokens=current[0]
                - previous[0]
                + cache_read_tokens
                + cache_write_tokens,
                output_tokens=current[1] - previous[1],
                cache_read_tokens=cache_read_tokens,
                cache_write_tokens=cache_write_tokens,
                reasoning_tokens=0,
                provider_tool_usage=extract_tool_usage(usage),
            )

    def raw_message_chunk(self) -> RawMessageChunk:
        return RawMessageChunk(
            raw_message=cast(
                dict[str, Any],
                {
                    "role": "assistant",
                    "content": self.accumulated_blocks,
                },
            )
        )


def beta_decode_stream(
    beta_stream_manager: BetaMessageStreamManager[Any], *, include_thoughts: bool
) -> ChunkIterator:
    """Returns a ChunkIterator converted from a Beta MessageStreamManager."""
    processor = _BetaChunkProcessor(include_thoughts=include_thoughts)
    with beta_stream_manager as stream:
        for event in stream._raw_stream:  # pyright: ignore[reportPrivateUsage]
            yield from processor.process_event(event)
    yield processor.raw_message_chunk()


async def beta_decode_async_stream(
    beta_stream_manager: BetaAsyncMessageStreamManager[Any], *, include_thoughts: bool
) -> AsyncChunkIterator:
    """Returns an AsyncChunkIterator converted from a Beta MessageStreamManager."""
    processor = _BetaChunkProcessor(include_thoughts=include_thoughts)
    async with beta_stream_manager as stream:
        async for event in stream._raw_stream:  # pyright: ignore[reportPrivateUsage]
            for item in processor.process_event(event):
                yield item
    yield processor.raw_message_chunk()
