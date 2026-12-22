import { describe, expect, test } from "bun:test";
import { type McpToolDescriptor, callMcpTool, connectMcpServer } from "../../../src/mcp/client";
import type { McpSpawn } from "../../../src/mcp/config";
import { makeFakeClient, makeFakeMcpServer } from "../../helpers/fake-mcp";

const SPAWN: McpSpawn = { command: "fake", args: [], env: {}, cwd: "/tmp" };

describe("callMcpTool", () => {
  test("text-only content is joined with newlines", async () => {
    const server = makeFakeMcpServer({
      onCall: () => ({
        content: [
          { type: "text", text: "line 1" },
          { type: "text", text: "line 2" },
        ],
      }),
    });
    const result = await callMcpTool(server, "echo", {});
    expect(result.content).toBe("line 1\nline 2");
    expect(result.isError).toBe(false);
  });

  test("mixed text + non-text parts — text verbatim, non-text JSON-stringified", async () => {
    const server = makeFakeMcpServer({
      onCall: () => ({
        content: [
          { type: "text", text: "hello" },
          { type: "image", data: "base64…" },
        ],
      }),
    });
    const result = await callMcpTool(server, "mixed", {});
    expect(result.content).toContain("hello");
    expect(result.content).toContain('"type":"image"');
    expect(result.content).toContain('"data":"base64…"');
  });

  test("empty content with no structuredContent returns sentinel", async () => {
    const server = makeFakeMcpServer({ onCall: () => ({ content: [] }) });
    const result = await callMcpTool(server, "empty", {});
    expect(result.content).toBe("(no content returned)");
  });

  test("empty content with structuredContent returns the structured JSON", async () => {
    const server = makeFakeMcpServer({
      onCall: () => ({ content: [], structuredContent: { bmi: 22.86 } }),
    });
    const result = await callMcpTool(server, "structured", {});
    expect(result.content).toContain('"bmi":22.86');
  });

  test("isError: true is surfaced on the harness result", async () => {
    const server = makeFakeMcpServer({
      onCall: () => ({
        content: [{ type: "text", text: "boom" }],
        isError: true,
      }),
    });
    const result = await callMcpTool(server, "fails", {});
    expect(result.content).toBe("boom");
    expect(result.isError).toBe(true);
  });
});

describe("connectMcpServer", () => {
  test("listTools paginates via nextCursor", async () => {
    const p1: McpToolDescriptor[] = [
      { name: "a", description: "", inputSchema: {} },
      { name: "b", description: "", inputSchema: {} },
    ];
    const p2: McpToolDescriptor[] = [{ name: "c", description: "", inputSchema: {} }];
    const handle = makeFakeClient({ listPages: [p1, p2] });
    const server = await connectMcpServer("s", SPAWN, {
      createTransport: () => ({}),
      createClient: () => handle.client,
    });
    expect(server.tools.map((t) => t.name)).toEqual(["a", "b", "c"]);
    expect(handle.listToolsCalls.length).toBe(2);
    expect(handle.listToolsCalls[0]).toEqual({});
    expect(handle.listToolsCalls[1]?.cursor).toBe("cursor-1");
  });

  test("server.close() calls client.close() and swallows errors", async () => {
    const handle = makeFakeClient({
      onClose: () => {
        throw new Error("already closed");
      },
    });
    const server = await connectMcpServer("s", SPAWN, {
      createTransport: () => ({}),
      createClient: () => handle.client,
    });
    await server.close();
    expect(handle.closed.value).toBe(true);
  });

  test("connect rejection propagates out of connectMcpServer", async () => {
    const handle = makeFakeClient({
      onConnect: () => {
        throw new Error("eperm");
      },
    });
    await expect(
      connectMcpServer("s", SPAWN, {
        createTransport: () => ({}),
        createClient: () => handle.client,
      }),
    ).rejects.toThrow("eperm");
  });
});
