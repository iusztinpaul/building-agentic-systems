# Running the MCP server from Pi

This bonus guide follows section `5.5.2` of the book and uses [Pi](https://pi.dev), an open-source harness. It assumes the local MCP server works, as shown in [Running the MCP server](07_running_mcp_server.md).

## 1. Install Pi

Install it on macOS or Linux. For other systems, see the [Pi quickstart](https://pi.dev/docs/latest/quickstart):

```bash
curl -fsSL https://pi.dev/install.sh | sh
```

Start it from the repository root:

```bash
pi
```

Trust the project when asked, as Pi ignores its MCP servers and skills otherwise. On the first run, type `/login` to choose a model provider.

## 2. Check the MCP server

Type `/mcp` within Pi, or run this without starting a session:

```bash
pi mcp list
```

Expected outcome: `tree-memory: connected, 8 tools (direct, project)`.

Keep the `direct` [exposure](https://docs.pi.dev/latest/mcp#control-tool-exposure) from [`.pi/mcp.json`](../../.pi/mcp.json). With Pi's default, `codemode`, the model can't find `read_mcp_resource`, the tool that saves the pictures from your deployed server.

## 3. Use the memory

Pi loads the same skill as Claude Code, but you call it with `/skill:tree-memory`:

```text
/skill:tree-memory What do I know about context layers?
```

The expected outcome and the other prompts are the same as in [Running the MCP server](07_running_mcp_server.md#3-use-the-memory).

## Next steps

To search the web from the command line, continue with [Searching and scraping the web from the CLI](09_bonus_web_search.md). To run the harness, skip to [Chapter 6](../ch06/README.md).
