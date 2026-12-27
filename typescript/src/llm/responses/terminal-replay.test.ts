import { expect, it } from "vitest";
import { z } from "zod";

import type { StreamResponseChunk } from "@/llm/responses/chunks";

import { defineFormat, FORMAT_TOOL_NAME } from "@/llm/formatting";
import { StreamResponse } from "@/llm/responses/stream-response";

const json = '{"title":"available prefix"}';
const error = new Error("fixture stream interruption");

function fixture(mode: "json" | "tool", terminal: { failure: unknown } | null) {
  const counts = { started: 0, reads: 0 };
  const frames: StreamResponseChunk[] =
    mode === "json"
      ? [
          { type: "text_start_chunk", contentType: "text" },
          { type: "text_chunk", contentType: "text", delta: json },
          { type: "text_end_chunk", contentType: "text" },
        ]
      : [
          {
            type: "tool_call_start_chunk",
            contentType: "tool_call",
            id: "format",
            name: FORMAT_TOOL_NAME,
          },
          {
            type: "tool_call_chunk",
            contentType: "tool_call",
            id: "format",
            delta: json,
          },
          {
            type: "tool_call_end_chunk",
            contentType: "tool_call",
            id: "format",
          },
        ];

  async function* upstream() {
    counts.started++;
    for (const frame of frames) yield frame;
    if (terminal) throw terminal.failure;
  }
  const iterator = upstream();
  const response = new StreamResponse<{ title: string }>({
    providerId: "anthropic",
    modelId: "anthropic/claude-haiku-4-5",
    providerModelName: "claude-haiku-4-5",
    params: {},
    inputMessages: [],
    format: defineFormat({
      mode,
      validator: z.object({ title: z.string() }),
    }),
    chunkIterator: {
      next() {
        counts.reads++;
        return iterator.next();
      },
    },
  });
  return { response, counts };
}

it.each(["json", "tool"] as const)(
  "%s: replay and consume preserve the failure even if the cached JSON is valid",
  async (mode) => {
    const { response, counts } = fixture(mode, { failure: error });
    const seen: string[] = [];
    await expect(
      (async () => {
        for await (const text of response.textStream()) seen.push(text);
      })(),
    ).rejects.toBe(error);
    expect(seen).toEqual([json]);
    expect(response.consumed).toBe(false);
    expect(response.finishReason).toBeNull();
    expect(response.parse()).toEqual({ title: "available prefix" });
    expect(counts).toEqual({ started: 1, reads: 4 });

    const replay = response.structuredStream();
    expect(await replay.next()).toEqual({
      value: { title: "available prefix" },
      done: false,
    });
    const replayTerminal = await replay.next().then(
      (value) => ({ resolved: value }),
      (failure: unknown) => ({ rejected: failure }),
    );
    const consumeTerminal = await response.consume().then(
      () => ({ resolved: true }),
      (failure: unknown) => ({ rejected: failure }),
    );
    expect({
      replayTerminal,
      consumeTerminal,
      consumed: response.consumed,
      ...counts,
    }).toEqual({
      replayTerminal: { rejected: error },
      consumeTerminal: { rejected: error },
      consumed: false,
      started: 1,
      reads: 4,
    });
  },
);

it("preserves rejection with undefined rather than mistaking it for no error", async () => {
  const { response, counts } = fixture("json", { failure: undefined });
  await expect(response.consume()).rejects.toBeUndefined();
  await expect(response.consume()).rejects.toBeUndefined();
  expect(response.consumed).toBe(false);
  expect(counts).toEqual({ started: 1, reads: 4 });
});

it("replays clean EOF without requesting more from the source", async () => {
  const { response, counts } = fixture("json", null);
  await response.consume();
  const replay = response.structuredStream();
  expect((await replay.next()).value).toEqual({ title: "available prefix" });
  expect((await replay.next()).done).toBe(true);
  await response.consume();
  expect(response.consumed).toBe(true);
  expect(counts).toEqual({ started: 1, reads: 4 });
});

it("does not treat an early consumer return as an upstream failure", async () => {
  const { response, counts } = fixture("json", null);
  const first = response.textStream();
  expect(await first.next()).toMatchObject({ value: json, done: false });
  await first.return(undefined);
  expect(response.consumed).toBe(false);
  expect(counts).toEqual({ started: 1, reads: 2 });
  await response.consume();
  expect(response.consumed).toBe(true);
  expect(response.parse()).toEqual({ title: "available prefix" });
  expect(counts).toEqual({ started: 1, reads: 4 });
});
