import { afterEach, describe, expect, it, vi } from "vitest";
import { z } from "zod";

import { createContext } from "@/llm/context";
import { user } from "@/llm/messages";
import { Model } from "@/llm/models/model";
import {
  registerProvider,
  resetProviderRegistry,
} from "@/llm/providers/registry";
import { StreamResponse } from "@/llm/responses/stream-response";
import { defineTool } from "@/llm/tools";

const modelId = "minimax/MiniMax-M4";
const info = { id: "completion", created: 0, model: "MiniMax-M4" };

function completion(message: Record<string, unknown>, finish = "stop") {
  return Response.json({
    ...info,
    object: "chat.completion",
    choices: [
      {
        index: 0,
        message: { role: "assistant", ...message },
        finish_reason: finish,
      },
    ],
  });
}

function streamCompletion(deltas: Record<string, unknown>[], finish: string) {
  const chunks = [...deltas, {}].map((delta, i) => ({
    ...info,
    object: "chat.completion.chunk",
    choices: [
      { index: 0, delta, finish_reason: i === deltas.length ? finish : null },
    ],
  }));
  return new Response(
    chunks.map((c) => `data: ${JSON.stringify(c)}\n\n`).join("") +
      "data: [DONE]\n\n",
    { headers: { "content-type": "text/event-stream" } },
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetProviderRegistry();
});

describe("MiniMax-M4", () => {
  it.each([
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "default",
    "none",
  ] as const)("encodes %s effort", async (level) => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(completion({ content: "43" }));
    vi.stubGlobal("fetch", fetchMock);
    registerProvider("minimax", { apiKey: "test-key" });
    const model = new Model(modelId, { thinking: { level } });
    if (level === "none") {
      await expect(model.call("17+26")).rejects.toThrow("Disabling thinking");
      expect(fetchMock).not.toHaveBeenCalled();
    } else {
      await model.call("17+26");
      const init = fetchMock.mock.calls[0]?.[1];
      const body = JSON.parse(String(init?.body));
      expect(body.model).toBe("MiniMax-M4");
      expect(body.reasoning_effort).toBe(
        level === "default" ? undefined : level === "minimal" ? "low" : level,
      );
    }
  });

  it.each([false, true])(
    "preserves reasoning and call IDs when streaming is %s",
    async (streaming) => {
      const tool = defineTool({
        name: "lookup_color",
        description: "Look up the color for a slot",
        validator: z.object({ slot: z.number() }),
        tool: ({ slot }) => {
          expect(slot).toBe(23);
          return "cobalt";
        },
      });
      const call = {
        id: "call_23",
        type: "function",
        function: { name: tool.name, arguments: '{"slot":23}' },
      };
      const reasoning = "synthetic fixture";
      const fetchMock = vi
        .fn<typeof fetch>()
        .mockResolvedValueOnce(
          streaming
            ? streamCompletion(
                [
                  { reasoning_content: "synthetic " },
                  { reasoning_content: "fixture" },
                  { tool_calls: [{ ...call, index: 0 }] },
                ],
                "tool_calls",
              )
            : completion(
                { reasoning_content: reasoning, tool_calls: [call] },
                "tool_calls",
              ),
        )
        .mockResolvedValueOnce(
          streaming
            ? streamCompletion([{ content: "cobalt" }], "stop")
            : completion({ content: "cobalt" }),
        )
        .mockImplementation(async () => completion({ content: "cobalt" }));
      vi.stubGlobal("fetch", fetchMock);
      registerProvider("minimax", { apiKey: "test-key" });
      const model = new Model(modelId, { thinking: { level: "xhigh" } });
      const options = { tools: [tool] };
      const first = streaming
        ? await model.stream("Look up slot 23", options)
        : await model.call("Look up slot 23", options);
      if (first instanceof StreamResponse) await first.consume();
      const outputs = await first.executeTools();
      const final = await first.resume(outputs);
      if (final instanceof StreamResponse) await final.consume();
      expect(final.text()).toBe("cobalt");
      const followUp = JSON.parse(String(fetchMock.mock.calls[1]?.[1]?.body));
      expect(followUp.messages.at(-2)).toMatchObject({
        reasoning_content: reasoning,
        tool_calls: [call],
      });
      expect(followUp.messages.at(-1)).toMatchObject({
        role: "tool",
        tool_call_id: call.id,
      });
      await new Model("minimax/MiniMax-M3").resume(first, outputs);
      const differentModel = JSON.parse(
        String(fetchMock.mock.calls[2]?.[1]?.body),
      );
      expect(differentModel.messages.at(-2)).not.toHaveProperty(
        "reasoning_content",
      );
      const old = first.messages.at(-1);
      if (old?.role !== "assistant") throw new Error("missing tool call");
      const ctxResponse = await model.contextCall(createContext({}), [
        { ...old, providerId: "openai" },
        user(outputs),
      ]);
      expect(ctxResponse.messages.at(-1)).toMatchObject({
        providerId: "minimax",
        modelId,
      });
      const foreign = JSON.parse(String(fetchMock.mock.calls[3]?.[1]?.body));
      expect(foreign.messages.at(-2)).not.toHaveProperty("reasoning_content");
    },
  );
});
