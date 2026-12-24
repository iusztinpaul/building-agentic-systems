# Memory verification map

The maintained source for verifying what a user of the memory app can do. Read this index, then follow the file of each feature your change touches. [`../SKILL.md`](../SKILL.md) covers the launch, the doctor, the evidence and the cleanup.

## Baseline preconditions

- `make memory-verify-doctor` ends `RESULT: PASS`.
- A held stack you started: `make memory-verify HOLD=yes` printed its `HOLD:` line. Add `REUSE=yes` when `tree_verify` already holds the corpus in this Memory mode.
- `tree_verify` holds the article of [`corpus_light.yaml`](../corpus_light.yaml) and the session that the `mcp` module adds, owned by `verify@tree.local`.
- Never drive a stack another session holds, and never drop `VERIFY=yes`.

## Driving conventions

- Run every command from the repo root, as written, with `VERIFY=yes`.
- `<run>` is the `Run directory:` on the `HOLD:` line, an absolute path. Create `<run>/manual/` before the first capture.
- `fastmcp` commands run inside `apps/memory`, so their `.tree/verify/.mcp.json` is relative to it.
- A feature that needs no stack says so in its preconditions.
- Restore what you change on purpose before the next recipe: rebuild a dropped index, re-embed emptied vectors.
- Leave session documents and other additions in `tree_verify`. The next run without `REUSE=yes` resets it.

## Proof and skip reporting

- Capture the command, its output and its exit code. Save files under `<run>/manual/`.
- After a write, read the stored result through a second command, such as `make memory-search … VERIFY=yes`.
- Name the feature ID and the entry point you used with each proof.
- Report an entry point you could not reach with the command you tried and what blocked it. Good: "`visualize-render` not verified: this sandbox blocks `cdn.jsdelivr.net`, so the page stays blank." Bad: reporting it verified because the HTML file was written.
- Never report one entry point as verified through another. A passing `make memory-search` does not prove the `search_memory` MCP tool.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph on what the user sees. It then has exactly four H2 sections in this order:

1. `Sub-features` lists short IDs with one line per behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with make` starts with `Preconditions:` and uses labeled bullets that pair each user action with an exact command and the observable result.
4. `Gotchas` lists traps that waste or invalidate a run.

Keep implementation details out. Name only user paths, required state, commands and observable proof.

## Features

- [Ingest sources](./ingest.md) covers the offline run over a source file, one source online, and the MCP ingest tools.
- [Search memory](./search.md) covers ranked answers, the empty answer and the `text_only` fallback.
- [MCP server](./mcp-server.md) covers the tool list per mode, the identity header, errors and graph downloads.
- [Session capture](./session-capture.md) covers the Claude Code `SessionEnd` hook.
- [Visualize memory](./visualize.md) covers the structure graph and the embedding map.
- [Resets](./resets.md) covers the Embedding reset and the Mode reset.
- [Models on Modal](./modal-models.md) covers deploying, testing and stopping a served model.
