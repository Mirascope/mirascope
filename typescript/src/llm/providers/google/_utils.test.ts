import {
  FinishReason as GoogleFinishReason,
  GenerateContentResponse,
} from "@google/genai";
import { describe, it, expect } from "vitest";
/**
 * Unit tests for Google provider utilities.
 *
 * Note: Most encoding/decoding tests are covered by e2e tests in tests/e2e/.
 * These tests focus on error mapping and thinking config encoding.
 */

import type { AssistantMessage } from "@/llm/messages";
import type { ToolSchema } from "@/llm/tools/tool-schema";

import { Document, Image } from "@/llm/content";
import {
  AuthenticationError,
  PermissionError,
  NotFoundError,
  RateLimitError,
  BadRequestError,
  ServerError,
  APIError,
  FeatureNotSupportedError,
} from "@/llm/exceptions";
import { defineFormat } from "@/llm/formatting";
import { user } from "@/llm/messages";
import { FinishReason } from "@/llm/responses/finish-reason";
import { WebSearchTool } from "@/llm/tools";

import {
  mapGoogleErrorByStatus,
  computeGoogleThinkingConfig,
  buildRequestParams,
  decodeResponse,
  encodeMessages,
  encodeToolSchema,
} from "./_utils";

it("preserves recursive tool definitions in Google's JSON Schema", () => {
  const tool: ToolSchema = {
    name: "count_nodes",
    description: "Count tree nodes",
    parameters: {
      type: "object",
      properties: { root: { $ref: "#/$defs/Node" } },
      required: ["root"],
      additionalProperties: false,
      $defs: {
        Node: {
          type: "object",
          properties: {
            name: { type: "string" },
            children: { type: "array", items: { $ref: "#/$defs/Node" } },
          },
          required: ["name"],
        },
      },
    },
  };

  expect(encodeToolSchema(tool).parametersJsonSchema).toEqual(tool.parameters);
});

it("keeps the existing Google schema for tools without definitions", () => {
  const tool: ToolSchema = {
    name: "lookup",
    description: "Look up a record",
    parameters: {
      type: "object",
      properties: { id: { type: "string" } },
      required: ["id"],
      additionalProperties: false,
    },
  };

  expect(encodeToolSchema(tool).parametersJsonSchema).toEqual({
    type: "object",
    properties: tool.parameters.properties,
    required: tool.parameters.required,
  });
});

it("preserves nonrecursive definitions as well", () => {
  const tool: ToolSchema = {
    name: "lookup",
    description: "Look up a record",
    parameters: {
      type: "object",
      properties: { record: { $ref: "#/$defs/Record" } },
      required: ["record"],
      additionalProperties: false,
      $defs: {
        Record: { type: "object", properties: { id: { type: "string" } } },
      },
    },
  };

  expect(encodeToolSchema(tool).parametersJsonSchema).toEqual(tool.parameters);
});

it.each([
  GoogleFinishReason.IMAGE_SAFETY,
  GoogleFinishReason.IMAGE_PROHIBITED_CONTENT,
  GoogleFinishReason.IMAGE_RECITATION,
])("maps Google image refusal %s", (finishReason) => {
  const response = Object.assign(new GenerateContentResponse(), {
    candidates: [{ content: { role: "model", parts: [] }, finishReason }],
  });
  expect(
    decodeResponse(response, "google/gemini-3.8-flash", false).finishReason,
  ).toBe(FinishReason.REFUSAL);
});

it("marks a blocked prompt without candidates as a refusal", () => {
  const response = Object.assign(new GenerateContentResponse(), {
    promptFeedback: { blockReason: "PROHIBITED_CONTENT" },
  });
  expect(
    decodeResponse(response, "google/gemini-3.8-flash", false).finishReason,
  ).toBe(FinishReason.REFUSAL);
});

it("leaves the finish reason unset when there is no candidate or block", () => {
  const response = new GenerateContentResponse();
  expect(
    decodeResponse(response, "google/gemini-3.8-flash", false).finishReason,
  ).toBeNull();
});

describe("mapGoogleErrorByStatus", () => {
  it("maps 401 to AuthenticationError", () => {
    expect(mapGoogleErrorByStatus(401)).toBe(AuthenticationError);
  });

  it("maps 403 to PermissionError", () => {
    expect(mapGoogleErrorByStatus(403)).toBe(PermissionError);
  });

  it("maps 404 to NotFoundError", () => {
    expect(mapGoogleErrorByStatus(404)).toBe(NotFoundError);
  });

  it("maps 429 to RateLimitError", () => {
    expect(mapGoogleErrorByStatus(429)).toBe(RateLimitError);
  });

  it("maps 400 to BadRequestError", () => {
    expect(mapGoogleErrorByStatus(400)).toBe(BadRequestError);
  });

  it("maps 422 to BadRequestError", () => {
    expect(mapGoogleErrorByStatus(422)).toBe(BadRequestError);
  });

  it("maps 5xx to ServerError", () => {
    expect(mapGoogleErrorByStatus(500)).toBe(ServerError);
    expect(mapGoogleErrorByStatus(502)).toBe(ServerError);
    expect(mapGoogleErrorByStatus(503)).toBe(ServerError);
  });

  it("maps unknown status codes to APIError", () => {
    expect(mapGoogleErrorByStatus(418)).toBe(APIError);
    expect(mapGoogleErrorByStatus(499)).toBe(APIError);
  });
});

describe("computeGoogleThinkingConfig", () => {
  describe("Gemini 2.5 models (budget-based)", () => {
    const modelId = "google/gemini-2.5-flash";

    it("returns dynamic budget (-1) for default level", () => {
      const config = computeGoogleThinkingConfig(
        { level: "default" },
        8192,
        modelId,
      );
      expect(config.thinkingBudget).toBe(-1);
    });

    it("returns 0 budget for none level", () => {
      const config = computeGoogleThinkingConfig(
        { level: "none" },
        8192,
        modelId,
      );
      expect(config.thinkingBudget).toBe(0);
    });

    it("computes budget based on multiplier for medium level", () => {
      // medium has multiplier 0.4
      const config = computeGoogleThinkingConfig(
        { level: "medium" },
        10000,
        modelId,
      );
      expect(config.thinkingBudget).toBe(4000);
    });

    it("sets includeThoughts when specified", () => {
      const config = computeGoogleThinkingConfig(
        { level: "medium", includeThoughts: true },
        8192,
        modelId,
      );
      expect(config.includeThoughts).toBe(true);
    });
  });

  describe("Gemini 3 Flash models (level-based)", () => {
    const modelId = "google/gemini-3-flash";

    it("returns MINIMAL for minimal level", () => {
      const config = computeGoogleThinkingConfig(
        { level: "minimal" },
        8192,
        modelId,
      );
      expect(config.thinkingLevel).toBe("MINIMAL");
    });

    it("returns MEDIUM for medium level", () => {
      const config = computeGoogleThinkingConfig(
        { level: "medium" },
        8192,
        modelId,
      );
      expect(config.thinkingLevel).toBe("MEDIUM");
    });
  });

  describe("Gemini 3 Pro models (level-based, LOW/HIGH only)", () => {
    const modelId = "google/gemini-3-pro";

    it("returns LOW for low level", () => {
      const config = computeGoogleThinkingConfig(
        { level: "low" },
        8192,
        modelId,
      );
      expect(config.thinkingLevel).toBe("LOW");
    });

    it("returns HIGH for high level", () => {
      const config = computeGoogleThinkingConfig(
        { level: "high" },
        8192,
        modelId,
      );
      expect(config.thinkingLevel).toBe("HIGH");
    });
  });
});

describe("buildRequestParams thinking config", () => {
  it("sets thinkingConfig when thinking is specified", () => {
    const messages = [user("Hello")];

    const params = buildRequestParams(
      "google/gemini-2.5-flash",
      messages,
      undefined,
      undefined,
      {
        thinking: { level: "medium" },
        maxTokens: 10000,
      },
    );

    expect(params.config?.thinkingConfig).toEqual({
      thinkingBudget: 4000, // medium = 0.4 multiplier
    });
  });
});

describe("image encoding", () => {
  it("throws FeatureNotSupportedError for URL image source", () => {
    const urlImage = Image.fromUrl("https://example.com/image.png");
    const messages = [user(["Check this image", urlImage])];

    expect(() =>
      buildRequestParams(
        "google/gemini-2.5-flash",
        messages,
        undefined,
        undefined,
        {},
      ),
    ).toThrow(FeatureNotSupportedError);
  });
});

describe("document encoding", () => {
  it("encodes base64 document source as inlineData", () => {
    const doc: Document = {
      type: "document",
      source: {
        type: "base64_document_source",
        data: "JVBERi0xLjQ=",
        mediaType: "application/pdf",
      },
    };
    const messages = [user(["Read this", doc])];

    const params = buildRequestParams(
      "google/gemini-2.5-flash",
      messages,
      undefined,
      undefined,
      {},
    );

    const contents = params.contents as Array<{ parts?: unknown[] }>;
    const parts = contents[0]?.parts;
    expect(parts).toHaveLength(2);
    expect(parts?.[1]).toEqual({
      inlineData: {
        data: "JVBERi0xLjQ=",
        mimeType: "application/pdf",
      },
    });
  });

  it("encodes text document source as base64 inlineData", () => {
    const doc: Document = {
      type: "document",
      source: {
        type: "text_document_source",
        data: "Hello, world!",
        mediaType: "text/plain",
      },
    };
    const messages = [user(["Read this", doc])];

    const params = buildRequestParams(
      "google/gemini-2.5-flash",
      messages,
      undefined,
      undefined,
      {},
    );

    const contents = params.contents as Array<{ parts?: unknown[] }>;
    const parts = contents[0]?.parts;
    expect(parts).toHaveLength(2);
    expect(parts?.[1]).toEqual({
      inlineData: {
        data: btoa("Hello, world!"),
        mimeType: "text/plain",
      },
    });
  });

  it("encodes Latin-1 text document source as UTF-8 base64 inlineData", () => {
    const text = "Café résumé";
    const doc: Document = {
      type: "document",
      source: {
        type: "text_document_source",
        data: text,
        mediaType: "text/plain",
      },
    };
    const messages = [user(["Read this", doc])];

    const params = buildRequestParams(
      "google/gemini-2.5-flash",
      messages,
      undefined,
      undefined,
      {},
    );

    const contents = params.contents as Array<{ parts?: unknown[] }>;
    const parts = contents[0]?.parts;
    expect(parts).toHaveLength(2);
    expect(parts?.[1]).toEqual({
      inlineData: {
        data: Buffer.from(text, "utf-8").toString("base64"),
        mimeType: "text/plain",
      },
    });
  });

  it("encodes non-Latin1 Unicode text document source as UTF-8 base64 inlineData", () => {
    const text = "Hello 日本語 🚀";
    const doc: Document = {
      type: "document",
      source: {
        type: "text_document_source",
        data: text,
        mediaType: "text/plain",
      },
    };
    const messages = [user(["Read this", doc])];

    const params = buildRequestParams(
      "google/gemini-2.5-flash",
      messages,
      undefined,
      undefined,
      {},
    );

    const contents = params.contents as Array<{ parts?: unknown[] }>;
    const parts = contents[0]?.parts;
    expect(parts).toHaveLength(2);
    expect(parts?.[1]).toEqual({
      inlineData: {
        data: Buffer.from(text, "utf-8").toString("base64"),
        mimeType: "text/plain",
      },
    });
  });

  it("throws FeatureNotSupportedError for URL document source", () => {
    const doc = Document.fromUrl("https://example.com/doc.pdf");
    const messages = [user(["Read this", doc])];

    expect(() =>
      buildRequestParams(
        "google/gemini-2.5-flash",
        messages,
        undefined,
        undefined,
        {},
      ),
    ).toThrow(FeatureNotSupportedError);
  });
});

describe("raw message round-tripping", () => {
  // Mock response for testing
  const mockGoogleResponse = {
    candidates: [
      {
        content: {
          role: "model",
          parts: [{ text: "Hello!" }],
        },
        finishReason: "STOP",
      },
    ],
    usageMetadata: {
      promptTokenCount: 10,
      candidatesTokenCount: 5,
      totalTokenCount: 15,
    },
    modelVersion: "gemini-2.5-flash",
  } as unknown as GenerateContentResponse;

  it("decodeResponse stores serialized content in rawMessage", () => {
    const { assistantMessage } = decodeResponse(
      mockGoogleResponse,
      "google/gemini-2.5-flash",
    );

    // rawMessage should be an object with role and parts
    expect(typeof assistantMessage.rawMessage).toBe("object");

    const rawMessage = assistantMessage.rawMessage as unknown as {
      role: string;
      parts: Array<Record<string, unknown>>;
    };
    expect(rawMessage.role).toBe("model");
    expect(Array.isArray(rawMessage.parts)).toBe(true);
    expect(rawMessage.parts[0]).toHaveProperty("text", "Hello!");
  });

  it("decodeResponse sets providerModelName from modelName", () => {
    const { assistantMessage } = decodeResponse(
      mockGoogleResponse,
      "google/gemini-2.5-flash",
    );

    // Should be the base model name (without provider prefix)
    expect(assistantMessage.providerModelName).toBe("gemini-2.5-flash");
  });

  it("encodeMessages reuses rawMessage for matching assistant messages", () => {
    // Create an assistant message that would have come from decodeResponse
    const assistantMsg: AssistantMessage = {
      role: "assistant",
      content: [{ type: "text", text: "Hello!" }],
      name: null,
      providerId: "google",
      modelId: "google/gemini-2.5-flash",
      providerModelName: "gemini-2.5-flash",
      rawMessage: {
        role: "model",
        parts: [{ text: "Hello!" }],
      } as unknown as AssistantMessage["rawMessage"],
    };

    const messages = [user("Hi"), assistantMsg, user("How are you?")];
    const { contents } = encodeMessages(messages, "google/gemini-2.5-flash");

    // Should have: user message, raw assistant message, user message
    expect(contents).toHaveLength(3);

    // First is user message
    expect(contents[0]).toEqual({
      role: "user",
      parts: [{ text: "Hi" }],
    });

    // Second should be the raw message reused directly
    expect(contents[1]).toHaveProperty("role", "model");
    expect(contents[1]).toHaveProperty("parts");
    expect((contents[1] as { parts: unknown[] }).parts[0]).toHaveProperty(
      "text",
      "Hello!",
    );

    // Third is user message
    expect(contents[2]).toEqual({
      role: "user",
      parts: [{ text: "How are you?" }],
    });
  });

  it("encodeMessages does NOT reuse rawMessage for different provider", () => {
    // Create an assistant message from a different provider
    const assistantMsg: AssistantMessage = {
      role: "assistant",
      content: [{ type: "text", text: "Hello!" }],
      name: null,
      providerId: "anthropic", // Different provider
      modelId: "anthropic/claude-haiku-4-5",
      providerModelName: "claude-haiku-4-5",
      rawMessage: {
        role: "assistant",
        content: [{ type: "text", text: "Hello!" }],
      } as unknown as AssistantMessage["rawMessage"],
    };

    const messages = [user("Hi"), assistantMsg];
    const { contents } = encodeMessages(messages, "google/gemini-2.5-flash");

    // Should encode from content, not raw message
    expect(contents).toHaveLength(2);
    expect(contents[1]).toEqual({
      role: "model",
      parts: [{ text: "Hello!" }],
    });
  });

  it("encodeMessages does NOT reuse rawMessage for different model", () => {
    // Create an assistant message from a different model
    const assistantMsg: AssistantMessage = {
      role: "assistant",
      content: [{ type: "text", text: "Hello!" }],
      name: null,
      providerId: "google",
      modelId: "google/gemini-2.5-pro", // Different model
      providerModelName: "gemini-2.5-pro",
      rawMessage: {
        role: "model",
        parts: [{ text: "Hello!" }],
      } as unknown as AssistantMessage["rawMessage"],
    };

    const messages = [user("Hi"), assistantMsg];
    // Request is for flash, but message is from pro
    const { contents } = encodeMessages(messages, "google/gemini-2.5-flash");

    // Should encode from content, not raw message
    expect(contents).toHaveLength(2);
    expect(contents[1]).toEqual({
      role: "model",
      parts: [{ text: "Hello!" }],
    });
  });

  it("encodeMessages sends a thought signature on rebuilt tool calls", () => {
    // A tool call from another provider (or a saved history) has no Gemini
    // thought signature, which Gemini rejects with a 400.
    const assistantMsg: AssistantMessage = {
      role: "assistant",
      content: [
        {
          type: "tool_call",
          id: "call_1",
          name: "get_weather",
          args: '{"city": "Paris"}',
        },
      ],
      name: null,
      providerId: "openai",
      modelId: "openai/gpt-4o-mini",
      providerModelName: "gpt-4o-mini",
      rawMessage: null,
    };

    const messages = [user("What's the weather in Paris?"), assistantMsg];
    const { contents } = encodeMessages(messages, "google/gemini-2.5-flash");

    expect(contents[1]).toEqual({
      role: "model",
      parts: [
        {
          functionCall: {
            id: "call_1",
            name: "get_weather",
            args: { city: "Paris" },
          },
          thoughtSignature: "c2tpcF90aG91Z2h0X3NpZ25hdHVyZV92YWxpZGF0b3I=",
        },
      ],
    });
  });

  it("encodeMessages reuses rawMessage without structure validation", () => {
    // Create an assistant message with non-standard rawMessage
    const assistantMsg: AssistantMessage = {
      role: "assistant",
      content: [{ type: "text", text: "Hello!" }],
      name: null,
      providerId: "google",
      modelId: "google/gemini-2.5-flash",
      providerModelName: "gemini-2.5-flash",
      rawMessage: {
        // Even without proper 'role' and 'parts' structure
        text: "Hello!",
      } as unknown as AssistantMessage["rawMessage"],
    };

    const messages = [user("Hi"), assistantMsg];
    const { contents } = encodeMessages(messages, "google/gemini-2.5-flash");

    // rawMessage IS reused
    expect(contents).toHaveLength(2);
    expect(contents[1]).toEqual({ text: "Hello!" });
  });
});

describe("decodeResponse usage", () => {
  const response = (usageMetadata: Record<string, number>) =>
    ({
      candidates: [
        {
          content: { role: "model", parts: [{ text: "answer" }] },
          finishReason: "STOP",
        },
      ],
      usageMetadata,
    }) as unknown as GenerateContentResponse;

  it("counts tool-use prompt tokens as input tokens", () => {
    const { usage } = decodeResponse(
      response({
        promptTokenCount: 100,
        toolUsePromptTokenCount: 40,
        candidatesTokenCount: 5,
        totalTokenCount: 145,
      }),
      "google/gemini-2.5-flash",
      false,
    );

    expect(usage?.inputTokens).toBe(140);
    expect(usage?.outputTokens).toBe(5);
  });

  it("leaves the input tokens alone without tool-use prompt tokens", () => {
    const { usage } = decodeResponse(
      response({ promptTokenCount: 100, candidatesTokenCount: 5 }),
      "google/gemini-2.5-flash",
      false,
    );

    expect(usage?.inputTokens).toBe(100);
  });
});

it.each([
  GoogleFinishReason.SAFETY,
  GoogleFinishReason.RECITATION,
  GoogleFinishReason.BLOCKLIST,
  GoogleFinishReason.PROHIBITED_CONTENT,
  GoogleFinishReason.SPII,
])("handles %s refusals and hidden thoughts", (finishReason) => {
  const response = new GenerateContentResponse();
  response.candidates = [
    {
      finishReason,
      content: { role: undefined, parts: [{ thought: true, text: "hidden" }] },
    },
  ];
  const result = decodeResponse(response, "google/gemini-2.5-flash", false);
  expect(result.finishReason).toBe(FinishReason.REFUSAL);
  expect(result.assistantMessage.content).toEqual([]);
  expect(result.assistantMessage.rawMessage).not.toHaveProperty("role");
});

it("sends recursive strict output as an independent JSON Schema", () => {
  const format = defineFormat({
    mode: "strict",
    __schema: {
      type: "object",
      properties: { children: { type: "array", items: { $ref: "#" } } },
      required: ["children"],
      additionalProperties: false,
    },
  });
  const params = buildRequestParams(
    "google/gemini-2.5-flash",
    [user("tree")],
    undefined,
    format,
  );
  expect(params.config?.responseMimeType).toBe("application/json");
  expect(params.config?.responseJsonSchema).toEqual(format.schema);
  expect(params.config?.responseJsonSchema).not.toBe(format.schema);
  expect(() =>
    buildRequestParams(
      "google/gemini-2.5-flash",
      [user("tree")],
      [new WebSearchTool()],
      format,
    ),
  ).toThrow(FeatureNotSupportedError);
});
