# Base setup

Set up the base every chapter builds on: the tools, the environment, and the local Docker stack. It does not set up the whole system. Each chapter adds its own API keys, pipelines, and deployments.

## Prerequisites

**Required**

- [Python 3.14+](https://www.python.org/) and [uv](https://docs.astral.sh/uv/)
- [Docker](https://www.docker.com/) and Docker Compose
- [GNU Make](https://www.gnu.org/software/make/)
- [direnv](https://direnv.net/), to export the active environment into every shell inside the repo. Add its [hook](https://direnv.net/docs/hook.html) to your shell, e.g. `echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc`

**Optional**

- [mongosh CLI](https://www.mongodb.com/try/download/shell) or the [MongoDB Compass GUI](https://www.mongodb.com/try/download/compass), to inspect the data
- [Bun](https://bun.sh/) ≥ 1.1 and a [Google AI API key](https://aistudio.google.com/apikey) (`GOOGLE_API_KEY`), to run the harness. [ripgrep](https://github.com/BurntSushi/ripgrep) enables its `grep` tool

Later guides introduce the other API keys when they need them. `.env.example` documents every variable.

## Installation

[Fork the repository](https://github.com/iusztinpaul/building-agentic-systems/fork) under your own GitHub account, as Prefect Cloud pulls the code from your fork in later chapters. Then, clone it:

```bash
git clone https://github.com/<your-username>/building-agentic-systems.git && cd building-agentic-systems
```

Run all the commands, from all the guides, from the repository root.

Create your `.env` file. Its defaults already point at the local Docker stack:

```bash
cp .env.example .env
```

Let direnv load it, which prints `direnv: loading ...`. Run it again whenever `.envrc` changes:

```bash
direnv allow
```

Install the memory app. It ends with the list of installed Python packages:

```bash
make memory-build
```

Optionally, install the harness. It ends with `<n> packages installed`:

```bash
make harness-install
```

## Starting the local infrastructure

Point the environment to the local infrastructure:

```bash
make env-local
```

Expected output:

```text
Env target: local (.env)
```

Start it. The first run takes about 5 minutes, as it builds the worker's image:

```bash
make local-start
```

Expected outcome: `docker ps` lists four running containers: `tree-mongodb`, `tree-mongot`, `tree-prefect-server`, and `tree-prefect-worker`.

## The local stack behind `make local-start`

[docker-compose.yml](../docker-compose.yml) defines five services:

| Service | Role |
| :-- | :-- |
| `mongodb` | The database, on port 27017. Its data survives restarts |
| `mongodb-init` | Creates the admin user, then exits |
| `mongot` | MongoDB's search engine, behind the text and vector indexes |
| `prefect-server` | Orchestrates the pipelines. Its dashboard is at http://127.0.0.1:4200/dashboard |
| `prefect-worker` | Runs the pipelines |

The `prefect-worker` image contains a copy of the code, of `sources/`, and of [`default.yaml`](../apps/memory/src/tree/config/default.yaml). After you change any of them, rebuild it, which ends with `Container tree-prefect-worker Started`:

```bash
docker compose up -d --build prefect-worker
```

After you change only `.env`, recreate the containers. `docker ps` must list all four again:

```bash
make local-restart
```

To run the worker on your machine instead, without rebuilding the image, stop the container with `docker compose stop prefect-worker` and run `make memory-serve-workflows`. It keeps running in that terminal.

You can override any key from `default.yaml` with a `TREE_<SECTION>__<KEY>` environment variable, such as `TREE_MEMORY__MODE=graphrag`. Set it where the worker runs: `make memory-run-*` commands only dispatch the run.

To stop everything, while keeping the data. `docker ps` must list no `tree-*` containers:

```bash
make local-stop
```

## First checks

**1. The database is reachable.**

```bash
make memory-check-db
```

Expected output, as the database is still empty:

```text
Checking MongoDB connectivity: mongodb://localhost:27017 (user=tree)
Ping OK.
Databases: admin, config, local
Database 'tree' has no collections.
```

**2. The Prefect dashboard is up.** Open http://127.0.0.1:4200/dashboard. The **Deployments** tab must list `data-etl-worker`, `memory-extract-etl-worker`, `offline-pipeline`, and `online-pipeline`.

**3. Your user exists.** Every document belongs to a user. Sign up with **your own email**:

```bash
make memory-signup USER_IDENTIFIER=pauliusztin@decodingai.com
```

Expected output:

```text
Created user identifier=pauliusztin@decodingai.com id=<user-id>
Set current user -> id=<user-id>
```

Set `TREE_USER_IDENTIFIER` in `.env` to the same email, as the local MCP server reads the user from it.

Every `make memory-*` command runs as the current user. Print it (id, identifier, name):

```bash
make memory-whoami
```

To switch to another existing user, run `make memory-set-current-user USER_IDENTIFIER=<email>`.

**4. You can inspect the data.** Connect mongosh or MongoDB Compass with this connection string:

```text
mongodb://tree:tree@localhost:27017/?directConnection=true&authSource=admin
```

![Inspecting the local database in MongoDB Compass](assets/0_0_0_mongodb_compass.png)

## QA and tests

Run them only on the local environment (`make env-local`).

List every command. `make memory-help` and `make harness-help` list the ones of each app:

```bash
make help
```

Run the unit tests of both apps, in about 2 minutes. Both suites must end with no failures:

```bash
make tests
```

Run the format and lint checks. Every check must print `Passed` or `Skipped`:

```bash
make format-check && make lint-check && make pre-commit
```

## Next steps

To run the data pipeline, continue with [Running the data pipeline](../chapters/ch02/01_running_data_pipeline.md).
