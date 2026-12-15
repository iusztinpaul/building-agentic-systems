# Base setup

Get the code running on your laptop, with no API keys and no GPU. This is the base every chapter builds on, not the whole system. Each chapter adds its own API keys, pipelines, and deployments.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in an empty folder or in your clone of this repository. It does the whole setup with you and checks that it works. To do it yourself, skip to [Before you start](#before-you-start).

```text
Set up the code of the book "Agent Engineering" on my machine and verify that it works:
https://github.com/iusztinpaul/building-agentic-systems

1. Clone the repository if I am not already in it.
2. Read docs/agents/guiding-readers.md, then follow it through "Before you start" and the
   "Quickstart" of setup/README.md.
3. Tell me what its "Next steps" says, without running it.
```

## Before you start

You need `git`, `make`, `uv`, and Docker. If you are missing any of them, or are not sure, go through [Installing the tools](01_installing_the_tools.md) first.

Keep about 10 GB of disk space free, and make sure Docker is running.

## Quickstart

Open a terminal and run these commands one at a time.

### 1. Get the code

```bash
git clone https://github.com/iusztinpaul/building-agentic-systems.git
```

Enter its folder. Run all the commands, from all the guides, from here:

```bash
cd building-agentic-systems
```

### 2. Create your configuration file

The defaults work as they are, so there is nothing to fill in yet. If you already have a `.env`, this keeps it:

```bash
cp -n .env.example .env
```

### 3. Start the local stack

This starts the database and the tools that run the pipelines, all inside Docker. The first run takes about 5 minutes, as it downloads and builds everything:

```bash
make local-start
```

Expected output, at the end, in any order:

```text
✔ Container tree-prefect-server Healthy
✔ Container tree-mongodb        Healthy
✔ Container tree-prefect-worker Started
✔ Container tree-mongot         Started
✔ Container tree-mongodb-init   Exited
```

`tree-mongodb-init` is meant to exit, as it only prepares the database for search.

### 4. Create your user

Every document you ingest belongs to a user. **Replace `your-email@example.com` with your own email** before you run the command. It stays on your machine:

```bash
make memory-signup USER_IDENTIFIER=your-email@example.com
```

Expected output, with your own email, after it installs the Python packages:

```text
Created user identifier=<your-email> id=<user-id>
Set current user -> id=<user-id>
```

### 5. Check that everything works

```bash
make check-setup
```

Expected output:

```text
[OK]   uv is installed
[OK]   Docker is running
[OK]   .env exists
[OK]   mongodb is running
[OK]   mongot is running
[OK]   prefect-server is running
[OK]   prefect-worker is running
[OK]   The database answers
[OK]   Prefect lists the pipelines
[OK]   Your user exists

Your setup works. Continue with chapters/ch01/README.md.
```

If you see a `[FAIL]`, run the fix printed under it, then run `make check-setup` again. [Troubleshooting](04_troubleshooting.md) covers the common problems.

## Next steps

To learn how to get the most out of this book, continue with [Chapter 1](../chapters/ch01/README.md).

When you are done for the day, stop everything. Your data is kept, and `make local-start` brings it back:

```bash
make local-stop
```

## When you need more

- [The local stack](02_the_local_stack.md): what runs in Docker, and how to apply your changes to it
- [Optional tools](03_optional_tools.md): browse the database, run the harness, or load `.env` into your terminal
- [Troubleshooting](04_troubleshooting.md): fixes for the common problems, and how to [get the latest code](04_troubleshooting.md#getting-the-latest-code)

## Questions?

Ask in [GitHub Discussions](https://github.com/iusztinpaul/building-agentic-systems/discussions).
