import { expect, it, vi } from "vitest";
import { z } from "zod";

import { APIError } from "@/llm/exceptions";
import { defineFormat } from "@/llm/formatting";
import { user } from "@/llm/messages";
import { OpenAIResponsesProvider } from "@/llm/providers/openai/responses/provider";

const payload = '{"title":"received prefix"}';

it.each(["failed", "completed"] as const)(
  "an OpenAI Responses %s terminal is stable across readers",
  async (status) => {
    const frames = [
      {
        type: "response.output_text.delta",
        item_id: "msg_fixture",
        output_index: 0,
        content_index: 0,
        delta: payload,
      },
      {
        type: "response.output_text.done",
        item_id: "msg_fixture",
        output_index: 0,
        content_index: 0,
        text: payload,
      },
      {
        type: `response.${status}`,
        response: {
          id: "resp_fixture",
          output: [],
          status,
          ...(status === "failed"
            ? {
                error: {
                  code: "server_error",
                  message: "fixture terminal failure",
                },
              }
            : { usage: { input_tokens: 3, output_tokens: 2 } }),
        },
      },
    ];
    const sse = frames
      .map(
        (event, sequence_number) =>
          `event: ${event.type}\ndata: ${JSON.stringify({ ...event, sequence_number })}\n\n`,
      )
      .join("");
    const fetch = vi.fn(
      async (_request: unknown) =>
        new Response(sse, { headers: { "Content-Type": "text/event-stream" } }),
    );
    vi.stubGlobal("fetch", fetch);
    try {
      const provider = new OpenAIResponsesProvider({
        apiKey: "fixture",
        baseURL: "https://fixture.invalid/v1",
      });
      const response = await provider.stream({
        modelId: "openai/gpt-5-mini:responses",
        messages: [user("Fixture")],
        format: defineFormat({
          mode: "json",
          validator: z.object({ title: z.string() }),
        }),
      });
      const first = response.textStream();
      expect(await first.next()).toEqual({ value: payload, done: false });
      const terminal = await first.next().then(
        (value) => ({ done: value.done }),
        (error: unknown) => ({ error }),
      );
      const replay = response.structuredStream();
      expect(await replay.next()).toEqual({
        value: { title: "received prefix" },
        done: false,
      });
      expect(fetch).toHaveBeenCalledTimes(1);
      expect(String(fetch.mock.calls[0]?.[0])).toContain("/v1/responses");
      if (status === "failed") {
        expect(terminal).toHaveProperty("error", expect.any(APIError));
        const error = "error" in terminal ? terminal.error : undefined;
        expect(String(error)).toContain("fixture terminal failure");
        await expect(replay.next()).rejects.toBe(error);
        await expect(response.consume()).rejects.toBe(error);
        expect(response.consumed).toBe(false);
      } else {
        expect(terminal).toEqual({ done: true });
        expect((await replay.next()).done).toBe(true);
        await response.consume();
        expect(response.consumed).toBe(true);
        expect(response.usage?.outputTokens).toBe(2);
      }
      expect(fetch).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);
