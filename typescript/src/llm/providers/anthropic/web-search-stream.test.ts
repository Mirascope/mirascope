import { expect, it } from "vitest";

import { assistant, user } from "@/llm/messages";

import { buildRequestParams } from "./_utils";
import { decodeBetaStream } from "./beta-decode-stream";
import { buildBetaRequestParams } from "./beta-encode";
import { decodeStream } from "./decode-stream";

it.each(["standard", "beta"])(
  "replays %s server tools and citations on the next turn",
  async (api) => {
    const search = {
      type: "server_tool_use",
      name: "web_search",
      id: "srv_1",
      input: {},
    };
    const results = {
      type: "web_search_tool_result",
      tool_use_id: "srv_1",
      content: [
        {
          type: "web_search_result",
          url: "https://example.com",
          title: "Example",
          encrypted_content: "opaque",
          page_age: null,
        },
      ],
    };
    const citation = {
      type: "web_search_result_location",
      url: "https://example.com",
      title: "Example",
      encrypted_index: "index",
      cited_text: "Example",
    };
    async function* events() {
      yield { type: "content_block_start", index: 0, content_block: search };
      for (const partial_json of ['{"query":', '"example"}'])
        yield {
          type: "content_block_delta",
          index: 0,
          delta: { type: "input_json_delta", partial_json },
        };
      yield { type: "content_block_stop", index: 0 };
      yield { type: "content_block_start", index: 1, content_block: results };
      yield { type: "content_block_stop", index: 1 };
      yield {
        type: "content_block_start",
        index: 2,
        content_block: { type: "text", text: "", citations: null },
      };
      yield {
        type: "content_block_delta",
        index: 2,
        delta: { type: "text_delta", text: "answer" },
      };
      yield {
        type: "content_block_delta",
        index: 2,
        delta: { type: "citations_delta", citation },
      };
      yield { type: "content_block_stop", index: 2 };
    }
    const stream =
      api === "beta"
        ? decodeBetaStream(
            events() as Parameters<typeof decodeBetaStream>[0],
            false,
          )
        : decodeStream(events() as Parameters<typeof decodeStream>[0], false);
    const chunks = [];
    for await (const chunk of stream) chunks.push(chunk);
    expect(chunks.some((chunk) => chunk.type.startsWith("tool_call_"))).toBe(
      false,
    );
    const rawMessage = chunks.find(
      (c) => c.type === "raw_message_chunk",
    )?.rawMessage;
    const expected = {
      role: "assistant",
      content: [
        { ...search, input: { query: "example" } },
        results,
        { type: "text", text: "answer", citations: [citation] },
      ],
    };
    expect(rawMessage).toEqual(expected);
    expect(search.input).toEqual({});
    const modelId = "anthropic/claude-sonnet-4-5";
    const messages = [
      user("search"),
      assistant("answer", { modelId, providerId: "anthropic", rawMessage }),
      user("follow up"),
    ];
    const build = api === "beta" ? buildBetaRequestParams : buildRequestParams;
    expect(build(modelId, messages).messages[1]).toEqual(expected);
  },
);
