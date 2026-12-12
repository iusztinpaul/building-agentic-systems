# Running the MCP server from Pi

Bonus guide for Chapter 5 on using the memory from [Pi](https://pi.dev), an open-source harness. It assumes the local MCP server works, as shown in [Running the MCP server](05_running_mcp_server.md).

## 1. Install Pi

On macOS or Linux:

```bash
curl -fsSL https://pi.dev/install.sh | sh
```

For other systems, see the [Pi quickstart](https://pi.dev/docs/latest/quickstart). Then, start Pi from the repository root:

```bash
pi
```

Trust the project when asked: Pi reads the project's MCP servers and skills only after that. On the first run, type `/login` to choose a model provider.

## 2. Connect the MCP server

Pi reads its servers from [`.pi/mcp.json`](../../.pi/mcp.json), not from `.mcp.json`. It declares the same two servers:

- `tree-memory-local` runs on your machine, so it works right away.
- `tree-memory` connects to the server you deploy in [Deploying the MCP server](07_deploying_mcp_server.md). It fails to connect until then.

Type `/mcp` within Pi to check that `tree-memory-local` is connected.

## 3. Use the memory

Pi loads the same [`tree-memory`](../../.agents/skills/tree-memory/SKILL.md) skill as Claude Code, but you call it with `/skill:tree-memory`:

```text
/skill:tree-memory Using the tree-memory-local server, what do I know about context layers?
```

The other prompts from [Running the MCP server](05_running_mcp_server.md#3-use-the-memory) work the same way. Just replace `/tree-memory` with `/skill:tree-memory`.

## Next steps

To serve the MCP server from the cloud, continue with [Deploying the MCP server](07_deploying_mcp_server.md).
