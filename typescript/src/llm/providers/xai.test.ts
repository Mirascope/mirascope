import { afterEach, describe, expect, it, vi } from "vitest";

import { user } from "@/llm/messages";
import { buildRequestParams } from "@/llm/providers/openai/responses/_utils";
import { XAIProvider } from "@/llm/providers/xai";

describe("XAIProvider", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("preserves temperature and topP for xAI models on the Responses API", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          id: "resp_xai_test",
          object: "response",
          created_at: 0,
          model: "grok-4",
          output: [
            {
              type: "message",
              id: "msg_test",
              status: "completed",
              role: "assistant",
              content: [
                { type: "output_text", text: "hello", annotations: [] },
              ],
            },
          ],
          status: "completed",
          usage: { input_tokens: 1, output_tokens: 1, total_tokens: 2 },
        }),
        { headers: { "content-type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

    const provider = new XAIProvider({ apiKey: "test-key" });
    await provider.call({
      modelId: "xai/grok-4",
      messages: [user("hello")],
      params: { temperature: 0.7, topP: 0.9 },
    });

    const [, init] = fetchMock.mock.calls[0] as [URL, RequestInit];
    const body = JSON.parse(String(init.body));
    expect(body.model).toBe("grok-4");
    expect(body.temperature).toBe(0.7);
    expect(body.top_p).toBe(0.9);
    expect(warnSpy).not.toHaveBeenCalled();
  });

  it("preserves temperature and topP in buildRequestParams for xai/ model IDs", () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

    const params = buildRequestParams(
      "xai/grok-4",
      [user("hello")],
      undefined,
      undefined,
      { temperature: 0.7, topP: 0.9 },
    );

    expect(params.temperature).toBe(0.7);
    expect(params.top_p).toBe(0.9);
    expect(warnSpy).not.toHaveBeenCalled();
  });

  it("still drops temperature and topP for OpenAI reasoning models", () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

    const params = buildRequestParams(
      "openai/o3-mini",
      [user("hello")],
      undefined,
      undefined,
      { temperature: 0.7, topP: 0.9 },
    );

    expect(params.temperature).toBeUndefined();
    expect(params.top_p).toBeUndefined();
    expect(warnSpy).toHaveBeenCalledTimes(2);
  });
});
