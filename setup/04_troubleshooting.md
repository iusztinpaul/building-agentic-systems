# Troubleshooting

Start with the setup check. It finds the first thing that is broken and prints the command that fixes it:

```bash
make check-setup
```

## `command not found: uv`

Your terminal was open before you installed `uv`. Open a new one. If it still fails, go through [Installing the tools](01_installing_the_tools.md) again.

## `.env file is missing`

Create it, from the repository root:

```bash
cp .env.example .env
```

## `failed to connect to the docker API` or `Cannot connect to the Docker daemon`

Docker is installed, but not running. Open Docker Desktop and wait until it says it is running. On Linux, start it with:

```bash
sudo systemctl start docker
```

## `permission denied` from Docker, on Linux

Your user is not allowed to run Docker yet. Run this, then log out and back in:

```bash
sudo usermod -aG docker $USER
```

## `port is already allocated`

Another program uses a port the stack needs: `27017` (MongoDB), `27028` (search), or `4200` (Prefect). Usually, it's another MongoDB on your machine. Find it, replacing the port with the one from the error:

```bash
lsof -i :27017
```

Stop that program, then run `make local-start` again.

## `no space left on device`

The stack needs about 5 GB for its Docker images. See what takes up the space:

```bash
docker system df
```

Delete the cache of past builds, which is safe, as Docker recreates it when needed:

```bash
docker builder prune
```

## A container is not running

Read its last logs, replacing `prefect-worker` with the service from the `[FAIL]` line:

```bash
docker compose --profile local logs --tail 50 prefect-worker
```

Then, recreate the containers. Your data is kept:

```bash
make local-restart
```

## Starting from scratch

> **Warning:** This deletes everything in your local database: your user, your documents, and your memory.

```bash
docker compose --profile local down --volumes
```

Then, continue from [step 3 of the Quickstart](README.md#3-start-the-local-stack).

## Still stuck?

Ask in [GitHub Discussions](https://github.com/iusztinpaul/building-agentic-systems/discussions). Include your operating system, the command you ran, and the output of `make check-setup`. Don't paste your `.env`, as it holds your API keys.

## Next steps

Once `make check-setup` prints only `[OK]`, continue with [Chapter 1](../chapters/ch01/README.md).
