import type { ResponseStreamEvent } from "openai/resources/responses/responses";

import { describe, expect, it } from "vitest";

import { APIError } from "@/llm/exceptions";
import { StreamResponse } from "@/llm/responses/stream-response";

import { decodeStream } from "./decode-stream";

async function* events(list: unknown[]): AsyncGenerator<ResponseStreamEvent> {
  for (const event of list) {
    yield event as ResponseStreamEvent;
  }
}

async function collect(list: unknown[]) {
  const chunks = [];
  for await (const chunk of decodeStream(events(list), false)) {
    chunks.push(chunk);
  }
  return chunks;
}

describe("OpenAI Responses decodeStream", () => {
  it("keeps interleaved arguments and completions with their tool calls", async () => {
    const first = { item_id: "fc_first", output_index: 1 };
    const second = { item_id: "fc_second", output_index: 2 };
    const stream = new StreamResponse({
      providerId: "openai",
      modelId: "openai/gpt-4o:responses",
      providerModelName: "gpt-4o",
      params: {},
      inputMessages: [],
      chunkIterator: decodeStream(
        events([
          {
            type: "response.output_item.added",
            output_index: first.output_index,
            item: {
              type: "function_call",
              id: first.item_id,
              call_id: "call_first",
              name: "lookup",
              arguments: "",
            },
          },
          {
            type: "response.output_item.added",
            output_index: second.output_index,
            item: {
              type: "function_call",
              id: second.item_id,
              call_id: "call_second",
              name: "lookup",
              arguments: "",
            },
          },
          {
            type: "response.function_call_arguments.delta",
            ...first,
            delta: '{"city":',
          },
          {
            type: "response.function_call_arguments.delta",
            ...second,
            delta: '{"city":"Taipei"}',
          },
          {
            type: "response.function_call_arguments.done",
            ...second,
            arguments: '{"city":"Taipei"}',
          },
          {
            type: "response.function_call_arguments.delta",
            ...first,
            delta: '"Vienna"}',
          },
          {
            type: "response.function_call_arguments.done",
            ...first,
            arguments: '{"city":"Vienna"}',
          },
        ]),
        false,
      ),
    });

    await stream.consume();
    expect(stream.toolCalls).toEqual([
      {
        type: "tool_call",
        id: "call_second",
        name: "lookup",
        args: '{"city":"Taipei"}',
      },
      {
        type: "tool_call",
        id: "call_first",
        name: "lookup",
        args: '{"city":"Vienna"}',
      },
    ]);
  });

  it("does not attach argument events from an unknown output item to an open call", async () => {
    const chunks = await collect([
      {
        type: "response.output_item.added",
        output_index: 0,
        item: {
          type: "function_call",
          id: "fc_known",
          call_id: "call_known",
          name: "lookup",
          arguments: "",
        },
      },
      {
        type: "response.output_item.added",
        output_index: 1,
        item: { type: "message", id: "msg_1", role: "assistant", content: [] },
      },
      {
        type: "response.function_call_arguments.delta",
        output_index: 2,
        item_id: "fc_unknown",
        delta: "{}",
      },
      {
        type: "response.function_call_arguments.done",
        output_index: 2,
        item_id: "fc_unknown",
        arguments: "{}",
      },
      {
        type: "response.function_call_arguments.delta",
        output_index: 0,
        item_id: "fc_known",
        delta: '{"city":"Kyoto"}',
      },
      {
        type: "response.function_call_arguments.done",
        output_index: 0,
        item_id: "fc_known",
        arguments: '{"city":"Kyoto"}',
      },
    ]);

    expect(chunks.filter((chunk) => chunk.type === "tool_call_chunk")).toEqual([
      {
        type: "tool_call_chunk",
        contentType: "tool_call",
        id: "call_known",
        delta: '{"city":"Kyoto"}',
      },
    ]);
    expect(
      chunks.filter((chunk) => chunk.type === "tool_call_end_chunk"),
    ).toHaveLength(1);
  });

  it("reports cache-write tokens from completed stream usage", async () => {
    const chunks = await collect([
      {
        type: "response.completed",
        response: {
          id: "resp_cache",
          status: "completed",
          output: [],
          usage: {
            input_tokens: 100,
            output_tokens: 5,
            input_tokens_details: { cached_tokens: 20, cache_write_tokens: 30 },
          },
        },
      },
    ]);
    expect(chunks).toContainEqual(
      expect.objectContaining({
        type: "usage_delta_chunk",
        cacheWriteTokens: 30,
      }),
    );
  });

  it("raises when the stream reports response.failed", async () => {
    const stream = collect([
      { type: "response.created", response: { id: "resp_1", output: [] } },
      {
        type: "response.failed",
        response: {
          id: "resp_1",
          status: "failed",
          error: { code: "server_error", message: "The model crashed." },
          output: [],
        },
      },
    ]);

    await expect(stream).rejects.toThrow(APIError);
    await expect(stream).rejects.toThrow(/server_error.*The model crashed/);
  });

  it("raises with defaults when response.failed carries no error", async () => {
    const stream = collect([
      { type: "response.created", response: { id: "resp_1", output: [] } },
      {
        type: "response.failed",
        response: { id: "resp_1", status: "failed", output: [] },
      },
    ]);

    await expect(stream).rejects.toThrow(
      "OpenAI response failed: unknown_error: no error message",
    );
  });

  it("still completes a stream that ends with response.completed", async () => {
    const chunks = await collect([
      { type: "response.created", response: { id: "resp_1", output: [] } },
      {
        type: "response.completed",
        response: {
          id: "resp_1",
          status: "completed",
          output: [],
          usage: { input_tokens: 3, output_tokens: 2 },
        },
      },
    ]);

    expect(chunks.some((chunk) => chunk.type === "usage_delta_chunk")).toBe(
      true,
    );
  });
});
