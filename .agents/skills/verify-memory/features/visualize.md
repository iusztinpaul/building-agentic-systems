# Visualize memory

Two interactive HTML pages show what the memory holds. The structure graph draws documents and their chunks in `rag`, the knowledge graph in `graphrag`. The embedding map plots every chunk in 2D, colored by cluster.

## Sub-features

- `visualize-structure` writes the structure graph, whole or narrowed to a query.
- `visualize-embeddings` writes the embedding map of the latest clustering run.
- `visualize-render` shows the page in a browser: nodes drawn, the header counts filled in.

## How to get to it (user POV)

- Run `make memory-visualize-structure [QUERY="…"]` in a terminal. It writes under `.tree/graphs/` and opens the page.
- Run `make memory-visualize-embeddings [HULLS=true]` in a terminal.
- Call the MCP tools `visualize_memory_structure` or `visualize_memory_embeddings`, which answer with a download link.

## Driving it with make

Preconditions:

- The [baseline](./README.md#baseline-preconditions). The embedding map also needs a clustering run: start the stack with `MODULES=…,clustering`, or run `make memory-run-clustering-pipeline VERIFY=yes` while it is held.
- Node with Playwright and its Chromium, for the render check. Claude Code cloud sessions have both.

- **Structure graph.** Write the graph for one query. Run `make memory-visualize-structure QUERY="semantic, episodic and procedural memory for AI agents" OUTPUT=<run>/manual/structure.html VERIFY=yes`. It logs `Wrote self-contained graph HTML (1 of 1 documents shown by default, 27 nodes, 26 edges)`.
- **Embedding map.** Write the map with cluster hulls. Run `make memory-visualize-embeddings HULLS=true OUTPUT=<run>/manual/embeddings.html VERIFY=yes`. It logs `Embedding map: 25 of 25 chunks (all 2 documents) in 0 clusters (+25 noise)` for a clustering run you started by hand. To see clusters, start the stack with `MODULES=…,clustering`, which lowers the minimum cluster size, or with `CORPUS=full`.
- **Render.** Open each page in headless Chromium. Run `node .agents/skills/verify-memory/scripts/render.js <run>/manual/structure.html <run>/manual/structure.png`, then the same for `embeddings`. Each prints one JSON line with `"ok":true` and the header text in `counts`, such as `1 of 1 documents · 27 nodes · 26 edges`, and exits 0.
- **Look.** Read the two PNG files. The structure graph shows document nodes linked to chunk nodes by `part_of` edges. The map shows one colored group per cluster, each inside its hull, and a legend with the cluster sizes.
- **MCP twin.** Covered by `mcp: graph download resolves` in [MCP server](./mcp-server.md).

## Gotchas

- The page loads its three graph libraries from `cdn.jsdelivr.net`. A sandbox that blocks the host leaves the header on `loading…`: the render check prints `"ok":false` with the failed requests and exits 1. Report `visualize-render` unverified, or ask for the host to be allowed.
- The counts depend on what `tree_verify` holds. Compare them with the line the make target logged, not with the numbers above.
- Without `OUTPUT=`, the page lands in `apps/memory/.tree/graphs/` and the command tries to open a browser.
- With no clustering run, the map command prints only how many chunks lack a position. A corpus under 15 chunks is not clustered at all.
- The first clustering run on a fresh machine spends about 40 s compiling before it starts.
