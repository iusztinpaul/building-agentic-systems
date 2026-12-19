# Running the MCP server from Pi

Bonus guide for Chapter 5 on using the memory from [Pi](https://pi.dev), an open-source harness. It assumes the local MCP server works, as shown in [Running the MCP server](06_running_mcp_server.md).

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

Type `/mcp` within Pi, or, without starting a session, run:

```bash
pi mcp list
```

Expected outcome: `tree-memory: connected, 8 tools (direct, project)`. It's declared in [`.pi/mcp.json`](../../.pi/mcp.json), and serves the same server as in Claude Code. Its `direct` [exposure](https://docs.pi.dev/latest/mcp#control-tool-exposure) shows the model its tools and `read_mcp_resource`, which saves the pictures from your deployed server. With Pi's default, `codemode`, the model can't find that tool and answers with the link only.

## 3. Use the memory

Pi loads the same skill as Claude Code, but you call it with `/skill:tree-memory`:

```text
/skill:tree-memory What do I know about context layers?
```

Expected outcome: an answer with citations and a list of references.

The other prompts from [Running the MCP server](06_running_mcp_server.md#3-use-the-memory) work the same way.

## Next steps

To search the web from the command line, continue with [Searching and scraping the web from the CLI](08_bonus_web_search.md). To run the harness, skip to [Chapter 6](../ch06/README.md).
