# The local stack

This page lists what `make local-start` runs on your machine and shows how to apply your changes to it. You don't need it to get started. To start, check, and stop the stack, see [Base setup](README.md).

[docker-compose.yml](../docker-compose.yml) defines five services:

| Service | Role |
| :-- | :-- |
| `mongodb` | The database, on port 27017. Its data survives restarts |
| `mongodb-init` | Prepares the database for search, then exits |
| `mongot` | MongoDB's search engine, behind the text and vector indexes |
| `prefect-server` | Orchestrates the pipelines. Its dashboard is at http://127.0.0.1:4200/dashboard |
| `prefect-worker` | Runs the pipelines |

## After you change `.env`

Recreate the containers, so they load the new values:

```bash
make local-restart
```

## Rebuilding the worker

The `prefect-worker` image contains a copy of the code, of `sources/`, and of [`default.yaml`](../apps/memory/src/tree/config/default.yaml). After you change any of them, rebuild it. The output ends with `Container tree-prefect-worker Started`:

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

You can override any key from `default.yaml` with a `TREE_<SECTION>__<KEY>` environment variable, such as `TREE_MEMORY__MODE=graphrag`. Set it where the worker runs, as the `make memory-run-*` commands only dispatch the run.

## Switching users

The `make memory-*` commands run as the current user. Print it:

```bash
make memory-whoami
```

Switch to another existing user:

```bash
make memory-set-current-user USER_IDENTIFIER=their-email@example.com
```

## Next steps

To browse the database or prepare for the later chapters, continue with [Optional tools](03_optional_tools.md).
