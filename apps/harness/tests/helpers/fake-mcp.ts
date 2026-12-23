import type { Client } from "@modelcontextprotocol/sdk/client/index.js";
import type { McpServer, McpToolDescriptor } from "../../src/mcp/client";

export interface McpCallResult {
  content?: Array<{ type: string; text?: string; [k: string]: unknown }>;
  isError?: boolean;
  structuredContent?: unknown;
}

/** Throw inside `onConnect` or `onClose` to simulate that failure. */
export interface FakeMcpOptions {
  name?: string;
  tools?: McpToolDescriptor[];
  listPages?: McpToolDescriptor[][];
  onCall?: (
    toolName: string,
    args: Record<string, unknown>,
  ) => Promise<McpCallResult> | McpCallResult;
  onConnect?: () => Promise<void> | void;
  onClose?: () => Promise<void> | void;
}

export interface FakeClientHandle {
  client: Client;
  calls: Array<{ name: string; arguments: Record<string, unknown> }>;
  closed: { value: boolean };
  listToolsCalls: Array<{ cursor?: string } | undefined>;
}

export function makeFakeClient(opts: FakeMcpOptions = {}): FakeClientHandle {
  const calls: FakeClientHandle["calls"] = [];
  const closed: FakeClientHandle["closed"] = { value: false };
  const listToolsCalls: FakeClientHandle["listToolsCalls"] = [];

  const pages: McpToolDescriptor[][] = opts.listPages ?? (opts.tools ? [opts.tools] : [[]]);
  let pageIdx = 0;

  const fake = {
    async connect(): Promise<void> {
      if (opts.onConnect) await opts.onConnect();
    },

    async listTools(params?: { cursor?: string }): Promise<{
      tools: Array<{ name: string; description?: string; inputSchema?: unknown }>;
      nextCursor?: string;
    }> {
      listToolsCalls.push(params);
      const page = pages[pageIdx] ?? [];
      const hasNext = pageIdx < pages.length - 1;
      pageIdx += 1;
      return {
        tools: page.map((t) => ({
          name: t.name,
          description: t.description || undefined,
          inputSchema: t.inputSchema,
        })),
        nextCursor: hasNext ? `cursor-${pageIdx}` : undefined,
      };
    },

    async callTool(params: {
      name: string;
      arguments: Record<string, unknown>;
    }): Promise<McpCallResult> {
      calls.push({ name: params.name, arguments: params.arguments });
      if (opts.onCall) return await opts.onCall(params.name, params.arguments);
      return { content: [{ type: "text", text: "(fake ok)" }] };
    },

    async close(): Promise<void> {
      closed.value = true;
      if (opts.onClose) await opts.onClose();
    },
  };

  return {
    client: fake as unknown as Client,
    calls,
    closed,
    listToolsCalls,
  };
}

/** Build a server without the connect handshake. */
export function makeFakeMcpServer(opts: FakeMcpOptions = {}): McpServer {
  const handle = makeFakeClient(opts);
  return {
    name: opts.name ?? "fake",
    client: handle.client,
    tools: opts.tools ?? [],
    close: async () => {
      await handle.client.close();
    },
  };
}
