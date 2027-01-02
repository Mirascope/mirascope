/**
 * Resuming a response whose structured output came from the format tool.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { defineFormat, FORMAT_TOOL_NAME } from "@/llm/formatting";
import { Model } from "@/llm/models";
import {
  registerProvider,
  resetProviderRegistry,
} from "@/llm/providers/registry";

const baseURL = "https://provider-fixture.invalid";
const output = { title: "Emma" };

const format = defineFormat<{ title: string }>({
  mode: "tool",
  __schema: {
    type: "object",
    properties: { title: { type: "string" } },
    required: ["title"],
    additionalProperties: false,
  },
});

const anthropicMessage = {
  id: "msg_fixture",
  type: "message",
  role: "assistant",
  model: "claude-haiku-4-5",
  content: [
    { type: "tool_use", id: "call_1", name: FORMAT_TOOL_NAME, input: output },
  ],
  stop_reason: "tool_use",
  stop_sequence: null,
  usage: { input_tokens: 5, output_tokens: 6 },
};

const anthropicStream = [
  {
    type: "message_start",
    message: { ...anthropicMessage, content: [], stop_reason: null },
  },
  {
    type: "content_block_start",
    index: 0,
    content_block: { ...anthropicMessage.content[0], input: {} },
  },
  {
    type: "content_block_delta",
    index: 0,
    delta: { type: "input_json_delta", partial_json: JSON.stringify(output) },
  },
  { type: "content_block_stop", index: 0 },
  {
    type: "message_delta",
    delta: { stop_reason: "tool_use", stop_sequence: null },
    usage: { output_tokens: 6 },
  },
  { type: "message_stop" },
];

const completion = {
  id: "chatcmpl_fixture",
  object: "chat.completion",
  created: 1,
  model: "gpt-4o",
  choices: [
    {
      index: 0,
      finish_reason: "stop",
      message: {
        role: "assistant",
        content: null,
        refusal: null,
        tool_calls: [
          {
            id: "call_1",
            type: "function",
            function: {
              name: FORMAT_TOOL_NAME,
              arguments: JSON.stringify(output),
            },
          },
        ],
      },
    },
  ],
};

const openaiResponse = {
  id: "resp_fixture",
  object: "response",
  created_at: 1,
  model: "gpt-4o",
  status: "completed",
  output: [
    {
      type: "function_call",
      id: "fc_1",
      call_id: "call_1",
      name: FORMAT_TOOL_NAME,
      arguments: JSON.stringify(output),
      status: "completed",
    },
  ],
};

const googleResponse = {
  candidates: [
    {
      content: {
        role: "model",
        parts: [{ functionCall: { name: FORMAT_TOOL_NAME, args: output } }],
      },
      finishReason: "STOP",
    },
  ],
};

/** Answer every request with the fixture and record the request bodies. */
function stubProvider(
  provider: "anthropic" | "openai" | "google",
  body: string,
) {
  const requests: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = new Request(input, init);
      requests.push((await request.json()) as Record<string, unknown>);
      const type = body.startsWith("event:")
        ? "text/event-stream"
        : "application/json";
      return new Response(body, { headers: { "content-type": type } });
    },
  );
  registerProvider(provider, { apiKey: "local-fixture-only", baseURL });
  return requests;
}

describe("resuming a response that used the format tool", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    resetProviderRegistry();
  });

  const text = JSON.stringify(output);

  it.each([
    {
      name: "anthropic",
      provider: "anthropic",
      modelId: "anthropic/claude-haiku-4-5",
      fixture: anthropicMessage,
      history: "messages",
      expected: { role: "assistant", content: text },
    },
    {
      name: "openai:completions",
      provider: "openai",
      modelId: "openai/gpt-4o:completions",
      fixture: completion,
      history: "messages",
      expected: { role: "assistant", content: text },
    },
    {
      name: "openai:responses",
      provider: "openai",
      modelId: "openai/gpt-4o:responses",
      fixture: openaiResponse,
      history: "input",
      expected: { role: "assistant", content: text },
    },
    {
      name: "google",
      provider: "google",
      modelId: "google/gemini-2.5-flash",
      fixture: googleResponse,
      history: "contents",
      expected: { role: "model", parts: [{ text }] },
    },
  ] as const)(
    "sends the structured output as text ($name)",
    async ({ provider, modelId, fixture, history, expected }) => {
      const requests = stubProvider(provider, JSON.stringify(fixture));

      const response = await new Model(modelId).call("Recommend a book", {
        format,
      });
      expect(response.parse()).toEqual(output);
      await response.resume("Recommend another one");

      expect(requests).toHaveLength(2);
      expect(requests[1]![history]).toContainEqual(expected);
      expect(JSON.stringify(requests[1]![history])).not.toMatch(
        /tool_use|tool_calls|function_call|functionCall/,
      );
    },
  );

  it("sends the structured output of a stream as text", async () => {
    const requests = stubProvider(
      "anthropic",
      anthropicStream
        .map((e) => `event: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`)
        .join(""),
    );

    const response = await new Model("anthropic/claude-haiku-4-5").stream(
      "Recommend a book",
      { format },
    );
    await response.consume();
    expect(response.parse()).toEqual(output);
    await (await response.resume("Recommend another one")).consume();

    expect(requests[1]!.messages).toContainEqual({
      role: "assistant",
      content: text,
    });
  });
});
