# MCP server

The MCP server gives an agent the memory as tools: search, ingest, web search and the two visualizations, plus the graph tools in `graphrag`. Over HTTP every call names its user in the `horizon-actor-email` header.

## Sub-features

- `mcp-tools` lists the tools of the current Memory mode: 8 in `rag`, 13 in `graphrag`.
- `mcp-identity` answers `configuration_error` to an HTTP call without the identity header.
- `mcp-errors` answers a bad call with `{error_type, retryable, message}`, never a protocol error.
- `mcp-download` returns a `graphs://…html.gz` link from a visualization tool, and the link resolves.

## How to get to it (user POV)

- Open Claude Code in the repo: `.mcp.json` starts the `tree-memory` server over stdio.
- Run `make memory-serve-mcp TRANSPORT=streamable-http` and point an MCP client at it.
- Connect to the deployed server through the FastMCP Gateway.

## Driving it with make

Preconditions:

- The [baseline](./README.md#baseline-preconditions). The held stack serves MCP over HTTP at the `MCP_URL` in `apps/memory/.tree/verify/drive.env`, and writes a client config for it at `apps/memory/.tree/verify/.mcp.json`.

- **Verifier.** Run the module. Run `make memory-verify REUSE=yes MODULES=mcp`. The report shows `mcp: tool names (rag) — 8 tools; extra [], missing []`, `mcp: error envelope`, `mcp: graph download resolves`, `mcp: missing identity header` and `mcp: online pipeline completed`.
- **List tools.** Ask the server what it offers. Run `uv --directory apps/memory run fastmcp list .tree/verify/.mcp.json --auth none`. The first line is `Tools (8)` in `rag`, `Tools (13)` in `graphrag`.
- **Bad input.** Search with an empty query. Run `uv --directory apps/memory run fastmcp call .tree/verify/.mcp.json search_memory query="" --auth none`. The result is `{"error_type":"invalid_input","retryable":false,"message":"query must not be empty"}`.
- **Stdio.** List the tools of the stdio server. Run `uv --directory apps/memory run fastmcp list --command "make -s -C $PWD memory-serve-mcp VERIFY=yes"`. The first line is `Tools (8)` in `rag`.
- **No identity.** Call without the header. Run `uv --directory apps/memory run fastmcp call <MCP_URL> search_memory query="context engineering" --auth none`. The result has `"error_type":"configuration_error"` and names the missing `horizon-actor-email` header.

## Gotchas

- Keep `--auth none`: for a URL the `fastmcp` CLI defaults to OAuth, which the local server does not offer.
- `.tree/verify/.mcp.json` exists only while a stack is held. `fastmcp` fails on a missing file otherwise.
- The verifier drives HTTP only, and the stdio recipe only lists tools: `fastmcp` starts a stdio server with a minimal environment, so in a sandbox that reaches the network through proxy variables a tool call fails with `Cannot connect to host`. Call tools over HTTP.
- `scripts/mcp_tree_memory.sh` and the FastMCP Gateway have no recipe here. Report them unverified when your change touches them.
- A tool added or renamed must also change `verify.mcp_tools` in `apps/memory/src/tree/config/default.yaml`, or `mcp: tool names` fails.
