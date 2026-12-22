import { describe, expect, it } from "vitest";
import { z } from "zod";

import type { StreamResponseChunk } from "@/llm/responses/chunks";

import { defineFormat, FORMAT_TOOL_NAME, type Format } from "@/llm/formatting";
import { StreamResponse } from "@/llm/responses/stream-response";

type Mode = "json" | "tool";

async function* chunksOf(chunks: StreamResponseChunk[]) {
  for (const chunk of chunks) yield chunk;
}

function response<F>(mode: Mode, deltas: string[], format: Format<F>) {
  const chunks: StreamResponseChunk[] =
    mode === "json"
      ? [
          { type: "text_start_chunk", contentType: "text" },
          ...deltas.map((delta) => ({
            type: "text_chunk" as const,
            contentType: "text" as const,
            delta,
          })),
          { type: "text_end_chunk", contentType: "text" },
        ]
      : [
          {
            type: "tool_call_start_chunk",
            contentType: "tool_call",
            id: "format",
            name: FORMAT_TOOL_NAME,
          },
          ...deltas.map((delta) => ({
            type: "tool_call_chunk" as const,
            contentType: "tool_call" as const,
            id: "format",
            delta,
          })),
          {
            type: "tool_call_end_chunk",
            contentType: "tool_call",
            id: "format",
          },
        ];
  return new StreamResponse<F>({
    providerId: "anthropic",
    modelId: "anthropic/claude-haiku-4-5",
    providerModelName: "claude-haiku-4-5",
    inputMessages: [],
    params: {},
    chunkIterator: chunksOf(chunks),
    format,
  });
}

async function collect(it: AsyncGenerator<unknown>): Promise<unknown[]> {
  const values: unknown[] = [];
  for await (const value of it) values.push(value);
  return values;
}

const expected = [{ title: "A" }, { title: "AB" }, { title: "ABC" }];

describe.each(["json", "tool"] as const)("%s structured replay", (mode) => {
  function make() {
    return response(
      mode,
      ['{"title":"A', "B", 'C"}'],
      defineFormat<{ title: string }>({
        mode,
        validator: z.object({ title: z.string() }),
      }),
    );
  }

  it("delivers the incremental sequence to a fresh consumer", async () => {
    const stream = make();
    expect(await collect(stream.structuredStream())).toEqual(expected);
    expect(stream.parse()).toEqual(expected[2]);
  });

  it("replays each cached prefix after consumption, not the final object repeatedly", async () => {
    const stream = make();
    await collect(stream.textStream());
    expect(await collect(stream.structuredStream())).toEqual(expected);
    expect(stream.parse()).toEqual(expected[2]);
  });

  it("does not fast-forward a paused consumer when textStream drains the rest", async () => {
    const stream = make();
    const iterator = stream.structuredStream();
    expect(await iterator.next()).toMatchObject({
      done: false,
      value: expected[0],
    });
    expect(await collect(stream.textStream())).toEqual([
      '{"title":"A',
      "B",
      'C"}',
    ]);
    expect(await collect(iterator)).toEqual(expected.slice(1));
    expect(stream.parse()).toEqual(expected[2]);
  });
});

it("replays multiple text blocks without including thoughts or unscoped text", async () => {
  const stream = new StreamResponse<{ title: string }>({
    providerId: "anthropic",
    modelId: "anthropic/claude-haiku-4-5",
    providerModelName: "claude-haiku-4-5",
    inputMessages: [],
    params: {},
    format: defineFormat({
      mode: "json",
      validator: z.object({ title: z.string() }),
    }),
    chunkIterator: chunksOf([
      { type: "text_start_chunk", contentType: "text" },
      { type: "text_chunk", contentType: "text", delta: '{"title":"A' },
      { type: "text_end_chunk", contentType: "text" },
      { type: "thought_start_chunk", contentType: "thought" },
      { type: "thought_chunk", contentType: "thought", delta: "note" },
      { type: "thought_end_chunk", contentType: "thought" },
      { type: "text_chunk", contentType: "text", delta: "unscoped" },
      { type: "text_start_chunk", contentType: "text" },
      { type: "text_chunk", contentType: "text", delta: 'B"}' },
      { type: "text_end_chunk", contentType: "text" },
    ]),
  });
  const live = await collect(stream.structuredStream());
  expect(live).toEqual([{ title: "A" }, { title: "A" }, { title: "AB" }]);
  expect(await collect(stream.structuredStream())).toEqual(live);
  expect(stream.parse()).toEqual({ title: "AB" });
});
