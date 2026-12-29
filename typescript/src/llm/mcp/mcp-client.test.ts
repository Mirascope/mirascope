/**
 * Tests for MCPClient functionality.
 */

import { describe, expect, it, vi } from "vitest";

import type { ToolCall } from "@/llm/content/tool-call";

import { ToolExecutionError } from "@/llm/exceptions";
import { TOOL_TYPE } from "@/llm/tools/tools";

import type {
  MCPClientSession,
  MCPTool,
  MCPContentBlock,
  MCPCallToolResult,
} from "./types";

import { MCPClient, serializeMCPContent } from "./mcp-client";

// Helper to create a mock MCP session
function createMockSession(
  tools: MCPTool[] = [],
  callToolResult?: MCPCallToolResult,
): MCPClientSession {
  return {
    initialize: vi.fn().mockResolvedValue(undefined),
    listTools: vi.fn().mockResolvedValue({ tools }),
    callTool: vi
      .fn()
      .mockResolvedValue(
        callToolResult ?? { content: [{ type: "text", text: "result" }] },
      ),
  };
}

// Helper to create a mock ToolCall
function createToolCall(name: string, args: Record<string, unknown>): ToolCall {
  return {
    type: "tool_call",
    id: "test-id",
    name,
    args: JSON.stringify(args),
  };
}

describe("serializeMCPContent", () => {
  it("serializes content blocks with all fields", () => {
    const content: MCPContentBlock[] = [
      {
        type: "text",
        text: "Hello",
        data: "base64data",
        mimeType: "text/plain",
        annotations: { key: "value" },
        meta: { info: "data" },
      },
    ];

    const result = serializeMCPContent(content);

    expect(result).toEqual([
      {
        type: "text",
        text: "Hello",
        data: "base64data",
        mimeType: "text/plain",
        annotations: { key: "value" },
        meta: { info: "data" },
      },
    ]);
  });

  it("serializes content blocks with missing optional fields as null", () => {
    const content: MCPContentBlock[] = [{ type: "text" }];

    const result = serializeMCPContent(content);

    expect(result).toEqual([
      {
        type: "text",
        text: null,
        data: null,
        mimeType: null,
        annotations: null,
        meta: null,
      },
    ]);
  });

  it("serializes multiple content blocks", () => {
    const content: MCPContentBlock[] = [
      { type: "text", text: "First" },
      { type: "image", data: "imagedata", mimeType: "image/png" },
    ];

    const result = serializeMCPContent(content);

    expect(result).toHaveLength(2);
    expect(result[0]?.type).toBe("text");
    expect(result[1]?.type).toBe("image");
  });
});

describe("MCPClient", () => {
  describe("constructor and session property", () => {
    it("stores and exposes the session", () => {
      const session = createMockSession();
      const client = new MCPClient(session);

      expect(client.session).toBe(session);
    });
  });

  describe("listTools", () => {
    it("collects every page, including one reached by an empty cursor", async () => {
      const session = createMockSession();
      vi.mocked(session.listTools)
        .mockResolvedValueOnce({
          tools: [{ name: "first", inputSchema: { type: "object" } }],
          nextCursor: "",
        })
        .mockResolvedValueOnce({
          tools: [{ name: "second", inputSchema: { type: "object" } }],
        });

      const tools = await new MCPClient(session).listTools();

      expect(tools.map((tool) => tool.name)).toEqual(["first", "second"]);
      expect(session.listTools).toHaveBeenNthCalledWith(1, undefined);
      expect(session.listTools).toHaveBeenNthCalledWith(2, { cursor: "" });
    });

    it("rejects a repeated pagination cursor", async () => {
      const session = createMockSession();
      vi.mocked(session.listTools).mockResolvedValue({
        tools: [],
        nextCursor: "same",
      });

      await expect(new MCPClient(session).listTools()).rejects.toThrow(
        "repeated pagination cursor",
      );
      expect(session.listTools).toHaveBeenCalledTimes(2);
    });

    it("returns empty array when server has no tools", async () => {
      const session = createMockSession([]);
      const client = new MCPClient(session);

      const tools = await client.listTools();

      expect(tools).toHaveLength(0);
      expect(session.listTools).toHaveBeenCalled();
    });

    it("converts MCP tools to BaseTool objects", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "greet",
          description: "Greet a user",
          inputSchema: {
            type: "object",
            properties: { name: { type: "string" } },
            required: ["name"],
          },
        },
      ];
      const session = createMockSession(mcpTools);
      const client = new MCPClient(session);

      const tools = await client.listTools();

      expect(tools).toHaveLength(1);
      expect(tools[0]?.name).toBe("greet");
      expect(tools[0]?.description).toBe("Greet a user");
      expect(tools[0]?.__toolType).toBe(TOOL_TYPE);
    });

    it("uses tool name as description when description is missing", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "my_tool",
          inputSchema: { properties: {} },
        },
      ];
      const session = createMockSession(mcpTools);
      const client = new MCPClient(session);

      const tools = await client.listTools();

      expect(tools[0]?.description).toBe("my_tool");
    });

    it("converts inputSchema to ToolParameterSchema", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "test",
          description: "Test tool",
          inputSchema: {
            type: "object",
            properties: {
              city: { type: "string", description: "City name" },
              count: { type: "number" },
            },
            required: ["city"],
            additionalProperties: true,
          },
        },
      ];
      const session = createMockSession(mcpTools);
      const client = new MCPClient(session);

      const tools = await client.listTools();
      const params = tools[0]?.parameters;

      expect(params?.type).toBe("object");
      expect(params?.properties.city).toEqual({
        type: "string",
        description: "City name",
      });
      expect(params?.properties.count).toEqual({ type: "number" });
      expect(params?.required).toEqual(["city"]);
      expect(params?.additionalProperties).toBe(false); // Always false in Mirascope
    });

    it("preserves $defs in schema for complex nested types", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "process",
          description: "Process data",
          inputSchema: {
            type: "object",
            properties: {
              data: { $ref: "#/$defs/DataType" },
            },
            required: ["data"],
            $defs: {
              DataType: {
                type: "object",
                properties: {
                  value: { type: "string" },
                },
              },
            },
          },
        },
      ];
      const session = createMockSession(mcpTools);
      const client = new MCPClient(session);

      const tools = await client.listTools();
      const params = tools[0]?.parameters;

      expect(params?.$defs).toBeDefined();
      expect(params?.$defs?.DataType).toEqual({
        type: "object",
        properties: {
          value: { type: "string" },
        },
      });
    });

    it("handles empty inputSchema", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "no_args",
          description: "Tool with no arguments",
          inputSchema: {},
        },
      ];
      const session = createMockSession(mcpTools);
      const client = new MCPClient(session);

      const tools = await client.listTools();
      const params = tools[0]?.parameters;

      expect(params?.properties).toEqual({});
      expect(params?.required).toEqual([]);
    });

    it("sets strict to false and validator to undefined", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "test",
          description: "Test",
          inputSchema: { properties: {} },
        },
      ];
      const session = createMockSession(mcpTools);
      const client = new MCPClient(session);

      const tools = await client.listTools();

      expect(tools[0]?.strict).toBe(false);
      expect(tools[0]?.validator).toBeUndefined();
    });
  });

  describe("tool names", () => {
    it("turns spec-valid MCP names into names model providers accept", async () => {
      // MCP allows dots and 128 chars in tool names; OpenAI and Anthropic don't.
      const longName = `get_repository_pull_request_review_comments_${"x".repeat(60)}`;
      const names = [
        "admin.tools.list",
        longName,
        `${longName}_v2`,
        "get_weather",
      ];
      const session = createMockSession(
        names.map((name) => ({ name, inputSchema: {} })),
      );
      const tools = await new MCPClient(session).listTools();
      const toolNames = tools.map((tool) => tool.name);

      for (const name of toolNames) {
        expect(name).toMatch(/^[a-zA-Z0-9_-]{1,64}$/);
      }
      expect(new Set(toolNames).size).toBe(names.length);
      expect(toolNames[0]).toBe("admin_tools_list");
      expect(toolNames[3]).toBe("get_weather");

      for (const tool of tools) {
        const output = await tool.execute(createToolCall(tool.name, {}));
        expect(output.name).toBe(tool.name);
        expect(output.error).toBeNull();
      }
      expect(
        vi.mocked(session.callTool).mock.calls.map(([name]) => name),
      ).toEqual(names);
    });
  });

  describe("tool execution", () => {
    it.each([
      [{ quantity: 0 }, '{"quantity":0}'],
      [{}, "{}"],
    ] as const)(
      "serializes structured-only results as a text content block",
      async (structuredContent, text) => {
        const session = createMockSession(
          [{ name: "lookup", inputSchema: {} }],
          { content: [], structuredContent },
        );
        const [tool] = await new MCPClient(session).listTools();

        const output = await tool!.execute(createToolCall("lookup", {}));

        expect(output.error).toBeNull();
        expect(output.result).toEqual(
          serializeMCPContent([{ type: "text", text }]),
        );
      },
    );

    it("keeps supplied content blocks when structured content also exists", async () => {
      const content = [{ type: "text", text: "already present" }];
      const session = createMockSession([{ name: "lookup", inputSchema: {} }], {
        content,
        structuredContent: { quantity: 0 },
      });
      const [tool] = await new MCPClient(session).listTools();

      const output = await tool!.execute(createToolCall("lookup", {}));

      expect(output.result).toEqual(serializeMCPContent(content));
    });

    it("does not turn an empty error result into a success text block", async () => {
      const session = createMockSession([{ name: "lookup", inputSchema: {} }], {
        content: [],
        structuredContent: { detail: "failed" },
        isError: true,
      });
      const [tool] = await new MCPClient(session).listTools();

      const output = await tool!.execute(createToolCall("lookup", {}));

      expect(output.result).toEqual([]);
    });

    it("executes tool and returns successful ToolOutput", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "greet",
          description: "Greet",
          inputSchema: { properties: { name: { type: "string" } } },
        },
      ];
      const callResult: MCPCallToolResult = {
        content: [{ type: "text", text: "Hello, Alice!" }],
      };
      const session = createMockSession(mcpTools, callResult);
      const client = new MCPClient(session);

      const tools = await client.listTools();
      const toolCall = createToolCall("greet", { name: "Alice" });
      const output = await tools[0]!.execute(toolCall);

      expect(output.type).toBe("tool_output");
      expect(output.id).toBe("test-id");
      expect(output.name).toBe("greet");
      expect(output.error).toBeNull();
      expect(output.result).toEqual([
        {
          type: "text",
          text: "Hello, Alice!",
          data: null,
          mimeType: null,
          annotations: null,
          meta: null,
        },
      ]);
      expect(session.callTool).toHaveBeenCalledWith("greet", { name: "Alice" });
    });

    it("returns error ToolOutput when session.callTool throws", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "failing_tool",
          description: "Fails",
          inputSchema: { properties: {} },
        },
      ];
      const session = createMockSession(mcpTools);
      (session.callTool as ReturnType<typeof vi.fn>).mockRejectedValue(
        new Error("Connection closed"),
      );
      const client = new MCPClient(session);

      const tools = await client.listTools();
      const toolCall = createToolCall("failing_tool", {});
      const output = await tools[0]!.execute(toolCall);

      expect(output.error).toBeInstanceOf(ToolExecutionError);
      expect(output.result).toBe("Connection closed");
    });

    it("returns error ToolOutput when JSON.parse fails", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "test",
          description: "Test",
          inputSchema: { properties: {} },
        },
      ];
      const session = createMockSession(mcpTools);
      const client = new MCPClient(session);

      const tools = await client.listTools();
      const badToolCall: ToolCall = {
        type: "tool_call",
        id: "bad-id",
        name: "test",
        args: "not valid json",
      };
      const output = await tools[0]!.execute(badToolCall);

      expect(output.error).toBeInstanceOf(ToolExecutionError);
      expect(output.result).toContain("Unexpected token");
    });

    it("handles non-Error thrown values", async () => {
      const mcpTools: MCPTool[] = [
        {
          name: "test",
          description: "Test",
          inputSchema: { properties: {} },
        },
      ];
      const session = createMockSession(mcpTools);
      (session.callTool as ReturnType<typeof vi.fn>).mockRejectedValue(
        "string error",
      );
      const client = new MCPClient(session);

      const tools = await client.listTools();
      const toolCall = createToolCall("test", {});
      const output = await tools[0]!.execute(toolCall);

      expect(output.error).toBeInstanceOf(ToolExecutionError);
      expect(output.result).toBe("string error");
    });
  });
});
