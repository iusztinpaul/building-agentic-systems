import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import type { McpSpawn } from "./config";

export interface McpToolDescriptor {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

export interface McpServer {
  name: string;
  client: Client;
  tools: McpToolDescriptor[];
  close: () => Promise<void>;
}

const CLIENT_INFO = { name: "tree", version: "0.1.0" };

/** Lets tests replace the transport and the client. */
export interface McpConnectDeps {
  createTransport?: (spawn: McpSpawn) => unknown;
  createClient?: () => Client;
}

/**
 * The server's stderr goes to the terminal, so that its startup errors are visible. `close()`
 * ignores errors, because the server may already be gone.
 */
export async function connectMcpServer(
  name: string,
  spawn: McpSpawn,
  deps?: McpConnectDeps,
): Promise<McpServer> {
  const transport =
    deps?.createTransport?.(spawn) ??
    new StdioClientTransport({
      command: spawn.command,
      args: spawn.args,
      env: spawn.env,
      cwd: spawn.cwd,
      stderr: "inherit",
    });

  const client = deps?.createClient?.() ?? new Client(CLIENT_INFO);
  await client.connect(transport as Parameters<Client["connect"]>[0]);

  const tools = await listAllTools(client);
  return {
    name,
    client,
    tools,
    close: async () => {
      try {
        await client.close();
      } catch {}
    },
  };
}

async function listAllTools(client: Client): Promise<McpToolDescriptor[]> {
  const out: McpToolDescriptor[] = [];
  let cursor: string | undefined;
  do {
    const page = await client.listTools(cursor ? { cursor } : {});
    for (const t of page.tools) {
      out.push({
        name: t.name,
        description: t.description ?? "",
        inputSchema: (t.inputSchema ?? { type: "object" }) as Record<string, unknown>,
      });
    }
    cursor = page.nextCursor;
  } while (cursor);
  return out;
}

/**
 * `structuredContent` is meant for programs. It is returned only when there is no other content,
 * so that the model still gets a result.
 */
export async function callMcpTool(
  server: McpServer,
  toolName: string,
  args: Record<string, unknown>,
): Promise<{ content: string; isError: boolean }> {
  const result = await server.client.callTool({ name: toolName, arguments: args });

  const parts = (result.content ?? []) as Array<Record<string, unknown>>;
  const pieces: string[] = [];
  for (const p of parts) {
    if (p.type === "text" && typeof p.text === "string") {
      pieces.push(p.text);
    } else {
      pieces.push(JSON.stringify(p));
    }
  }

  if (pieces.length === 0 && result.structuredContent) {
    pieces.push(JSON.stringify(result.structuredContent));
  }

  return {
    content: pieces.join("\n") || "(no content returned)",
    isError: result.isError === true,
  };
}
