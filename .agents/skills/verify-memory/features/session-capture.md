# Session capture

When a Claude Code session ends, a `SessionEnd` hook sends its transcript to the memory through the MCP server, so the next session can search what the last one established. Leaving a session never fails on it.

## Sub-features

- `capture-ingest` stores the ended session as one document and makes it searchable.
- `capture-duplicate` answers `duplicate=True` for a session the memory already holds with the same text. A changed text replaces the stored version.
- `capture-safe` exits 0 on every failure, within Claude Code's 60 s hook budget.

## How to get to it (user POV)

- End a Claude Code session in the repo: `.claude/settings.json` runs the hook.

## Driving it with make

Preconditions:

- The [baseline](./README.md#baseline-preconditions). The hook finds its server through the `.mcp.json` in the payload's `cwd`, so the recipe points `cwd` at `apps/memory/.tree/verify`, where the held stack wrote one.

- **End a session.** Pipe the payload Claude Code sends. Run `echo '{"session_id":"verify-1","transcript_path":"'"$PWD"'/apps/memory/tests/unit/mcp/fixtures/session_end_transcript.jsonl","cwd":"'"$PWD"'/apps/memory/.tree/verify","hook_event_name":"SessionEnd","reason":"other"}' | uv --directory apps/memory run python scripts/hook_session_end.py tree-memory`. It logs `Ingested session claude-session://verify-1 duplicate=False flow_run_id=<id> status=scheduled` and exits 0 in about 2 s.
- **Read it back.** Wait 30 s for the run, then search for a phrase of the transcript. Run `make memory-search QUERY="vector index readiness poll in the indexing pipeline" TOP_K=1 VERIFY=yes`. The first block is titled `Claude Code session verify-1 — 2026-09-12`.
- **End it again.** Repeat the first command. It logs `duplicate=True flow_run_id=None status=duplicate`.

## Gotchas

- Every failure is a skip with exit 0. Read the log line, never the exit code.
- A `cwd` without a `.mcp.json` falls back to the repo's own, which writes to your `tree` database. Check the `cwd` path before you pipe.
- Repeating the hook before the first run finishes answers `duplicate=False` again and dispatches a second run. Only one document is stored. Wait for the run before the duplicate step.
- `Skipping malformed transcript line 4` comes from the fixture, on purpose.
- Use a new `session_id` when `tree_verify` already holds `verify-1` from an earlier hold.
