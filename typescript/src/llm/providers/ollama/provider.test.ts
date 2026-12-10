/**
 * Tests for OllamaProvider.
 */

import type { ChatCompletion } from "openai/resources/chat/completions";

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

import { createContext } from "@/llm/context";
import { user } from "@/llm/messages";

import { OllamaProvider } from "./provider";

describe("OllamaProvider", () => {
  const originalApiKey = process.env.OLLAMA_API_KEY;
  const originalBaseUrl = process.env.OLLAMA_BASE_URL;

  beforeEach(() => {
    delete process.env.OLLAMA_API_KEY;
    delete process.env.OLLAMA_BASE_URL;
  });

  afterEach(() => {
    if (originalApiKey === undefined) {
      delete process.env.OLLAMA_API_KEY;
    } else {
      process.env.OLLAMA_API_KEY = originalApiKey;
    }
    if (originalBaseUrl === undefined) {
      delete process.env.OLLAMA_BASE_URL;
    } else {
      process.env.OLLAMA_BASE_URL = originalBaseUrl;
    }
  });

  it("initializes with correct id", () => {
    const provider = new OllamaProvider();
    expect(provider.id).toBe("ollama");
  });

  it('uses default "ollama" api_key', () => {
    const provider = new OllamaProvider();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).client.apiKey).toBe("ollama");
  });

  it("uses OLLAMA_API_KEY from environment", () => {
    process.env.OLLAMA_API_KEY = "env-test-key";
    const provider = new OllamaProvider();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).client.apiKey).toBe("env-test-key");
  });

  it("uses custom api_key from init", () => {
    const provider = new OllamaProvider({ apiKey: "custom-key" });
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).client.apiKey).toBe("custom-key");
  });

  it("uses default base_url", () => {
    const provider = new OllamaProvider();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).client.baseURL).toBe("http://localhost:11434/v1/");
  });

  it("uses OLLAMA_BASE_URL from environment", () => {
    process.env.OLLAMA_BASE_URL = "http://remote-ollama:11434/v1/";
    const provider = new OllamaProvider();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).client.baseURL).toBe(
      "http://remote-ollama:11434/v1/",
    );
  });

  it("uses custom base_url from init", () => {
    const provider = new OllamaProvider({
      baseURL: "http://custom.ollama.local:11434/v1/",
    });
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).client.baseURL).toBe(
      "http://custom.ollama.local:11434/v1/",
    );
  });

  it("strips ollama/ prefix from model_id", () => {
    const provider = new OllamaProvider();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-call, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).modelName("ollama/gemma3:4b")).toBe("gemma3:4b");
    // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-call, @typescript-eslint/no-unsafe-member-access
    expect((provider as any).modelName("gemma3:4b")).toBe("gemma3:4b");
  });

  it("sets ollama providerId, modelId, and providerModelName on call and preserves rawMessage round-trip", async () => {
    const provider = new OllamaProvider();
    const mockCompletion: ChatCompletion = {
      id: "chatcmpl-ollama-1",
      object: "chat.completion",
      created: 1677652288,
      model: "qwen3:8b",
      choices: [
        {
          index: 0,
          message: {
            role: "assistant",
            content: "Hello from Ollama!",
            refusal: null,
            // Extra field to verify rawMessage round-trip reuse
            ...({ reasoning: "internal thought" } as Record<string, unknown>),
          },
          finish_reason: "stop",
          logprobs: null,
        },
      ],
      usage: {
        prompt_tokens: 5,
        completion_tokens: 4,
        total_tokens: 9,
      },
    };

    const createSpy = vi
      .spyOn(
        // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
        (provider as any).client.chat.completions,
        "create",
      )
      .mockResolvedValue(mockCompletion);

    const response = await provider.call({
      modelId: "ollama/qwen3:8b",
      messages: [user("Hi")],
    });

    const assistantMessage = response.messages.at(-1);
    expect(assistantMessage?.role).toBe("assistant");
    if (assistantMessage?.role === "assistant") {
      expect(assistantMessage.providerId).toBe("ollama");
      expect(assistantMessage.modelId).toBe("ollama/qwen3:8b");
      expect(assistantMessage.providerModelName).toBe("qwen3:8b");
    }

    // Second turn: verify rawMessage is reused on round-trip
    await provider.call({
      modelId: "ollama/qwen3:8b",
      messages: [...response.messages, user("Follow up")],
    });

    const secondCallArgs = createSpy.mock.calls[1]?.[0] as {
      messages: Array<Record<string, unknown>>;
    };
    expect(secondCallArgs.messages[1]).toEqual(
      expect.objectContaining({
        role: "assistant",
        content: "Hello from Ollama!",
        reasoning: "internal thought",
      }),
    );
  });

  it("sets ollama providerId, modelId, and providerModelName on contextCall", async () => {
    const provider = new OllamaProvider();
    const mockCompletion: ChatCompletion = {
      id: "chatcmpl-ollama-2",
      object: "chat.completion",
      created: 1677652288,
      model: "qwen3:8b",
      choices: [
        {
          index: 0,
          message: {
            role: "assistant",
            content: "Hello with context!",
            refusal: null,
          },
          finish_reason: "stop",
          logprobs: null,
        },
      ],
      usage: {
        prompt_tokens: 5,
        completion_tokens: 4,
        total_tokens: 9,
      },
    };

    vi.spyOn(
      // eslint-disable-next-line @typescript-eslint/no-explicit-any, @typescript-eslint/no-unsafe-member-access
      (provider as any).client.chat.completions,
      "create",
    ).mockResolvedValue(mockCompletion);

    const ctx = createContext({ userId: "test" });
    const response = await provider.contextCall({
      ctx,
      modelId: "ollama/qwen3:8b",
      messages: [user("Hi")],
    });

    const assistantMessage = response.messages.at(-1);
    expect(assistantMessage?.role).toBe("assistant");
    if (assistantMessage?.role === "assistant") {
      expect(assistantMessage.providerId).toBe("ollama");
      expect(assistantMessage.modelId).toBe("ollama/qwen3:8b");
      expect(assistantMessage.providerModelName).toBe("qwen3:8b");
    }
  });
});
