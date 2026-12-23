# Models on Modal

Three commands serve an open embedding model or LLM of the Modal catalog on Modal, smoke-test it and stop it. The guides: [`chapters/ch05/03_bonus_modal_embeddings.md`](../../../../chapters/ch05/03_bonus_modal_embeddings.md) and [`chapters/ch11/01_deploying_modal_llms.md`](../../../../chapters/ch11/01_deploying_modal_llms.md).

## Sub-features

- `modal-dry-run` prints the `modal` command a deploy or a stop would run, and starts no `modal` process.
- `modal-deploy` serves the model and logs one `Routing …` line with the route it chose.
- `modal-test` waits for the server to be warm and passes the smoke test of the model's kind.
- `modal-stop` stops the model, and only ever a name that starts with `tree-`.

## How to get to it (user POV)

- Run `make memory-deploy-model MODEL=<repo_id>` in a terminal.
- Run `make memory-deploy-model-test MODEL=<repo_id>` in a terminal.
- Run `make memory-deploy-model-stop MODEL=<repo_id>` in a terminal.

## Driving it with make

Preconditions:

- No verify stack is needed, and `VERIFY=yes` changes nothing here.
- For every step but the dry runs: a logged-in Modal account, and the user's agreement to spend GPU time.

- **Deploy dry run.** Run `make memory-deploy-model MODEL=Qwen/Qwen3-Embedding-0.6B DRY_RUN=yes`. It prints `DRY RUN — would run: modal endpoint create --name tree-qwen3-embedding-0-6b --model Qwen/Qwen3-Embedding-0.6B …` and `DRY RUN — skipped the Modal existence check (no modal process is started).`, and exits 0.
- **Stop dry run.** Run `make memory-deploy-model-stop MODEL=Qwen/Qwen3-Embedding-0.6B DRY_RUN=yes`. It prints `DRY RUN — would run: modal endpoint stop -y tree-qwen3-embedding-0-6b` and `DRY RUN — would run: modal app stop -y ep-tree-qwen3-embedding-0-6b`, and exits 0.
- **Deploy.** Run `make memory-deploy-model MODEL=Qwen/Qwen3-Embedding-0.6B`. It logs one line that starts `Routing Qwen/Qwen3-Embedding-0.6B:`.
- **Test.** Run `make memory-deploy-model-test MODEL=Qwen/Qwen3-Embedding-0.6B`. It logs `Warm: … answered HTTP 200 after <N>s` and exits 0.
- **Stop.** Run `make memory-deploy-model-stop MODEL=Qwen/Qwen3-Embedding-0.6B`, then `uv --directory apps/memory run modal endpoint list` and `uv --directory apps/memory run modal app list`. Neither lists a running `tree-qwen3-embedding-0-6b`.

## Gotchas

- `DRY_RUN=yes` does nothing on `make memory-deploy-model-test`: it still runs `modal endpoint list --json` and calls the served model, which wakes a GPU.
- A served model bills while it is up. Always run the stop step, also after a failed test.
- A fake `modal` on `PATH` is not a dry run: `.venv/bin` comes first under `make`, so the real CLI runs.
- A cold server answers 503 for minutes. The test waits (`Still cold (HTTP 503) at …`); it has not failed until it exits.
- The dry runs prove the command line only. Report `modal-deploy`, `modal-test` and `modal-stop` unverified unless you ran them.
