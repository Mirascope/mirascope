import { GenerateContentResponse } from "@google/genai";
import { expect, it } from "vitest";

import * as anthropic from "./anthropic/decode-stream";
import * as google from "./google/decode-stream";
import * as completions from "./openai/completions/decode-stream";
import { decodeResponse } from "./openai/responses/_utils";
import * as responses from "./openai/responses/decode-stream";

it("keeps hidden thinking in Anthropic raw blocks without emitting thought chunks", () => {
  const state = anthropic.createDecodeState(false);
  const events = [
    { type: "message_start", message: {} },
    {
      type: "content_block_start",
      index: 0,
      content_block: { type: "thinking", thinking: "" },
    },
    {
      type: "content_block_delta",
      index: 0,
      delta: { type: "thinking_delta", thinking: "hidden" },
    },
    {
      type: "content_block_delta",
      index: 0,
      delta: { type: "signature_delta", signature: "s" },
    },
    { type: "content_block_stop", index: 0 },
    { type: "message_delta", delta: { stop_reason: null } },
  ];
  const chunks = events.flatMap((event) =>
    anthropic.decodeStreamEvent(
      event as Parameters<typeof anthropic.decodeStreamEvent>[0],
      state,
    ),
  );
  expect(chunks.every((chunk) => chunk.type === "raw_stream_event_chunk")).toBe(
    true,
  );
  expect(state.accumulatedBlocks).toEqual([
    { type: "thinking", thinking: "hidden", signature: "s" },
  ]);
});

it("does not append text or thinking deltas to a mismatched Anthropic block", () => {
  const state = anthropic.createDecodeState(false);
  const events = [
    {
      type: "content_block_start",
      index: 0,
      content_block: { type: "redacted_thinking", data: "private" },
    },
    {
      type: "content_block_delta",
      index: 0,
      delta: { type: "text_delta", text: "wrong" },
    },
    {
      type: "content_block_delta",
      index: 0,
      delta: { type: "thinking_delta", thinking: "wrong" },
    },
    {
      type: "content_block_delta",
      index: 0,
      delta: { type: "signature_delta", signature: "wrong" },
    },
  ];
  for (const event of events)
    anthropic.decodeStreamEvent(
      event as Parameters<typeof anthropic.decodeStreamEvent>[0],
      state,
    );
  expect(state.currentBlock).toEqual({
    type: "redacted_thinking",
    data: "private",
  });
});

it("handles Gemini metadata-only parts and omitted prompt counts", () => {
  const response = new GenerateContentResponse();
  response.candidates = [
    {
      content: {
        parts: [{ thought: true, text: "hidden" }, { thoughtSignature: "abc" }],
      },
    },
  ];
  response.usageMetadata = { candidatesTokenCount: 2 };
  const chunks = google.decodeStreamEvent(
    response,
    google.createDecodeState(false),
  );
  expect(chunks.map((c) => c.type)).toEqual([
    "raw_stream_event_chunk",
    "usage_delta_chunk",
  ]);
});

it("ends a normal Chat Completions stream without an error reason", () => {
  const chunks = completions.decodeStreamEvent(
    { choices: [{ delta: {}, finish_reason: "stop" }] } as Parameters<
      typeof completions.decodeStreamEvent
    >[0],
    completions.createDecodeState(),
  );
  expect(chunks.some((c) => c.type === "finish_reason_chunk")).toBe(false);
});

it("handles empty Responses items, hidden reasoning and incomplete metadata", () => {
  const state = responses.createDecodeState(false);
  for (const type of [
    "response.output_text.done",
    "response.reasoning_summary_text.delta",
    "response.reasoning_summary_text.done",
    "response.in_progress",
    "response.incomplete",
  ]) {
    const chunks = responses.decodeStreamEvent(
      { type, response: {} } as Parameters<
        typeof responses.decodeStreamEvent
      >[0],
      state,
    );
    expect(chunks.map((c) => c.type)).toEqual(["raw_stream_event_chunk"]);
  }
  const response = decodeResponse(
    {
      output: [{ type: "web_search_call", id: "search", status: "completed" }],
    } as Parameters<typeof decodeResponse>[0],
    "openai/gpt-4o",
  );
  expect(response.assistantMessage.content).toEqual([]);
});

it("reports a filtered completion as a refusal", () => {
  const chunks = completions.decodeStreamEvent(
    { choices: [{ delta: {}, finish_reason: "content_filter" }] } as Parameters<
      typeof completions.decodeStreamEvent
    >[0],
    completions.createDecodeState(),
  );
  expect(chunks.some((c) => c.type === "finish_reason_chunk")).toBe(true);
});
