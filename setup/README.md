# Base setup

Get the code running on your laptop, with no API keys and no GPU. This is the base every chapter builds on, not the whole system. Each chapter adds its own API keys, pipelines, and deployments.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in an empty folder or in your clone of this repository. It does the whole setup with you and checks that it works. To do it yourself, skip to [Before you start](#before-you-start).

```text
Set up the code of the book "Agent Engineering" on my machine and verify that it works:
https://github.com/iusztinpaul/building-agentic-systems

1. Clone the repository if I am not already in it, then read setup/README.md and
   setup/01_installing_the_tools.md.
2. Check my operating system, my free disk space, and which of the tools I already have.
   Tell me what is missing and ask me before installing anything. If a command needs my
   password or a click in an app, stop and let me do it.
3. Follow the Quickstart of setup/README.md step by step. Before each command, tell me in
   one sentence what it does. If .env already exists, keep it and don't overwrite it.
4. Ask me for the email to create my user with. Don't make one up.
5. Run make check-setup. If it prints a [FAIL], apply the fix printed under it, or look it
   up in setup/04_troubleshooting.md, and run it again until every line is [OK].
6. Stay on the local environment. Never print the contents of .env, and never delete my
   Docker containers, volumes, or data without asking me.
7. At the end, show me the output of make check-setup, tell me how to stop and restart the
   stack, and point me to chapters/ch01/README.md.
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

The defaults work as they are, so there is nothing to fill in yet:

```bash
cp .env.example .env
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

`tree-mongodb-init` is meant to exit, as it only creates the database's admin user.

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

Continue with [Chapter 1](../chapters/ch01/README.md#getting-the-most-out-of-this-book), which explains how to get the most out of this book. Then, you ingest your first documents in [Chapter 2](../chapters/ch02/README.md).

When you are done for the day, stop everything. Your data is kept, and `make local-start` brings it back:

```bash
make local-stop
```

## When you need more

- [The local stack](02_the_local_stack.md): what runs in Docker, and how to apply your changes to it
- [Optional tools](03_optional_tools.md): browse the database, run the harness, or load `.env` into your terminal
- [Troubleshooting](04_troubleshooting.md): fixes for the common problems

## Questions?

Ask in [GitHub Discussions](https://github.com/iusztinpaul/building-agentic-systems/discussions).
