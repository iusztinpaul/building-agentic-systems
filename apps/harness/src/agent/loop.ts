import { randomUUID } from "node:crypto";
import type { GoogleGenAI } from "@google/genai";
import { streamText } from "../client";
import type { Message, ToolResultBlock, ToolUseBlock } from "../messages";
import type { AnyTool } from "../tools/gemini";
import type { ToolContext } from "../tools/types";

/** `done` carries the full history. An interactive caller starts the next user turn from it. */
export type LoopEvent =
  | { type: "assistant_text"; text: string }
  | { type: "tool_use"; id: string; name: string; input: Record<string, unknown> }
  | { type: "tool_result"; id: string; name: string; content: string; isError?: boolean }
  | { type: "done"; reason: "end_turn" | "max_iterations"; messages: Message[] }
  | { type: "error"; message: string };

export type PermissionCheck = (
  toolName: string,
  input: Record<string, unknown>,
  tool: AnyTool,
) => Promise<"allow" | "deny">;

export interface BeforeToolDecision {
  block: boolean;
  reason?: string;
}

export type BeforeToolHook = (
  toolName: string,
  input: Record<string, unknown>,
) => Promise<BeforeToolDecision>;

export type AfterToolHook = (
  toolName: string,
  input: Record<string, unknown>,
  result: { content: string; isError?: boolean },
) => Promise<void>;

/**
 * Without `permission`, destructive tools run without asking.
 *
 * `onMessage` receives each message as the loop appends it, so a caller can save the session
 * before `done`.
 *
 * `onBeforeTool` and `onAfterTool` also run for read-only tools. The loop ignores an error from
 * `onAfterTool`, so that a hook cannot stop the conversation.
 */
export interface LoopOptions {
  client: GoogleGenAI;
  messages: Message[];
  systemPrompt: string;
  tools: AnyTool[];
  toolContext: ToolContext;
  maxIterations?: number;
  model?: string;
  permission?: PermissionCheck;
  onMessage?: (message: Message) => void;
  onBeforeTool?: BeforeToolHook;
  onAfterTool?: AfterToolHook;
}

const PERMISSION_DENIED = "Permission denied by user.";

/** Drive a multi-turn tool-use conversation. The caller renders the events. */
export async function* loop(opts: LoopOptions): AsyncGenerator<LoopEvent> {
  const {
    client,
    systemPrompt,
    tools,
    toolContext,
    model,
    permission,
    onMessage,
    onBeforeTool,
    onAfterTool,
  } = opts;
  const messages: Message[] = [...opts.messages];
  const registry = new Map(tools.map((t) => [t.name, t]));
  const maxIterations = opts.maxIterations ?? 10;

  for (let iter = 0; iter < maxIterations; iter++) {
    const pending: Array<{
      id: string;
      name: string;
      args: Record<string, unknown>;
      thoughtSignature?: string;
    }> = [];
    const assistantText: string[] = [];

    try {
      for await (const ev of streamText(client, {
        messages,
        systemInstruction: systemPrompt,
        tools,
        model,
      })) {
        if (ev.type === "text_delta") {
          assistantText.push(ev.text);
          yield { type: "assistant_text", text: ev.text };
        } else if (ev.type === "function_call") {
          const id = `call_${randomUUID().slice(0, 8)}`;
          pending.push({ id, name: ev.name, args: ev.args, thoughtSignature: ev.thoughtSignature });
          yield { type: "tool_use", id, name: ev.name, input: ev.args };
        }
      }
    } catch (err) {
      yield { type: "error", message: err instanceof Error ? err.message : String(err) };
      return;
    }

    const assistantBlocks: Array<{ type: "text"; text: string } | ToolUseBlock> = [];
    const joined = assistantText.join("");
    if (joined) assistantBlocks.push({ type: "text", text: joined });
    for (const c of pending) {
      assistantBlocks.push({
        type: "tool_use",
        id: c.id,
        name: c.name,
        input: c.args,
        ...(c.thoughtSignature ? { thought_signature: c.thoughtSignature } : {}),
      });
    }
    if (assistantBlocks.length > 0) {
      const assistantMessage: Message = { role: "assistant", content: assistantBlocks };
      messages.push(assistantMessage);
      onMessage?.(assistantMessage);
    }

    if (pending.length === 0) {
      yield { type: "done", reason: "end_turn", messages };
      return;
    }

    const results: ToolResultBlock[] = [];
    for (const call of pending) {
      const tool = registry.get(call.name);
      if (!tool) {
        const res: ToolResultBlock = {
          type: "tool_result",
          tool_use_id: call.id,
          tool_name: call.name,
          content: `Unknown tool: ${call.name}`,
          is_error: true,
        };
        results.push(res);
        yield {
          type: "tool_result",
          id: call.id,
          name: call.name,
          content: res.content,
          isError: true,
        };
        continue;
      }

      if (onBeforeTool) {
        const hookDecision = await onBeforeTool(call.name, call.args);
        if (hookDecision.block) {
          const reason = hookDecision.reason ?? "Blocked by PreToolUse hook.";
          const res: ToolResultBlock = {
            type: "tool_result",
            tool_use_id: call.id,
            tool_name: call.name,
            content: reason,
            is_error: true,
          };
          results.push(res);
          yield {
            type: "tool_result",
            id: call.id,
            name: call.name,
            content: reason,
            isError: true,
          };
          continue;
        }
      }

      if (tool.isDestructive && permission) {
        const decision = await permission(call.name, call.args, tool);
        if (decision === "deny") {
          const res: ToolResultBlock = {
            type: "tool_result",
            tool_use_id: call.id,
            tool_name: call.name,
            content: PERMISSION_DENIED,
            is_error: true,
          };
          results.push(res);
          yield {
            type: "tool_result",
            id: call.id,
            name: call.name,
            content: res.content,
            isError: true,
          };
          continue;
        }
      }

      try {
        const parsed = tool.schema.parse(call.args);
        const out = await tool.call(parsed, toolContext);
        const res: ToolResultBlock = {
          type: "tool_result",
          tool_use_id: call.id,
          tool_name: call.name,
          content: out.content,
          is_error: out.isError,
        };
        results.push(res);
        yield {
          type: "tool_result",
          id: call.id,
          name: call.name,
          content: out.content,
          isError: out.isError,
        };
        if (onAfterTool) {
          try {
            await onAfterTool(call.name, call.args, { content: out.content, isError: out.isError });
          } catch {}
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        const res: ToolResultBlock = {
          type: "tool_result",
          tool_use_id: call.id,
          tool_name: call.name,
          content: msg,
          is_error: true,
        };
        results.push(res);
        yield { type: "tool_result", id: call.id, name: call.name, content: msg, isError: true };
      }
    }

    const toolResultMessage: Message = { role: "user", content: results };
    messages.push(toolResultMessage);
    onMessage?.(toolResultMessage);
  }

  yield { type: "done", reason: "max_iterations", messages };
}
