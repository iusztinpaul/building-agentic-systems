export type Role = "user" | "assistant" | "system";

export interface TextBlock {
  type: "text";
  text: string;
}

/**
 * Gemini 3 signs function calls. It rejects the next request of the same turn unless each
 * `thought_signature` comes back unchanged on its call. Only the first of several parallel calls
 * is signed.
 */
export interface ToolUseBlock {
  type: "tool_use";
  id: string;
  name: string;
  input: Record<string, unknown>;
  thought_signature?: string;
}

/**
 * Gemini matches a tool result to its call by `tool_name`, not by id, and expects it under role
 * `user`.
 */
export interface ToolResultBlock {
  type: "tool_result";
  tool_use_id: string;
  tool_name: string;
  content: string;
  is_error?: boolean;
}

export type ContentBlock = TextBlock | ToolUseBlock | ToolResultBlock;

/**
 * Provider-neutral. `client.ts` translates to and from the Gemini shapes, so a change of
 * provider stays in that file.
 */
export interface Message {
  role: Role;
  content: string | ContentBlock[];
}

export type StreamEvent =
  | { type: "text_delta"; text: string }
  | {
      type: "function_call";
      name: string;
      args: Record<string, unknown>;
      thoughtSignature?: string;
    }
  | { type: "done" };
