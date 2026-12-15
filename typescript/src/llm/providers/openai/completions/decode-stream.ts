/**
 * OpenAI Completions stream decoding utilities.
 *
 * Converts OpenAI ChatCompletionChunk to Mirascope StreamResponseChunk.
 * The Chat Completions API does not support native reasoning/thinking.
 */

import type { ChatCompletionChunk } from "openai/resources/chat/completions";

import type { StreamResponseChunk } from "@/llm/responses/chunks";
import type { Jsonable } from "@/llm/types/jsonable";

import {
  textStart,
  textChunk,
  textEnd,
  toolCallStart,
  toolCallChunk,
  toolCallEnd,
} from "@/llm/content";
import { cacheWriteTokens } from "@/llm/providers/openai/_utils/cache-write";
import {
  finishReasonChunk,
  usageDeltaChunk,
  rawStreamEventChunk,
  rawMessageChunk,
} from "@/llm/responses/chunks";
import { FinishReason } from "@/llm/responses/finish-reason";

/**
 * State tracking for stream decoding.
 * Matches Python SDK's _OpenAIChunkProcessor state.
 */
interface DecodeState {
  /** Current content type being streamed */
  currentContentType: "text" | "tool_call" | null;
  /** Calls stay open until the stream moves to text or finishes. */
  currentTools: Set<string>;
  /** Most recent call at each provider index, which may be reused. */
  indexIds: Map<number, string>;
  lastId: string | undefined;
  /** Whether a refusal was encountered */
  refusalEncountered: boolean;
}

/**
 * Create a new decode state for a fresh stream.
 */
export function createDecodeState(): DecodeState {
  return {
    currentContentType: null,
    currentTools: new Set(),
    indexIds: new Map(),
    lastId: undefined,
    refusalEncountered: false,
  };
}

/**
 * Decode an OpenAI ChatCompletionChunk to Mirascope chunks.
 *
 * @param chunk - The OpenAI stream chunk
 * @param state - Mutable state tracking current block
 * @returns Array of Mirascope chunks (may be empty or multiple)
 */
export function decodeStreamEvent(
  chunk: ChatCompletionChunk,
  state: DecodeState,
): StreamResponseChunk[] {
  const chunks: StreamResponseChunk[] = [];

  // Always emit raw event chunk for debugging/passthrough
  chunks.push(rawStreamEventChunk(chunk));

  // Emit raw message chunk
  chunks.push(rawMessageChunk(chunk as unknown as Jsonable));

  // Handle usage (typically in the last chunk when stream_options.include_usage is true)
  if (chunk.usage) {
    chunks.push(
      usageDeltaChunk({
        inputTokens: chunk.usage.prompt_tokens,
        outputTokens: chunk.usage.completion_tokens,
        /* v8 ignore start - optional details may not be present */
        cacheReadTokens: chunk.usage.prompt_tokens_details?.cached_tokens ?? 0,
        cacheWriteTokens: cacheWriteTokens(chunk.usage.prompt_tokens_details),
        reasoningTokens:
          chunk.usage.completion_tokens_details?.reasoning_tokens ?? 0,
        /* v8 ignore stop */
      }),
    );
  }

  const choice = chunk.choices[0];
  if (!choice) {
    return chunks;
  }

  const delta = choice.delta;

  // Handle text content (including refusal as text). Some servers open the
  // stream with an empty content string, which must not start a text block.
  const content = delta?.content || delta?.refusal;
  /* v8 ignore start - refusal is a rare edge case */
  if (delta?.refusal) {
    state.refusalEncountered = true;
  }
  /* v8 ignore stop */
  if (content) {
    if (state.currentContentType === "tool_call") {
      for (const openId of state.currentTools.values()) {
        chunks.push(toolCallEnd(openId));
      }
      state.currentTools.clear();
      state.indexIds.clear();
      state.lastId = undefined;
      state.currentContentType = null;
    }
    if (state.currentContentType === null) {
      chunks.push(textStart());
      state.currentContentType = "text";
    }
    chunks.push(textChunk(content));
  }

  // Handle tool calls
  if (delta?.tool_calls) {
    /* v8 ignore start - rare to have text and tool calls in same chunk */
    if (state.currentContentType === "text") {
      chunks.push(textEnd());
    }
    /* v8 ignore stop */
    state.currentContentType = "tool_call";

    for (const toolCallDelta of delta.tool_calls) {
      // IDs disambiguate interleaved calls even when a provider reuses or
      // omits the index. An anonymous fragment continues the last active call.
      const { id, index } = toolCallDelta;
      const currentToolId =
        id || (index === undefined ? state.lastId : state.indexIds.get(index));
      if (!currentToolId) throw new Error("Missing id for streamed tool call");
      if (!state.currentTools.has(currentToolId)) {
        const name = toolCallDelta.function?.name;
        if (!name) throw new Error("Missing name for streamed tool call");
        state.currentTools.add(currentToolId);
        chunks.push(toolCallStart(currentToolId, name));
      }
      if (index !== undefined) state.indexIds.set(index, currentToolId);
      state.lastId = currentToolId;

      // Emit tool call argument chunk if present
      if (toolCallDelta.function?.arguments) {
        chunks.push(
          toolCallChunk(currentToolId, toolCallDelta.function.arguments),
        );
      }
    }
  }

  // Handle finish reason
  if (choice.finish_reason) {
    if (state.currentContentType === "text") {
      chunks.push(textEnd());
    } else if (state.currentContentType === "tool_call") {
      for (const openId of state.currentTools.values()) {
        chunks.push(toolCallEnd(openId));
      }
      state.currentTools.clear();
      state.indexIds.clear();
      state.lastId = undefined;
      /* v8 ignore start - defensive check for unknown content types */
    } else if (state.currentContentType !== null) {
      throw new Error("Unexpected content type");
    }
    /* v8 ignore stop */

    // Emit finish reason if applicable
    /* v8 ignore next 2 - refusal is a rare edge case */
    const finishReason = state.refusalEncountered
      ? FinishReason.REFUSAL
      : decodeFinishReason(choice.finish_reason);
    if (finishReason !== null) {
      chunks.push(finishReasonChunk(finishReason));
    }
  }

  return chunks;
}

/**
 * Convert OpenAI finish reason to Mirascope FinishReason.
 */
function decodeFinishReason(
  finishReason: ChatCompletionChunk.Choice["finish_reason"],
): FinishReason | null {
  switch (finishReason) {
    case "length":
      return FinishReason.MAX_TOKENS;
    case "content_filter":
      return FinishReason.REFUSAL;
    default:
      return null; // Normal completion
  }
}

/**
 * Create an async iterator that decodes OpenAI stream chunks to Mirascope chunks.
 *
 * @param stream - The OpenAI completion stream
 * @returns Async iterator of Mirascope chunks
 */
export async function* decodeStream(
  stream: AsyncIterable<ChatCompletionChunk>,
): AsyncGenerator<StreamResponseChunk> {
  const state = createDecodeState();

  for await (const chunk of stream) {
    const chunks = decodeStreamEvent(chunk, state);
    for (const c of chunks) {
      yield c;
    }
  }
}
