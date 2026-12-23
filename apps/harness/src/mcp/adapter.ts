import { z } from "zod";
import type { Tool } from "../tools/types";
import { type McpServer, type McpToolDescriptor, callMcpTool } from "./client";

/** Tool names follow the Claude Code convention `mcp__<server>__<tool>`. */
export const MCP_TOOL_PREFIX = "mcp__";

const DESTRUCTIVE_PATTERN =
  /^(ingest|write|create|delete|update|upsert|remove|add|set|append|push|modify|edit)/i;

/**
 * Guess from the tool name. A name that starts with a write verb is destructive, so it goes
 * through the permission gate.
 */
export function classifyMcpTool(toolName: string): { isReadOnly: boolean; isDestructive: boolean } {
  const destructive = DESTRUCTIVE_PATTERN.test(toolName);
  return { isReadOnly: !destructive, isDestructive: destructive };
}

/** The zod schema accepts any record, because the MCP server validates the input. */
export function mcpToolToHarnessTool(
  server: McpServer,
  desc: McpToolDescriptor,
): Tool<Record<string, unknown>> {
  const { isReadOnly, isDestructive } = classifyMcpTool(desc.name);
  return {
    name: `${MCP_TOOL_PREFIX}${server.name}__${desc.name}`,
    description: desc.description || `MCP tool ${desc.name} from ${server.name}`,
    schema: z.record(z.string(), z.unknown()),
    parametersJsonSchema: desc.inputSchema,
    isReadOnly,
    isDestructive,
    async call(input) {
      return await callMcpTool(server, desc.name, input);
    },
  };
}

export function mcpServersToTools(servers: Iterable<McpServer>): Tool<Record<string, unknown>>[] {
  const out: Tool<Record<string, unknown>>[] = [];
  for (const server of servers) {
    for (const tool of server.tools) {
      out.push(mcpToolToHarnessTool(server, tool));
    }
  }
  return out;
}
