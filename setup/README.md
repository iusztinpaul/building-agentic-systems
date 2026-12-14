# Local setup

The standard local setup for the repository: install the tools, configure the environment, start the local Docker infrastructure, and run the first checks. Every other guide assumes you went through it once.

## Prerequisites

**Required**

- [Python 3.14+](https://www.python.org/) and [uv](https://docs.astral.sh/uv/)
- [Docker](https://www.docker.com/) and Docker Compose
- [GNU Make](https://www.gnu.org/software/make/)
- [direnv](https://direnv.net/), to export the active environment into every shell inside the repo

**Optional**

- [mongosh CLI](https://www.mongodb.com/try/download/shell), coupled with a coding agent like Claude Code or Codex, or the [MongoDB Compass GUI](https://www.mongodb.com/try/download/compass), to inspect the data manually.

- [Bun](https://bun.sh/) ≥ 1.1 and a [Google AI API key](https://aistudio.google.com/apikey) (`GOOGLE_API_KEY`), to run the harness. [ripgrep](https://github.com/BurntSushi/ripgrep) enables its `grep` tool.

Later guides introduce the other API keys when they need them. `.env.example` documents every variable.

## Installation

First, [fork the repository](https://github.com/iusztinpaul/building-agentic-systems/fork) under your own GitHub account. When you deploy to the cloud in later chapters, Prefect pulls the code from your fork. Then, clone it. All commands run from the repository root.

```bash
git clone https://github.com/<your-username>/building-agentic-systems.git && cd building-agentic-systems
cp .env.example .env   # the defaults already point at the local Docker stack
make memory-build      # builds the memory app (Python deps via uv)
direnv allow           # once, and again whenever .envrc changes
make harness-install   # optional: builds the harness (TypeScript deps via Bun)
```

`direnv` only works after you add its [hook](https://direnv.net/docs/hook.html) to your shell, e.g. `echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc`.

## Starting the local infrastructure

Point the environment to the local infrastructure and start it:

```bash
make env-local
make env-status   # must print the local target (.env)
make local-start
```

## The local stack behind `make local-start`

The whole local stack is baked into a single [docker-compose.yml](../docker-compose.yml) found at the repository root. Within it we have 5 services powered as different Docker images:

1. **mongodb** is the MongoDB document warehouse, a single-node replica set on port 27017, with a named volume so documents survive restarts.
2. **mongodb-init** is a one-shot container that after the replica set is online it creates the admin user, and exits.
3. **mongot** is MongoDB's search engine that provides the vector index, running along with the database. We will use it within the memory layer to index our data.
4. **prefect-server** is the Prefect control plane. It exposes the dashboard on port 4200 (accessible at http://127.0.0.1:4200/dashboard). It only orchestrates, it never executes the actual pipeline code.
5. **prefect-worker** is the executor, built by us as a new Docker image within [apps/memory/docker/Dockerfile](../apps/memory/docker/Dockerfile) that inherits from `python:3.14-slim`, installs our memory app within it via `uv`, and then kicks off with `uv run python -m tree.orchestrator` which serves all the Prefect deployments via the `serve()` Prefect function (explained in [Deploying Prefect](../chapters/ch03/03_deploying_prefect.md#serving-the-prefect-deployments)).

You can kick off the entire local infrastructure by running `make local-start`, which will call Docker Compose to do the heavy lifting. Running this will kick off the Prefect deployments within the `prefect-worker` Docker container. In case you want to run it directly locally, to avoid rebuilding the Docker image, you can also start the Prefect worker by running `make memory-serve-workflows`, which will run `uv run python -m tree.orchestrator` directly on the host. When doing so, just make sure to turn off the `prefect-worker` Docker container by commenting it out within the `docker-compose.yml` file or manually shutting it down.

Any key from [apps/memory/src/tree/config/default.yaml](../apps/memory/src/tree/config/default.yaml) can be overridden through a `TREE_<SECTION>__<KEY>` environment variable, such as `TREE_MEMORY__MODE=graphrag`. Set it where the worker runs, not where you type `make`: a `make memory-run-*` command only dispatches the run. Thus, export it in the shell running `make memory-serve-workflows` and restart it.

The `prefect-worker` image contains a copy of the code and of `default.yaml`. After you change either of them, rebuild it:

```bash
docker compose up -d --build prefect-worker
```

To stop everything, run `make local-stop`.

## First checks

**1. The database is reachable.** `make memory-check-db` connects with the credentials from `.env` and lists the document count of every collection. It exits non-zero on failure.

```bash
make memory-check-db
```

**2. The Prefect dashboard is up.** Open http://127.0.0.1:4200/dashboard. The Deployments tab lists the deployments served by the `prefect-worker` container.

**3. Your user exists.** Every document is tenant-scoped, so the pipelines need a user. `signup` is idempotent and makes the new user the current one.

```bash
make memory-signup USER_IDENTIFIER=pauliusztin@decodingai.com   # use YOUR OWN email
make memory-whoami                                              # prints the current user (id, identifier, name)
```

Set `TREE_USER_IDENTIFIER` in `.env` to the same email: the local MCP server (used by the harness and Claude Code) resolves the user from it.

Already signed up? Point the current user at an existing one with `make memory-set-current-user USER_IDENTIFIER=<email>` (or `USER_ID=<oid>`). Every `make memory-*` command runs as the current user. Pass `USER_IDENTIFIER=<email>` or `USER_ID=<oid>` to run one command as someone else.

**4. You can inspect the data.** Connect mongosh or MongoDB Compass with this connection string:

```
mongodb://tree:tree@localhost:27017/?directConnection=true&authSource=admin
```

![Inspecting the local database in MongoDB Compass](assets/0_0_0_mongodb_compass.png)

## QA and tests

Run them against the local environment (`make env-local`):

```bash
make help           # lists all root targets
make memory-help    # lists the memory app's targets
make harness-help   # lists the harness's targets
make tests          # unit suites of both apps; the harness half needs make harness-install first
make format-check && make lint-check && make pre-commit
```

## Next steps

To run the data pipeline, continue with [Running the data pipeline](../chapters/ch02/01_running_data_pipeline.md).
