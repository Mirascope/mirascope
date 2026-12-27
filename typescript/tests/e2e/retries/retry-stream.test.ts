/**
 * E2E tests for retry stream behavior.
 *
 * Tests streaming retry patterns including StreamRestarted exception handling.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  thoughtStart,
  thoughtChunk,
  thoughtEnd,
  toolCallStart,
  toolCallChunk,
  toolCallEnd,
} from "@/llm/content";
import { createContext } from "@/llm/context";
import { RetriesExhausted, StreamRestarted } from "@/llm/exceptions";
import { user } from "@/llm/messages";
import { Model } from "@/llm/models";
import {
  rawMessageChunk,
  rawStreamEventChunk,
  usageDeltaChunk,
} from "@/llm/responses/chunks";
import { ContextStreamResponse } from "@/llm/responses/context-stream-response";
import { StreamResponse } from "@/llm/responses/stream-response";
import { RetryModel, retryModel } from "@/llm/retries/retry-model";
import {
  RetryStreamResponse,
  ContextRetryStreamResponse,
} from "@/llm/retries/retry-stream-responses";
import { defineContextTool, defineTool } from "@/llm/tools";

import {
  setupMockProvider,
  teardownMockProvider,
  SERVER_ERROR,
  CONNECTION_ERROR,
  type MockProvider,
} from "./mock-provider";

// Mock sleep to avoid actual delays in tests
vi.mock("@/llm/retries/utils", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/llm/retries/utils")>();
  return {
    ...actual,
    sleep: vi.fn().mockResolvedValue(undefined),
  };
});

describe("RetryModel stream", () => {
  let mockProvider: MockProvider;

  beforeEach(() => {
    vi.clearAllMocks();
    mockProvider = setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  describe("successful streams", () => {
    it("retries a failure while opening the initial stream", async () => {
      vi.spyOn(Model.prototype, "stream").mockRejectedValueOnce(
        CONNECTION_ERROR,
      );
      const model = retryModel("mock/test-model", { maxRetries: 1 });

      const response = await model.stream("Hello");

      expect(response.retryFailures).toHaveLength(1);
      expect(response.retryFailures[0]?.exception).toBe(CONNECTION_ERROR);
      const chunks: string[] = [];
      for await (const text of response.textStream()) {
        chunks.push(text);
      }
      expect(chunks.join("")).toBe("mock response");
    });

    it("exhausts the retry budget while opening streams", async () => {
      vi.spyOn(Model.prototype, "stream")
        .mockRejectedValueOnce(CONNECTION_ERROR)
        .mockRejectedValueOnce(SERVER_ERROR);
      const model = retryModel("mock/test-model", { maxRetries: 1 });

      await expect(model.stream("Hello")).rejects.toThrow(RetriesExhausted);
    });

    it("returns RetryStreamResponse", async () => {
      const model = retryModel("mock/test-model", { maxRetries: 3 });

      const response = await model.stream("Hello");

      expect(response).toBeInstanceOf(RetryStreamResponse);
    });

    it("streams text content", async () => {
      const model = retryModel("mock/test-model", { maxRetries: 3 });

      const response = await model.stream("Hello");
      const chunks: string[] = [];
      for await (const text of response.textStream()) {
        chunks.push(text);
        expect(response.text()).toBe(chunks.join(""));
      }

      expect(chunks.join("")).toBe("mock response");
      expect(response.consumed).toBe(true);
    });
  });

  describe("stream retry on error", () => {
    it("retries a failure opening a replacement stream", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR]);
      const response = await retryModel("mock/test-model", {
        maxRetries: 2,
      }).stream("Hello");
      vi.spyOn(Model.prototype, "stream").mockRejectedValueOnce(SERVER_ERROR);

      await expect(response.consume()).rejects.toThrow(StreamRestarted);
      expect(
        response.retryFailures.map((failure) => failure.exception),
      ).toEqual([CONNECTION_ERROR, SERVER_ERROR]);
      const text: string[] = [];
      for await (const chunk of response.textStream()) text.push(chunk);
      expect(text.join("")).toBe("mock response");
    });

    it("counts replacement stream creation failures toward exhaustion", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR]);
      const response = await retryModel("mock/test-model", {
        maxRetries: 1,
      }).stream("Hello");
      vi.spyOn(Model.prototype, "stream").mockRejectedValueOnce(SERVER_ERROR);

      await expect(response.consume()).rejects.toThrow(RetriesExhausted);
      expect(
        response.retryFailures.map((failure) => failure.exception),
      ).toEqual([CONNECTION_ERROR, SERVER_ERROR]);
    });

    it("propagates non-retryable replacement stream errors", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR]);
      const response = await retryModel("mock/test-model", {
        maxRetries: 2,
      }).stream("Hello");
      const error = new Error("replacement failed");
      vi.spyOn(Model.prototype, "stream").mockRejectedValueOnce(error);

      await expect(response.consume()).rejects.toBe(error);
    });

    it("propagates non-Error replacement stream rejections", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR]);
      const response = await retryModel("mock/test-model", {
        maxRetries: 2,
      }).stream("Hello");
      vi.spyOn(Model.prototype, "stream").mockRejectedValueOnce(
        "replacement rejected",
      );

      await expect(response.consume()).rejects.toBe("replacement rejected");
    });

    it("raises StreamRestarted on retryable error", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR]);
      const model = retryModel("mock/test-model", { maxRetries: 3 });

      const response = await model.stream("Hello");

      await expect(async () => {
        for await (const _chunk of response.chunkStream()) {
          // Should throw on first iteration
        }
      }).rejects.toThrow(StreamRestarted);
    });

    it("StreamRestarted contains failure information", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR]);
      const model = retryModel("mock/test-model", { maxRetries: 3 });

      const response = await model.stream("Hello");

      try {
        for await (const _chunk of response.chunkStream()) {
          // Should throw
        }
        expect.fail("Should have thrown");
      } catch (e) {
        expect(e).toBeInstanceOf(StreamRestarted);
        const restarted = e as StreamRestarted;
        expect(restarted.failure.exception).toBe(CONNECTION_ERROR);
      }
    });

    it("can continue after catching StreamRestarted", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR]);
      const model = retryModel("mock/test-model", { maxRetries: 3 });

      const response = await model.stream("Hello");

      let restartCount = 0;
      let finalText = "";

      while (true) {
        try {
          const chunks: string[] = [];
          for await (const text of response.textStream()) {
            chunks.push(text);
          }
          finalText = chunks.join("");
          break;
        } catch (e) {
          if (e instanceof StreamRestarted) {
            restartCount++;
          } else {
            throw e;
          }
        }
      }

      expect(restartCount).toBe(1);
      expect(finalText).toBe("mock response");
    });

    it("tracks retry failures across restarts", async () => {
      mockProvider.setStreamExceptions([CONNECTION_ERROR, SERVER_ERROR]);
      const model = retryModel("mock/test-model", { maxRetries: 3 });

      const response = await model.stream("Hello");

      let restartCount = 0;
      while (true) {
        try {
          for await (const _text of response.textStream()) {
            // Consume stream
          }
          break;
        } catch (e) {
          if (e instanceof StreamRestarted) {
            restartCount++;
          } else {
            throw e;
          }
        }
      }

      expect(restartCount).toBe(2);
      expect(response.retryFailures).toHaveLength(2);
      expect(response.retryFailures[0]?.exception).toBe(CONNECTION_ERROR);
      expect(response.retryFailures[1]?.exception).toBe(SERVER_ERROR);
    });
  });

  describe("stream retry exhaustion", () => {
    it("throws RetriesExhausted when all retries fail", async () => {
      mockProvider.setStreamExceptions([
        CONNECTION_ERROR,
        CONNECTION_ERROR,
        CONNECTION_ERROR,
      ]);
      const model = retryModel("mock/test-model", { maxRetries: 2 });

      const response = await model.stream("Hello");

      // Exhaust all retries
      await expect(async () => {
        while (true) {
          try {
            for await (const _text of response.textStream()) {
              // Consume stream
            }
            break;
          } catch (e) {
            if (e instanceof StreamRestarted) {
              continue;
            }
            throw e;
          }
        }
      }).rejects.toThrow(RetriesExhausted);
    });
  });

  describe("non-retryable stream errors", () => {
    it("throws non-retryable errors immediately", async () => {
      const nonRetryable = new Error("non-retryable");
      mockProvider.setStreamExceptions([nonRetryable]);
      const model = retryModel("mock/test-model", { maxRetries: 3 });

      const response = await model.stream("Hello");

      await expect(async () => {
        for await (const _chunk of response.chunkStream()) {
          // Should throw
        }
      }).rejects.toBe(nonRetryable);
    });
  });
});

describe("RetryModel contextStream", () => {
  let mockProvider: MockProvider;

  beforeEach(() => {
    vi.clearAllMocks();
    mockProvider = setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("returns ContextRetryStreamResponse", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const ctx = createContext({});

    const response = await model.contextStream(ctx, "Hello");

    expect(response).toBeInstanceOf(ContextRetryStreamResponse);
  });

  it("streams text content", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const ctx = createContext({});

    const response = await model.contextStream(ctx, "Hello");
    const chunks: string[] = [];
    for await (const text of response.textStream()) {
      chunks.push(text);
    }

    expect(chunks.join("")).toBe("mock response");
  });

  it("raises StreamRestarted on retryable error", async () => {
    mockProvider.setStreamExceptions([SERVER_ERROR]);
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const ctx = createContext({});

    const response = await model.contextStream(ctx, "Hello");

    await expect(async () => {
      for await (const _chunk of response.chunkStream()) {
        // Should throw
      }
    }).rejects.toThrow(StreamRestarted);
  });

  it("retries a failure opening a replacement context stream", async () => {
    mockProvider.setStreamExceptions([SERVER_ERROR]);
    const response = await retryModel("mock/test-model", {
      maxRetries: 2,
    }).contextStream(createContext({}), "Hello");
    vi.spyOn(Model.prototype, "contextStream").mockRejectedValueOnce(
      CONNECTION_ERROR,
    );

    await expect(response.consume()).rejects.toThrow(StreamRestarted);
    expect(response.retryFailures.map((failure) => failure.exception)).toEqual([
      SERVER_ERROR,
      CONNECTION_ERROR,
    ]);
    const text: string[] = [];
    for await (const chunk of response.textStream()) text.push(chunk);
    expect(text.join("")).toBe("mock response");
  });

  it("does not reset a context stream after a non-retryable error", async () => {
    const error = new Error("not retryable");
    mockProvider.setStreamExceptions([error]);
    const response = await retryModel("mock/test-model", {
      maxRetries: 2,
    }).contextStream(createContext({}), "Hello");
    await expect(response.consume()).rejects.toBe(error);
    expect(response.retryFailures).toEqual([]);
  });
  it("propagates non-retryable replacement context stream errors", async () => {
    mockProvider.setStreamExceptions([SERVER_ERROR]);
    const response = await retryModel("mock/test-model", {
      maxRetries: 2,
    }).contextStream(createContext({}), "Hello");
    const error = new Error("replacement failed");
    vi.spyOn(Model.prototype, "contextStream").mockRejectedValueOnce(error);

    await expect(response.consume()).rejects.toBe(error);
  });

  it("propagates non-Error replacement context stream rejections", async () => {
    mockProvider.setStreamExceptions([SERVER_ERROR]);
    const response = await retryModel("mock/test-model", {
      maxRetries: 2,
    }).contextStream(createContext({}), "Hello");
    vi.spyOn(Model.prototype, "contextStream").mockRejectedValueOnce(
      "replacement rejected",
    );

    await expect(response.consume()).rejects.toBe("replacement rejected");
  });

  it("can continue after catching StreamRestarted", async () => {
    mockProvider.setStreamExceptions([SERVER_ERROR]);
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const ctx = createContext({});

    const response = await model.contextStream(ctx, "Hello");

    let restartCount = 0;
    while (true) {
      try {
        for await (const _text of response.textStream()) {
          // Consume
        }
        break;
      } catch (e) {
        if (e instanceof StreamRestarted) {
          restartCount++;
        } else {
          throw e;
        }
      }
    }

    expect(restartCount).toBe(1);
  });
});

describe("RetryStreamResponse.executeTools", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("keeps only the successful attempt's calls and history after a restart", async () => {
    async function* chunks(id: string) {
      yield rawStreamEventChunk({ id });
      yield thoughtStart();
      yield thoughtChunk(id);
      yield thoughtEnd();
      yield toolCallStart(id, "lookup");
      yield toolCallChunk(id, "{}");
      yield toolCallEnd(id);
      if (id === "partial") throw CONNECTION_ERROR;
      yield rawMessageChunk({ id });
      yield usageDeltaChunk({ outputTokens: 13 });
    }

    const lookup = defineTool({
      name: "lookup",
      description: "Look up the result",
      tool: () => "found",
      __schema: {
        type: "object",
        properties: {},
        required: [],
        additionalProperties: false,
      },
    });
    const attempt = (id: string) =>
      new StreamResponse({
        providerId: "mock",
        modelId: `mock/${id}`,
        providerModelName: id,
        inputMessages: [user("Hello")],
        tools: [lookup],
        chunkIterator: chunks(id),
      });
    vi.spyOn(Model.prototype, "stream")
      .mockResolvedValueOnce(attempt("partial"))
      .mockResolvedValueOnce(attempt("fallback"));
    const response = await retryModel("mock/partial", {
      maxRetries: 0,
      fallbackModels: ["mock/fallback"],
    }).stream("Hello", { tools: [lookup] });

    const chunksSoFar = response.chunkStream();
    for await (const chunk of chunksSoFar) {
      if (chunk.type === "tool_call_end_chunk") break;
    }
    expect(response.toolCalls.map((call) => call.id)).toEqual(["partial"]);
    await expect(response.consume()).rejects.toThrow(StreamRestarted);
    expect(response.toolCalls).toEqual([]);
    expect(response.chunks).toEqual([]);
    expect(response.thought()).toBe("");
    await response.consume();
    expect(response.consumed).toBe(true);
    expect(response.modelId).toBe("mock/fallback");
    expect(response.thought()).toBe("fallback");
    expect(response.usage?.outputTokens).toBe(13);
    expect(response.raw).toEqual([{ id: "fallback" }]);
    expect(response.messages.at(-1)).toMatchObject({
      providerModelName: "fallback",
      rawMessage: { id: "fallback" },
      content: [
        expect.objectContaining({ type: "thought" }),
        ...response.toolCalls,
      ],
    });
    const execute = vi.spyOn(response.toolkit, "execute");
    expect(await response.executeTools()).toMatchObject([
      { id: "fallback", result: "found" },
    ]);
    expect(execute).toHaveBeenCalledExactlyOnceWith({
      type: "tool_call",
      id: "fallback",
      name: "lookup",
      args: "{}",
    });
  });

  it("returns empty array when no tools", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const response = await model.stream("Hello");

    // Consume stream first
    for await (const _text of response.textStream()) {
      // consume
    }

    const result = await response.executeTools();

    expect(result).toEqual([]);
  });
});

describe("RetryStreamResponse.model", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("returns RetryModel with same config", async () => {
    const model = retryModel("mock/test-model", {
      maxRetries: 6,
      initialDelay: 1.5,
    });
    const response = await model.stream("Hello");

    const responseModel = await response.model;

    expect(responseModel).toBeInstanceOf(RetryModel);
    expect(responseModel.retryConfig.maxRetries).toBe(6);
    expect(responseModel.retryConfig.initialDelay).toBe(1.5);

    // Consume stream
    for await (const _text of response.textStream()) {
      // consume
    }
  });

  it("exposes retryConfig via getter", async () => {
    const model = retryModel("mock/test-model", {
      maxRetries: 8,
      initialDelay: 2.5,
    });
    const response = await model.stream("Hello");

    expect(response.retryConfig.maxRetries).toBe(8);
    expect(response.retryConfig.initialDelay).toBe(2.5);

    // Consume stream
    for await (const _text of response.textStream()) {
      // consume
    }
  });
});

describe("RetryStreamResponse.resume", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("resumes stream via response method", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const response = await model.stream("Hello");

    // Consume first stream
    for await (const _text of response.textStream()) {
      // consume
    }

    const followUp = await response.resume("Follow up");

    expect(followUp).toBeInstanceOf(RetryStreamResponse);
    // Consume follow-up stream
    for await (const _text of followUp.textStream()) {
      // consume
    }
  });
});

describe("RetryModel stream resume methods", () => {
  let mockProvider: MockProvider;

  beforeEach(() => {
    vi.clearAllMocks();
    mockProvider = setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("resumeStream returns RetryStreamResponse", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const initialResponse = await model.call("Hello");

    const followUp = await model.resumeStream(initialResponse, "Follow up");

    expect(followUp).toBeInstanceOf(RetryStreamResponse);
    // Consume stream
    for await (const _text of followUp.textStream()) {
      // consume
    }
  });

  it("resumeStream handles retry errors", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const initialResponse = await model.call("Hello");
    mockProvider.setStreamExceptions([SERVER_ERROR]);

    const followUp = await model.resumeStream(initialResponse, "Follow up");

    let restartCount = 0;
    while (true) {
      try {
        for await (const _text of followUp.textStream()) {
          // consume
        }
        break;
      } catch (e) {
        if (e instanceof StreamRestarted) {
          restartCount++;
        } else {
          throw e;
        }
      }
    }

    expect(restartCount).toBe(1);
  });
});

describe("ContextRetryStreamResponse.resume", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("resumes stream via response method", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const ctx = createContext({});

    const initialResponse = await model.contextStream(ctx, "Hello");
    // Consume first stream
    for await (const _text of initialResponse.textStream()) {
      // consume
    }

    const followUp = await initialResponse.resume(ctx, "Follow up");

    expect(followUp).toBeInstanceOf(ContextRetryStreamResponse);
    // Consume follow-up stream
    for await (const _text of followUp.textStream()) {
      // consume
    }
  });

  it("exposes retryConfig via getter", async () => {
    const model = retryModel("mock/test-model", {
      maxRetries: 5,
      initialDelay: 2.0,
    });
    const ctx = createContext({});
    const response = await model.contextStream(ctx, "Hello");

    expect(response.retryConfig.maxRetries).toBe(5);
    expect(response.retryConfig.initialDelay).toBe(2.0);

    // Consume stream
    for await (const _text of response.textStream()) {
      // consume
    }
  });
});

describe("ContextRetryStreamResponse retry exhaustion", () => {
  let mockProvider: MockProvider;

  beforeEach(() => {
    vi.clearAllMocks();
    mockProvider = setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("throws RetriesExhausted when all context stream retries fail", async () => {
    mockProvider.setStreamExceptions([
      SERVER_ERROR,
      SERVER_ERROR,
      SERVER_ERROR,
    ]);
    const model = retryModel("mock/test-model", { maxRetries: 2 });
    const ctx = createContext({});

    const response = await model.contextStream(ctx, "Hello");

    // Exhaust all retries
    await expect(async () => {
      while (true) {
        try {
          for await (const _text of response.textStream()) {
            // Consume stream
          }
          break;
        } catch (e) {
          if (e instanceof StreamRestarted) {
            continue;
          }
          throw e;
        }
      }
    }).rejects.toThrow(RetriesExhausted);
  });
});

describe("ContextRetryStreamResponse.executeTools", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupMockProvider();
  });

  afterEach(() => {
    teardownMockProvider();
  });

  it("executes a context tool from the consumed stream", async () => {
    const ctx = createContext({ user: "Ada" });
    const who = defineContextTool<Record<string, never>, { user: string }>({
      name: "who",
      description: "Current user",
      tool: (context) => context.deps.user,
      __schema: {
        type: "object",
        properties: {},
        required: [],
        additionalProperties: false,
      },
    });
    async function* chunks() {
      yield toolCallStart("call-1", "who");
      yield toolCallChunk("call-1", "{}");
      yield toolCallEnd("call-1");
    }
    const stream = new ContextStreamResponse({
      providerId: "mock",
      modelId: "mock/test-model",
      providerModelName: "test-model",
      inputMessages: [user("Hello")],
      tools: [who],
      chunkIterator: chunks(),
    });
    vi.spyOn(Model.prototype, "contextStream").mockResolvedValueOnce(stream);
    const response = await retryModel("mock/test-model").contextStream(
      ctx,
      "Hello",
      { tools: [who] },
    );
    await response.consume();
    expect(response.content).toEqual(stream.content);
    expect(response.thought()).toBe("");
    expect(await response.executeTools(ctx)).toMatchObject([
      { id: "call-1", result: "Ada" },
    ]);
  });

  it("executeTools returns empty array when no tools", async () => {
    const model = retryModel("mock/test-model", { maxRetries: 3 });
    const ctx = createContext({});
    const response = await model.contextStream(ctx, "Hello");

    // Consume stream first
    for await (const _text of response.textStream()) {
      // consume
    }

    const result = await response.executeTools(ctx);

    expect(result).toEqual([]);
  });
});
