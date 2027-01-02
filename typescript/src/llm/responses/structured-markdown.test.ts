import { describe, expect, it } from "vitest";
import { z } from "zod";

import type { StreamResponseChunk } from "@/llm/responses/chunks";

import { defineFormat } from "@/llm/formatting";
import { StreamResponse } from "@/llm/responses/stream-response";

// eslint-disable-next-line @typescript-eslint/require-await
async function* streamChunks(chunks: StreamResponseChunk[]) {
  yield* chunks;
}

const OPEN = "```json";
const CLOSE = "```";

describe("structured JSON with quoted Markdown delimiters", () => {
  const format = defineFormat<{ snippet: string }>({
    mode: "json",
    validator: z.object({ snippet: z.string() }),
  });

  it.each([
    ["raw JSON containing a Markdown excerpt", "", "", "```json\n[1,2]\n```"],
    [
      "actual outer fence with literal backticks",
      "```json\n",
      "\n```",
      'quoted "text" with ``` and a backslash \\',
    ],
    [
      "actual inline fence following prose",
      'Preamble with "quotation and [note] ```json ',
      " ``` after",
      "works",
    ],
    [
      "a line-leading fence after a quoted preamble with an unmatched bracket",
      'The [ symbol means inclusive. "Here is the answer:\n' + OPEN + "\n",
      "\n" + CLOSE + '\n"',
      "works",
    ],
    [
      "an indented CRLF opening fence after a quoted preamble",
      'The [ symbol means inclusive. "Here is the answer:\r\n \t' +
        OPEN +
        "\r\n",
      "\r\n" + CLOSE,
      "works",
    ],
    [
      "an opening fence on a line separated by carriage returns",
      'The [ symbol means inclusive. "Here is the answer:\r' + OPEN + "\r",
      "\r" + CLOSE,
      "works",
    ],
    [
      "a complete payload without a closing fence after a quoted preamble",
      'The [ symbol means inclusive. "Here is the answer:\n' + OPEN + "\n",
      "",
      "works",
    ],
  ])(
    "preserves %s throughout streaming and final parse",
    async (_name, before, after, snippet) => {
      const result = { snippet };
      const text = before + JSON.stringify(result) + after;
      const chunks: StreamResponseChunk[] = [
        { type: "text_start_chunk", contentType: "text" },
        ...Array.from(text, (delta) => ({
          type: "text_chunk" as const,
          contentType: "text" as const,
          delta,
        })),
        { type: "text_end_chunk", contentType: "text" },
      ];
      const response = new StreamResponse({
        providerId: "anthropic",
        modelId: "anthropic/claude-sonnet-4-20250514",
        providerModelName: "claude-sonnet-4-20250514",
        params: {},
        inputMessages: [],
        chunkIterator: streamChunks(chunks),
        format,
      });

      const partials = [];
      for await (const partial of response.structuredStream()) {
        partials.push(partial);
      }

      expect.soft(partials.at(-1)).toEqual(result);
      if (!before) expect.soft(partials.some(Array.isArray)).toBe(false);
      expect(response.parse()).toEqual(result);
    },
  );
});
