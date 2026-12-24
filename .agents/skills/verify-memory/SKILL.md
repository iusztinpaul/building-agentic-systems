---
name: verify-memory
description: "Drive the real memory app (`apps/memory`: the Prefect pipelines, the `make memory-*` commands and the MCP server) end to end on an isolated local stack and capture proof. Use when a memory change is ready for a PR, when asked to run or verify a pipeline, or to check one memory feature by hand."
---

# Verify the memory app

`make memory-verify` ingests a pinned [corpus](#pick-the-corpus-and-the-memory-mode) into its own database `tree_verify` (user `verify@tree.local`, Opik project `tree-memory-verify`) through a Prefect server, a serve process and an MCP server it starts on free ports and stops itself. It never touches the `tree` database, your serve process or the Docker worker, and it runs the working tree's code.

Local only: preflight fails on the `prod` env target. One run at a time: a second run is refused while the first holds `tree_verify`. The harness app (`apps/harness`) is not covered.

## Launch

```bash
make local-start-infra                  # MongoDB + mongot; skip when `make memory-verify-doctor` passes
make memory-verify-scope                # last line: the flags your diff needs (BASE=origin/main)
make memory-verify <flags>              # no flags = every default module on light + rag
```

| Flag | Use it to |
| --- | --- |
| `MEMORY_MODE=rag\|graphrag\|both` | Pick the [Memory mode](#pick-the-corpus-and-the-memory-mode). Default: `rag`. |
| `CORPUS=light\|full` | Pick the [corpus](#pick-the-corpus-and-the-memory-mode). Default: `light`. |
| `MODULES=data,storage` | Check only those modules. The pipeline runs only the phases they need. `clustering` is opt-in. |
| `FROM_DOCUMENTS=yes` | Skip the data phase and start from the documents `tree_verify` holds. |
| `REUSE=yes` | Dispatch nothing and re-check what `tree_verify` holds. Refused when it holds another mode. |
| `HOLD=yes` | Keep the stack up after the checks, to drive features by hand. |

The run needs no readiness wait: it ends with `RESULT: PASS` (exit 0) or `RESULT: FAIL` (non-zero exit) and tears its stack down. On 2026-12-24 the `light` corpus took 87 s in `rag`. On 2026-12-23 the `full` corpus took 135 s in `rag` and 210 s in `graphrag`.

With `HOLD=yes`, start it in the background and wait for its last line, which is the readiness signal:

```
HOLD: checks passed; the stack is up for `make memory-<target> VERIFY=yes` (Prefect http://127.0.0.1:<port>/api, MCP http://127.0.0.1:<port>/mcp). Run directory: <run>. Stop it with: kill <pid>
```

`HOLD: checks FAILED` holds the stack too, so you can inspect it.

## Pick the corpus and the Memory mode

Always run `light` + `rag`, here and in CI, as a bigger run costs more and proves nothing about most changes. Switch only for these reasons, each one alone:

| Switch to | When | Cost ceiling per run |
| --- | --- | --- |
| [`CORPUS=full`](corpus_full.yaml), every source type | You change the data pipelines or how we extract data from a source, or you need a bigger corpus to test on | 1 USD, against 0.1 USD for [`light`](corpus_light.yaml), one Substack article |
| `MEMORY_MODE=both`, which adds `graphrag` | You change the graphrag extraction, or you need to evaluate the graphrag logic | The LLM extraction is almost the whole cost of a run |

`make memory-verify-scope` and CI switch by themselves when the diff touches the `full_corpus_paths` or the `graphrag_paths` of [`config.yaml`](config.yaml). For the reasons that a diff cannot show, a bigger corpus or an evaluation, pass the flag yourself and name the reason in the PR. A run over its ceiling still passes, with a WARN that you copy into the PR.

- Good: `CORPUS=full` after a change to the YouTube pipeline, which `light` never runs. `MEMORY_MODE=both` after a change to the extraction prompt.
- Bad: `CORPUS=full MEMORY_MODE=both` after a fix to the YouTube pipeline, which has no graphrag code. `CORPUS=full` after a fix to one MCP tool.

`REUSE=yes` and `FROM_DOCUMENTS=yes` need the corpus that `tree_verify` holds, so pass the same `CORPUS` again.

## Doctor

```bash
make memory-verify-doctor
```

It starts nothing and resets nothing. It prints one line per check and `RESULT: PASS` (exit 0) or `RESULT: FAIL` (non-zero exit): local env target, MongoDB and its replica set, mongot, API keys, no other verify run, no leftover processes, and what `tree_verify` holds. Run it first whenever a run misbehaves.

- `FAIL no other verify run — pid <pid> … holds tree_verify`: another session is verifying. Wait, or drive its held stack only if it is yours.
- `WARN no leftover processes`: a killed run left its stack up. Run the [cleanup](#cleanup).

## Drive

Start with the verifier: each module checks properties of the real pipeline output, so most changes need nothing else.

For what it does not check, hold the stack and drive the same commands a user runs:

```bash
make memory-verify HOLD=yes REUSE=yes    # REUSE=yes when tree_verify already holds this mode
make memory-search QUERY="semantic, episodic and procedural memory for AI agents" VERIFY=yes
```

`VERIFY=yes` works on every `make memory-*` target. It points the command at `tree_verify`, the verify user and the held Prefect server. Without a held stack, targets that only read or write MongoDB still work, and targets that dispatch a flow fail at `http://verify-stack-not-held.invalid/api`.

- Good: `make memory-run-indexing-pipeline VERIFY=yes` while the stack is held.
- Bad: `make memory-run-indexing-pipeline` to "check quickly": it writes to the `tree` database through whichever serve process or Docker worker is up, and the worker runs the main checkout's code.

[`features/README.md`](features/README.md) maps each user-facing feature to its commands and the output that proves it. Read the file of each feature your change touches.

When you add a module or move code, update `scope`, `graphrag_paths` and `full_corpus_paths` in [`config.yaml`](config.yaml) in the same commit, so the scope keeps matching the diff.

## Evidence

Every run writes its run directory, `apps/memory/.tree/verify/<stamp>-<mode>/`:

- `report.json`: the commit (`-dirty` when uncommitted), every check with its status and detail, phase latency, query p50, cost by model.
- `serve.log`, `mcp.log`, `prefect-server.log`: read these first when a phase fails.
- `manual/`: put what you capture by hand here (graph HTML, screenshots, command transcripts).

A proof quotes the check line or the command with its output, and names the run directory:

- Good: "`make memory-verify MEMORY_MODE=both`: rag PASS, graphrag PASS at `ac5dc0e`; WARN `cost measured — Opik read-back failed: HTTP 401`. Report: `apps/memory/.tree/verify/20261223T123228Z-graphrag/report.json`."
- Bad: "E2E passes." It names no mode, no modules and no WARN.

Rules for a proof:

- **Drive the user's command, then read the stored result.** After a write, a search or a row count must show it. Good: the hook's receipt line, then `make memory-search … VERIFY=yes` returning the session. Bad: the receipt line alone.
- **Report every WARN and every module you skipped.** A WARN does not fail the run (cost over the ceiling, latency over budget, cost not measured, a model without a price), but the reader decides whether it matters.
- **Never weaken a check to pass.** A FAIL the code did not cause is still reported with its cause. Good: "`data: ingested` FAIL, `ProxyError: 403` in `serve.log`: this sandbox blocks the host." Bad: removing the source from the corpus.
- **A dry run proves the dry run.** `CONFIRM=yes` and a real deploy stay unverified until you run them.

Add the `e2e` label to the PR. It runs the flags of `make memory-verify-scope` on GitHub (`.github/workflows/e2e.yml`). To pick others, start that workflow by hand. The run uploads its run directory as an artifact and must end `RESULT: PASS` before the merge. Bad: merging on a FAIL you called flaky.

## Cleanup

A run without `HOLD=yes` cleans up after itself. End a held run with the pid on its `HOLD:` line:

```bash
kill <pid>
```

It stops its three processes, writes the report and releases `tree_verify`. Never `kill -9` it and never kill by name: other sessions may run their own stack.

After a crash or a `kill -9`:

```bash
make memory-verify-cleanup
```

It stops only the processes a dead run recorded (matched by pid and start time), releases its lock and removes its private `PREFECT_HOME`. It leaves a live run alone.

Both keep every report, log and `manual/` file, and the `tree_verify` database, which `REUSE=yes` reads. Restore anything you broke on purpose (a dropped index, emptied vectors) before you end the hold.

## Helpers

Every helper but one is a make target. The targets run this skill's `scripts/verify.py` and `scripts/verify_scope.py`. The checks live in `scripts/memory_verify/`, their settings in [`config.yaml`](config.yaml), and their unit tests in `tests/`, which `make memory-tests` runs.

| Command | Does |
| --- | --- |
| `make memory-verify-scope [BASE=origin/main]` | Prints the modules each changed file needs, and the corpus and Memory mode of the diff. |
| `make memory-verify-doctor` | Read-only readiness check. |
| `make memory-verify [flags]` | The run. Flags: see [Launch](#launch). |
| `make memory-<target> VERIFY=yes` | Any memory command against `tree_verify`. |
| `make memory-verify-cleanup` | Removes what a killed run left. |
| `node .agents/skills/verify-memory/scripts/render.js <graph.html> <out.png>` | Renders a graph page in headless Chromium, screenshots it, and exits 1 when it does not draw. Used by [Visualize memory](features/visualize.md). |
