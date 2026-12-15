# Running the MCP server from Pi

Bonus guide for Chapter 5 on using the memory from [Pi](https://pi.dev), an open-source harness. It assumes the local MCP server works, as shown in [Running the MCP server](05_running_mcp_server.md).

## 1. Install Pi

On macOS or Linux. For other systems, see the [Pi quickstart](https://pi.dev/docs/latest/quickstart):

```bash
curl -fsSL https://pi.dev/install.sh | sh
```

Start it from the repository root:

```bash
pi
```

Trust the project when asked, as Pi ignores its MCP servers and skills otherwise. On the first run, type `/login` to choose a model provider.

## 2. Check the MCP server

Type `/mcp` within Pi.

Expected outcome: `tree-memory-local` shows as connected. `tree-memory` fails to connect until you go through [Deploying the MCP server](07_optional_deploying_mcp.md). Both are declared in [`.pi/mcp.json`](../../.pi/mcp.json).

## 3. Use the memory

Pi loads the same skill as Claude Code, but you call it with `/skill:tree-memory`:

```text
/skill:tree-memory Using the tree-memory-local server, what do I know about context layers?
```

Expected outcome: an answer with citations and a list of references.

The other prompts from [Running the MCP server](05_running_mcp_server.md#3-use-the-memory) work the same way.

## Next steps

To serve the MCP server from the cloud, continue with [Deploying the MCP server](07_optional_deploying_mcp.md). To stay local, skip to [Chapter 6](../ch06/README.md).
