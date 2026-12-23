import type { z } from "zod";
import type { McpServer } from "../mcp/client";

/** Defined here so that `ToolContext` does not depend on `agent/subagents`. */
export interface SpawnSubagentRequest {
  type: "general" | "explore" | "plan";
  description: string;
  prompt: string;
  parentDepth: number;
  parentSignal: AbortSignal;
  mcpServers?: Map<string, McpServer>;
}

export interface SpawnSubagentResult {
  summary: string;
  tool_uses: number;
  duration_ms: number;
  subagent_id: string;
  stopped_reason:
    | "end_turn"
    | "max_iterations"
    | "timeout"
    | "max_tool_calls"
    | "depth_exceeded"
    | "error";
}

export type SpawnSubagent = (req: SpawnSubagentRequest) => Promise<SpawnSubagentResult>;

/**
 * `mcpServers` is keyed by the server name in `.mcp.json`. Sub-agents reuse the parent's server
 * processes. `depth` is 0 at the top level and grows by 1 per sub-agent.
 */
export interface ToolContext {
  cwd: string;
  signal: AbortSignal;
  mcpServers?: Map<string, McpServer>;
  depth?: number;
  spawnSubagent?: SpawnSubagent;
}

export interface ToolResult {
  content: string;
  isError?: boolean;
}

/**
 * `TInput` is the type after parsing. The schema's input type is `unknown`, because `.default()`
 * and `.optional()` make the parsed type differ from what the model sends.
 *
 * `parametersJsonSchema` replaces the schema sent to Gemini, for MCP tools that bring their own
 * JSON Schema. `schema` still validates the call.
 */
export interface Tool<TInput = unknown> {
  name: string;
  description: string;
  // biome-ignore lint/suspicious/noExplicitAny: ZodTypeDef's Def parameter is internal
  schema: z.ZodType<TInput, any, unknown>;
  parametersJsonSchema?: Record<string, unknown>;
  isReadOnly: boolean;
  isDestructive: boolean;
  call: (input: TInput, ctx: ToolContext) => Promise<ToolResult>;
}
