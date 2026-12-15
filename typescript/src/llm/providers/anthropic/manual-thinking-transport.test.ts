import { afterEach, expect, it, vi } from "vitest";

import { defineFormat, FORMAT_TOOL_NAME } from "@/llm/formatting";
import { user } from "@/llm/messages";
import { defineTool } from "@/llm/tools";

import { AnthropicBetaProvider } from "./beta-provider";
import { AnthropicProvider } from "./provider";

afterEach(() => vi.unstubAllGlobals());

const format = defineFormat({
  mode: "tool",
  __schema: {
    type: "object",
    properties: { title: { type: "string" } },
    required: ["title"],
    additionalProperties: false,
  },
});

const lookup = defineTool({
  name: "lookup",
  description: "Find a book",
  tool: () => "result",
  __schema: {
    type: "object",
    properties: {},
    required: [],
    additionalProperties: false,
  },
});

it.each([
  ["standard", AnthropicProvider, false],
  ["standard", AnthropicProvider, true],
  ["beta", AnthropicBetaProvider, false],
  ["beta", AnthropicBetaProvider, true],
] as const)(
  "sends valid JSON over the SDK fetch for %s (extra tool: %s)",
  async (_name, Provider, extraTool) => {
    const fetch = vi.fn(
      async (request: RequestInfo | URL, init?: RequestInit) => {
        const req = new Request(request, init);
        expect(new URL(req.url).hostname).toBe("anthropic-fixture.invalid");
        const body = await req.json();
        expect(body.model).toBe("claude-haiku-4-5");
        expect(body.thinking.type).toBe("enabled");
        expect(body.thinking.budget_tokens).toBeGreaterThan(0);
        expect(body.tools.map((tool: { name: string }) => tool.name)).toEqual(
          extraTool ? ["lookup", FORMAT_TOOL_NAME] : [FORMAT_TOOL_NAME],
        );
        if (
          body.tool_choice?.type === "any" ||
          body.tool_choice?.type === "tool"
        ) {
          return Response.json(
            {
              type: "error",
              error: {
                type: "invalid_request_error",
                message:
                  "Forced tool choice is incompatible with manual extended thinking",
              },
            },
            { status: 400 },
          );
        }
        return Response.json({
          id: "msg_fixture",
          type: "message",
          role: "assistant",
          model: "claude-haiku-4-5",
          content: [
            {
              type: "tool_use",
              id: "toolu_fixture",
              name: FORMAT_TOOL_NAME,
              input: { title: "Offline fixture" },
            },
          ],
          stop_reason: "tool_use",
          stop_sequence: null,
          usage: { input_tokens: 5, output_tokens: 6 },
        });
      },
    );
    vi.stubGlobal("fetch", fetch);
    const provider = new Provider({
      apiKey: "local-fixture-only",
      baseURL: "https://anthropic-fixture.invalid",
    });
    const response = await provider.call({
      modelId: `${provider.id}/claude-haiku-4-5`,
      messages: [user("Recommend a book")],
      tools: extraTool ? [lookup] : undefined,
      format,
      params: { thinking: { level: "medium" } },
    });
    expect(response.parse()).toEqual({ title: "Offline fixture" });
    expect(fetch).toHaveBeenCalledTimes(1);
  },
);
