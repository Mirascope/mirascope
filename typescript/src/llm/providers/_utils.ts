/**
 * Shared utilities for provider implementations.
 */

import type { Message } from "@/llm/messages";
import type { Params } from "@/llm/models";
import type { Jsonable } from "@/llm/types/jsonable";

import { FORMAT_TOOL_NAME } from "@/llm/tools/tool-schema";

/**
 * Extract includeThoughts setting from params.
 *
 * @param params - The params object
 * @returns Whether to include thoughts in the response (defaults to false)
 */
export function getIncludeThoughts(params: Params = {}): boolean {
  return params.thinking?.includeThoughts ?? false;
}

/**
 * Whether a raw provider message contains a call to the format tool.
 *
 * Every provider stores the tool name under a `name` key, at different depths.
 */
function hasFormatToolCall(raw: Jsonable): boolean {
  if (typeof raw !== "object" || raw === null) {
    return false;
  }
  return Object.entries(raw).some(([key, value]: [string, Jsonable]) =>
    key === "name" && typeof value === "string"
      ? value.startsWith(FORMAT_TOOL_NAME)
      : hasFormatToolCall(value),
  );
}

/**
 * Replace a call to the format tool in an assistant message with its output as text.
 *
 * The format tool is never executed, so a conversation that is resumed has no tool
 * output for it, and providers reject a tool call without an output. The raw message
 * is dropped if it contains the call, so that the message is encoded from its content.
 *
 * @param message - The message to prepare for encoding
 * @returns The same message, or a copy without the format tool call
 */
export function formatToolCallAsText(message: Message): Message {
  if (message.role !== "assistant") {
    return message;
  }
  return {
    ...message,
    content: message.content.map((part) =>
      part.type === "tool_call" && part.name.startsWith(FORMAT_TOOL_NAME)
        ? { type: "text", text: part.args }
        : part,
    ),
    rawMessage: hasFormatToolCall(message.rawMessage)
      ? null
      : message.rawMessage,
  };
}
