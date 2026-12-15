# The local stack

What `make local-start` runs on your machine, and how to apply your changes to it. You don't need this page to get started.

[docker-compose.yml](../docker-compose.yml) defines five services:

| Service | Role |
| :-- | :-- |
| `mongodb` | The database, on port 27017. Its data survives restarts |
| `mongodb-init` | Prepares the database for search, then exits |
| `mongot` | MongoDB's search engine, behind the text and vector indexes |
| `prefect-server` | Orchestrates the pipelines. Its dashboard is at http://127.0.0.1:4200/dashboard |
| `prefect-worker` | Runs the pipelines |

## Starting and stopping

Start everything:

```bash
make local-start
```

Stop everything, while keeping the data:

```bash
make local-stop
```

Check that everything works:

```bash
make check-setup
```

## After you change `.env`

Recreate the containers, so they load the new values:

```bash
make local-restart
```

## Rebuilding the worker

The `prefect-worker` image contains a copy of the code, of `sources/`, and of [`default.yaml`](../apps/memory/src/tree/config/default.yaml). After you change any of them, rebuild it, which ends with `Container tree-prefect-worker Started`:

```bash
docker compose up -d --build prefect-worker
```

To run the worker on your machine instead, without rebuilding the image, stop the container:

```bash
docker compose stop prefect-worker
```

Then, start the worker, which keeps running in that terminal:

```bash
make memory-serve-workflows
```

## Overriding the configuration

You can override any key from `default.yaml` with a `TREE_<SECTION>__<KEY>` environment variable, such as `TREE_MEMORY__MODE=graphrag`. Set it where the worker runs: `make memory-run-*` commands only dispatch the run.

## Switching users

Every `make memory-*` command runs as the current user. Print it (id, identifier, name):

```bash
make memory-whoami
```

Switch to another existing user:

```bash
make memory-set-current-user USER_IDENTIFIER=their-email@example.com
```

## Next steps

To browse the database or prepare for the later chapters, continue with [Optional tools](03_optional_tools.md).
