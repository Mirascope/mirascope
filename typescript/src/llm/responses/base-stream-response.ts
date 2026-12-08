/**
 * BaseStreamResponse class for handling streaming LLM responses.
 *
 * Extends RootResponse to provide the standard response interface while adding
 * streaming-specific methods:
 * - chunkStream(): Raw chunks as async iterator (with caching for replay)
 * - textStream(): Text deltas only
 * - thoughtStream(): Thought deltas only
 * - structuredStream(): Partial parsed objects for structured output streaming
 *
 * Accumulates content as chunks arrive, with final state accessible via
 * the standard RootResponse interface (text(), content, finishReason, usage, etc.).
 *
 * This base class contains all streaming logic but no resume methods.
 * StreamResponse and ContextStreamResponse extend this class and add their
 * own resume methods with appropriate signatures.
 */

import type {
  AssistantContentChunk,
  AssistantContentPart,
  Text,
  TextChunk,
  Thought,
  ThoughtChunk,
  ToolCall,
  ToolCallChunk,
} from "@/llm/content";
import type { DeepPartial, Format } from "@/llm/formatting";
import type { AssistantMessage, Message } from "@/llm/messages";
import type { Params } from "@/llm/models";
import type { ModelId, ProviderId } from "@/llm/providers";
import type { StreamResponseChunk } from "@/llm/responses/chunks";
import type { FinishReason } from "@/llm/responses/finish-reason";
import type { Usage } from "@/llm/responses/usage";
import type { BaseToolkit } from "@/llm/tools";
import type { Jsonable } from "@/llm/types/jsonable";

import { FORMAT_TOOL_NAME } from "@/llm/formatting";
import { RootResponse } from "@/llm/responses/root-response";
import {
  TextStream,
  ThoughtStream,
  ToolCallStream,
  type Stream,
} from "@/llm/responses/streams";
import { createUsage } from "@/llm/responses/usage";
import { parsePartial } from "@/llm/responses/utils";

/**
 * Arguments for constructing a BaseStreamResponse.
 */
export interface BaseStreamResponseInit {
  /** The provider ID (e.g., 'anthropic', 'openai') */
  providerId: ProviderId;

  /** The model ID (e.g., 'anthropic/claude-sonnet-4-20250514') */
  modelId: ModelId;

  /** The provider's model name from the response */
  providerModelName: string;

  /** Parameters used for the request */
  params: Params;

  /** The toolkit containing all tools available for this response */
  toolkit: BaseToolkit;

  /** The Format describing the structured response format, if any */
  format?: Format | null;

  /** Input messages sent in the request */
  inputMessages: readonly Message[];

  /** Async iterator of streaming chunks from the provider */
  chunkIterator: AsyncIterator<StreamResponseChunk>;
}

/**
 * Base streaming response that consumes chunks from an async iterator.
 *
 * Extends RootResponse to provide the standard response interface. Chunks are
 * processed lazily and cached for replay. Content is accumulated as chunks
 * arrive, with text/thought objects mutated in place for efficiency.
 *
 * This class contains all streaming logic but no resume methods. Subclasses
 * (StreamResponse, ContextStreamResponse) add their own resume methods.
 *
 * @template F - The type of the formatted output when using structured outputs.
 */
export class BaseStreamResponse<F = unknown> extends RootResponse<F> {
  // ===== RootResponse Implementation =====

  /** Raw stream events from provider */
  get raw(): readonly unknown[] {
    return this._rawStreamEvents;
  }

  readonly providerId: ProviderId;
  readonly modelId: ModelId;
  readonly providerModelName: string;
  readonly params: Params;
  readonly toolkit: BaseToolkit;
  readonly format: Format | null;

  /** Input messages sent in the request */
  readonly inputMessages: readonly Message[];

  get messages(): readonly Message[] {
    return [...this.inputMessages, this.assistantMessage];
  }

  get content(): readonly AssistantContentPart[] {
    return this._content;
  }

  get texts(): readonly Text[] {
    return this._texts;
  }

  get toolCalls(): readonly ToolCall[] {
    return this._toolCalls;
  }

  get thoughts(): readonly Thought[] {
    return this._thoughts;
  }

  get finishReason(): FinishReason | null {
    return this._finishReason;
  }

  get usage(): Usage | null {
    return this._usage;
  }

  // ===== Streaming-Specific Properties =====

  /** Cached chunks for replay */
  private readonly _chunks: AssistantContentChunk[] = [];
  /** Accumulated content parts */
  private readonly _content: AssistantContentPart[] = [];
  /** Accumulated text parts */
  private readonly _texts: Text[] = [];
  /** Accumulated thought parts */
  private readonly _thoughts: Thought[] = [];
  /** Accumulated tool calls */
  private readonly _toolCalls: ToolCall[] = [];
  /** Raw stream events from provider */
  private readonly _rawStreamEvents: unknown[] = [];

  /** The chunk iterator from the provider */
  private _chunkIterator: AsyncIterator<StreamResponseChunk>;
  /** Current content block being built (Text or Thought) */
  private _currentContent:
    | (Text & { text: string })
    | (Thought & { thought: string })
    | null = null;
  /** In-progress tool calls tracked by ID (for interleaved streaming) */
  private readonly _currentToolCalls = new Map<
    string,
    ToolCall & { args: string }
  >();
  /** Whether the iterator has been fully consumed */
  private _consumed = false;
  /** Whether we're currently processing a FORMAT_TOOL call (transforming to text) */
  private _formatToolId: string | null = null;

  /** Finish reason once stream is complete */
  private _finishReason: FinishReason | null = null;
  /** Accumulated usage statistics */
  private _usage: Usage | null = null;
  /** Raw message from provider */
  private _rawMessage: Jsonable = null;

  constructor(args: BaseStreamResponseInit) {
    super();
    this.providerId = args.providerId;
    this.modelId = args.modelId;
    this.providerModelName = args.providerModelName;
    this.params = args.params;
    this.toolkit = args.toolkit;
    this.format = args.format ?? null;
    this.inputMessages = args.inputMessages;
    this._chunkIterator = args.chunkIterator;
  }

  // ===== Streaming-Specific Methods =====

  /**
   * Get the cached chunks.
   */
  get chunks(): readonly AssistantContentChunk[] {
    return this._chunks;
  }

  /**
   * Whether the stream has been fully consumed.
   */
  get consumed(): boolean {
    return this._consumed;
  }

  /**
   * Get the accumulated thought content.
   * Joins all thought parts with the specified separator.
   */
  thought(separator = "\n"): string {
    return this._thoughts.map((t) => t.thought).join(separator);
  }

  /**
   * Build the assistant message from accumulated content.
   */
  get assistantMessage(): AssistantMessage {
    return {
      role: "assistant",
      content: [...this._content],
      name: null,
      providerId: this.providerId,
      modelId: this.modelId,
      providerModelName: this.providerModelName,
      rawMessage: this._rawMessage,
    };
  }

  /**
   * Stream content chunks with caching for replay.
   *
   * First yields any cached chunks, then continues consuming from the iterator.
   * All chunks are cached so subsequent calls can replay from the beginning.
   */
  async *chunkStream(): AsyncGenerator<AssistantContentChunk> {
    let cursor = 0;
    while (true) {
      // Another iterator may have advanced the underlying stream while this
      // one was suspended at a yield. Replay those chunks before reading more.
      if (cursor < this._chunks.length) {
        yield this._chunks[cursor++]!;
        continue;
      }
      if (this._consumed) return;

      const result = await this._chunkIterator.next();
      if (result.done) {
        this._consumed = true;
        return;
      }
      this._processChunk(result.value);
    }
  }

  /**
   * Stream only text deltas.
   *
   * Yields the text string from each TextChunk, filtering out other chunk types.
   */
  async *textStream(): AsyncGenerator<string> {
    for await (const chunk of this.chunkStream()) {
      if (chunk.type === "text_chunk") {
        yield chunk.delta;
      }
    }
  }

  /**
   * Stream only thought deltas.
   *
   * Yields the thought string from each ThoughtChunk, filtering out other chunk types.
   */
  async *thoughtStream(): AsyncGenerator<string> {
    for await (const chunk of this.chunkStream()) {
      if (chunk.type === "thought_chunk") {
        yield chunk.delta;
      }
    }
  }

  /**
   * Stream partial parsed objects as they arrive during structured output streaming.
   *
   * This method drives the stream forward, parsing the accumulated text content
   * as partial JSON after each text chunk arrives. The yielded objects may have
   * missing or incomplete fields early in the stream, gradually becoming complete.
   *
   * @yields DeepPartial<F> - Partial objects with fields populated as they arrive.
   * @throws Error if format was not specified or uses OutputParser.
   *
   * @example
   * ```typescript
   * interface Book { title: string; author: string; }
   *
   * const stream = await model.stream<Book>('Recommend a book', {
   *   format: BookSchema
   * });
   *
   * for await (const partial of stream.structuredStream()) {
   *   console.log(partial.title); // May be undefined initially
   *   console.log(partial.author); // Populated as it arrives
   * }
   *
   * // After stream completes, get the final validated result
   * const book = stream.parse();
   * ```
   */
  async *structuredStream(): AsyncGenerator<DeepPartial<F>> {
    if (!this.format) {
      throw new Error("structuredStream() requires format parameter");
    }
    if (this.format.outputParser) {
      throw new Error("structuredStream() is not supported for OutputParser");
    }

    // The underlying response aggregates text for all readers. Rebuild the
    // prefix from this iterator's own chunks so cached chunks don't see text
    // that a different reader has already consumed.
    let text = "";
    let inText = false;
    for await (const chunk of this.chunkStream()) {
      if (chunk.type === "text_start_chunk") {
        inText = true;
      } else if (
        chunk.type === "text_end_chunk" ||
        chunk.type === "thought_start_chunk" ||
        chunk.type === "thought_end_chunk"
      ) {
        inText = false;
      } else if (chunk.type === "text_chunk") {
        if (inText) text += chunk.delta;
        const partial = parsePartial<DeepPartial<F>>(
          text,
          this.format.validator ?? undefined,
          this.format.toolSchemaUnwrapKey ?? undefined,
        );
        if (partial !== null) yield partial;
      }
    }
  }

  /**
   * Consume the entire stream without processing chunks.
   * Useful when you just want the final accumulated state.
   */
  async consume(): Promise<void> {
    for await (const _ of this.chunkStream()) {
      // Just consume
    }
  }

  /**
   * Returns an async iterator that yields streams for each content part in the response.
   *
   * Each content part in the response will correspond to one stream, which will yield
   * chunks of content as they come in from the underlying LLM.
   *
   * Fully iterating through this iterator will fully consume the underlying stream,
   * updating the Response with all collected content.
   *
   * As content is consumed, it is cached on the StreamResponse. If a new iterator
   * is constructed via calling `streams()`, it will start by replaying the cached
   * content from the response, and (if there is still more content to consume from
   * the LLM), it will proceed to consume it once it has iterated through all the
   * cached chunks.
   */
  async *streams(): AsyncGenerator<Stream> {
    const chunkIter = this.chunkStream();
    let pendingChunks: AssistantContentChunk[] = [];

    const nextChunk = async (): Promise<
      IteratorResult<AssistantContentChunk>
    > => {
      const pending = pendingChunks.shift();
      return pending === undefined
        ? chunkIter.next()
        : { done: false, value: pending };
    };

    // Use manual iteration to avoid closing the iterator on early return.
    // Using for-await-of would call iter.return() when the inner generator
    // returns, which would close chunkIter and prevent _consumed from being set.
    let result = await nextChunk();
    while (!result.done) {
      const startChunk = result.value;

      // At the start of this loop, we always expect to find a start chunk. Then,
      // before proceeding, we will collect from the stream we create (in case the
      // user did not exhaust it), which ensures we will be expecting a start chunk
      // again on the next iteration
      let stream: Stream;

      switch (startChunk.type) {
        case "text_start_chunk": {
          const textStreamIterator =
            async function* (): AsyncGenerator<TextChunk> {
              // Use manual iteration to avoid closing the outer iterator
              let innerResult = await nextChunk();
              while (!innerResult.done) {
                const chunk = innerResult.value;
                if (chunk.type === "text_chunk") {
                  yield chunk;
                  innerResult = await nextChunk();
                } else {
                  return; // Stream finished
                }
              }
            };
          stream = new TextStream(textStreamIterator());
          yield stream;
          break;
        }

        case "thought_start_chunk": {
          const thoughtStreamIterator =
            async function* (): AsyncGenerator<ThoughtChunk> {
              // Use manual iteration to avoid closing the outer iterator
              let innerResult = await nextChunk();
              while (!innerResult.done) {
                const chunk = innerResult.value;
                if (chunk.type === "thought_chunk") {
                  yield chunk;
                  innerResult = await nextChunk();
                } else {
                  return; // Stream finished
                }
              }
            };
          stream = new ThoughtStream(thoughtStreamIterator());
          yield stream;
          break;
        }

        case "tool_call_start_chunk": {
          const toolId = startChunk.id;
          const toolName = startChunk.name;

          const toolCallStreamIterator =
            async function* (): AsyncGenerator<ToolCallChunk> {
              const deferred: AssistantContentChunk[] = [];
              try {
                // Keep other tools' chunks until this tool's end marker arrives.
                let innerResult = await nextChunk();
                while (!innerResult.done) {
                  const chunk = innerResult.value;
                  if (chunk.type === "tool_call_chunk" && chunk.id === toolId) {
                    yield chunk;
                  } else if (
                    chunk.type === "tool_call_end_chunk" &&
                    chunk.id === toolId
                  ) {
                    return;
                  } else {
                    deferred.push(chunk);
                  }
                  innerResult = await nextChunk();
                }
              } finally {
                pendingChunks = deferred.concat(pendingChunks);
              }
            };
          stream = new ToolCallStream(
            toolId,
            toolName,
            toolCallStreamIterator(),
          );
          yield stream;
          break;
        }

        default:
          throw new Error(`Expected start chunk, got: ${startChunk.type}`);
      }

      // Before continuing to the next stream, make sure the last stream is consumed
      // (If the user did not do so when we yielded it)
      await stream.collect();

      result = await nextChunk();
    }
  }

  /**
   * Replace the chunk iterator with a wrapped version.
   * Used internally by providers to wrap errors during iteration.
   * @internal
   */
  wrapChunkIterator(
    wrapper: (
      iterator: AsyncIterator<StreamResponseChunk>,
    ) => AsyncIterator<StreamResponseChunk>,
  ): void {
    this._chunkIterator = wrapper(this._chunkIterator);
  }

  // ===== Private Helpers =====

  /**
   * Transform FORMAT_TOOL chunks to text chunks.
   *
   * When the format uses tool mode, the LLM generates tool calls to the
   * FORMAT_TOOL. These chunks are transformed to text chunks so that the
   * structured output appears as text content for parse() to consume.
   *
   * @param chunk - The original chunk from the provider.
   * @returns The transformed chunk (tool_call → text) or the original chunk.
   */
  private _transformFormatToolChunk(
    chunk: StreamResponseChunk,
  ): StreamResponseChunk {
    // Handle tool_call_start_chunk: Transform FORMAT_TOOL start to text_start
    if (
      chunk.type === "tool_call_start_chunk" &&
      chunk.name.startsWith(FORMAT_TOOL_NAME)
    ) {
      this._formatToolId = chunk.id;
      return { type: "text_start_chunk", contentType: "text" };
    }

    // Handle tool_call_chunk: Transform FORMAT_TOOL chunk to text_chunk
    if (
      this._formatToolId !== null &&
      chunk.type === "tool_call_chunk" &&
      chunk.id === this._formatToolId
    ) {
      return { type: "text_chunk", contentType: "text", delta: chunk.delta };
    }

    // Handle tool_call_end_chunk: Transform FORMAT_TOOL end to text_end
    if (
      this._formatToolId !== null &&
      chunk.type === "tool_call_end_chunk" &&
      chunk.id === this._formatToolId
    ) {
      this._formatToolId = null;
      return { type: "text_end_chunk", contentType: "text" };
    }

    return chunk;
  }

  /**
   * Process a single chunk, handling metadata and content accumulation.
   * Returns the content chunk if it should be yielded, null otherwise.
   */
  private _processChunk(
    chunk: StreamResponseChunk,
  ): AssistantContentChunk | null {
    // Transform FORMAT_TOOL chunks to text chunks
    const transformedChunk = this._transformFormatToolChunk(chunk);

    switch (transformedChunk.type) {
      // Metadata chunks - handle internally, don't yield
      case "raw_stream_event_chunk":
        this._rawStreamEvents.push(transformedChunk.rawStreamEvent);
        return null;

      case "raw_message_chunk":
        this._rawMessage = transformedChunk.rawMessage;
        return null;

      case "finish_reason_chunk":
        this._finishReason = transformedChunk.finishReason;
        return null;

      case "usage_delta_chunk":
        this._accumulateUsage(transformedChunk);
        return null;

      case "text_start_chunk":
      case "text_chunk":
      case "text_end_chunk":
        return this._handleTextChunk(transformedChunk);

      case "thought_start_chunk":
      case "thought_chunk":
      case "thought_end_chunk":
        return this._handleThoughtChunk(transformedChunk);

      case "tool_call_start_chunk":
      case "tool_call_chunk":
      case "tool_call_end_chunk":
        return this._handleToolCallChunk(transformedChunk);
    }
  }

  /**
   * Handle text chunks, accumulating content.
   */
  private _handleTextChunk(
    chunk:
      | { type: "text_start_chunk"; contentType: "text" }
      | { type: "text_chunk"; contentType: "text"; delta: string }
      | { type: "text_end_chunk"; contentType: "text" },
  ): AssistantContentChunk {
    if (chunk.type === "text_start_chunk") {
      // Create new Text object and add to content immediately
      const text: Text & { text: string } = { type: "text", text: "" };
      this._currentContent = text;
      this._content.push(text);
      this._texts.push(text);
    } else if (chunk.type === "text_chunk") {
      // Mutate the existing Text object in place
      if (this._currentContent && "text" in this._currentContent) {
        this._currentContent.text += chunk.delta;
      }
    } else if (chunk.type === "text_end_chunk") {
      // Mark text as complete
      this._currentContent = null;
    }

    // Cache and return the chunk
    this._chunks.push(chunk);
    return chunk;
  }

  /**
   * Handle thought chunks, accumulating content.
   */
  private _handleThoughtChunk(
    chunk:
      | { type: "thought_start_chunk"; contentType: "thought" }
      | { type: "thought_chunk"; contentType: "thought"; delta: string }
      | { type: "thought_end_chunk"; contentType: "thought" },
  ): AssistantContentChunk {
    if (chunk.type === "thought_start_chunk") {
      // Create new Thought object and add to content immediately
      const thought: Thought & { thought: string } = {
        type: "thought",
        thought: "",
      };
      this._currentContent = thought;
      this._content.push(thought);
      this._thoughts.push(thought);
    } else if (chunk.type === "thought_chunk") {
      // Mutate the existing Thought object in place
      if (this._currentContent && "thought" in this._currentContent) {
        this._currentContent.thought += chunk.delta;
      }
    } else if (chunk.type === "thought_end_chunk") {
      // Mark thought as complete
      this._currentContent = null;
    }

    // Cache and return the chunk
    this._chunks.push(chunk);
    return chunk;
  }

  /**
   * Handle tool call chunks, accumulating content.
   *
   * Unlike text/thought which are added immediately to content,
   * tool calls are only added once the end chunk is received.
   * Multiple tool calls can be in progress simultaneously (interleaved).
   */
  private _handleToolCallChunk(
    chunk:
      | {
          type: "tool_call_start_chunk";
          contentType: "tool_call";
          id: string;
          name: string;
        }
      | {
          type: "tool_call_chunk";
          contentType: "tool_call";
          id: string;
          delta: string;
        }
      | { type: "tool_call_end_chunk"; contentType: "tool_call"; id: string },
  ): AssistantContentChunk {
    if (chunk.type === "tool_call_start_chunk") {
      // Create new ToolCall and track by ID
      if (this._currentToolCalls.has(chunk.id)) {
        throw new Error(
          `Received tool_call_start_chunk with duplicate id: ${chunk.id}`,
        );
      }
      const toolCall: ToolCall & { args: string } = {
        type: "tool_call",
        id: chunk.id,
        name: chunk.name,
        args: "",
      };
      this._currentToolCalls.set(chunk.id, toolCall);
    } else if (chunk.type === "tool_call_chunk") {
      // Append delta to existing tool call's args
      const toolCall = this._currentToolCalls.get(chunk.id);
      if (!toolCall) {
        throw new Error(
          `Received tool_call_chunk for unknown tool call ID: ${chunk.id}`,
        );
      }
      toolCall.args += chunk.delta;
    } else if (chunk.type === "tool_call_end_chunk") {
      // Finalize tool call and add to content
      const toolCall = this._currentToolCalls.get(chunk.id);
      if (!toolCall) {
        throw new Error(
          `Received tool_call_end_chunk for unknown tool call ID: ${chunk.id}`,
        );
      }
      // Default empty args to empty object (matches Python behavior)
      if (!toolCall.args) {
        toolCall.args = "{}";
      }
      this._content.push(toolCall);
      this._toolCalls.push(toolCall);
      this._currentToolCalls.delete(chunk.id);
    }

    // Cache and return the chunk
    this._chunks.push(chunk);
    return chunk;
  }

  /**
   * Accumulate usage statistics from a usage delta chunk.
   */
  private _accumulateUsage(chunk: {
    type: "usage_delta_chunk";
    inputTokens: number;
    outputTokens: number;
    cacheReadTokens: number;
    cacheWriteTokens: number;
    reasoningTokens: number;
  }): void {
    if (this._usage === null) {
      this._usage = createUsage({
        inputTokens: 0,
        outputTokens: 0,
        cacheReadTokens: 0,
        cacheWriteTokens: 0,
        reasoningTokens: 0,
        raw: null,
      });
    }

    // Accumulate token counts
    // Note: Usage is frozen by createUsage, so we need to create a new one
    this._usage = createUsage({
      inputTokens: this._usage.inputTokens + chunk.inputTokens,
      outputTokens: this._usage.outputTokens + chunk.outputTokens,
      cacheReadTokens: this._usage.cacheReadTokens + chunk.cacheReadTokens,
      cacheWriteTokens: this._usage.cacheWriteTokens + chunk.cacheWriteTokens,
      reasoningTokens: this._usage.reasoningTokens + chunk.reasoningTokens,
      raw: this._usage.raw,
    });
  }
}
