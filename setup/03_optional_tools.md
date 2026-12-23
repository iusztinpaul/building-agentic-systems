# Optional tools

You don't need any of these to get started. Come back when a chapter asks for one.

## Browsing the database

Install the [MongoDB Compass](https://www.mongodb.com/try/download/compass) app, or the [mongosh](https://www.mongodb.com/try/download/shell) command line tool. Then, connect with:

```text
mongodb://tree:tree@localhost:27017/?directConnection=true&authSource=admin
```

![Inspecting the local database in MongoDB Compass](assets/0_0_0_mongodb_compass.png)

## Bun for the harness

The harness, from Chapter 6, is a TypeScript app that runs on [Bun](https://bun.sh/) 1.1 or newer:

```bash
curl -fsSL https://bun.sh/install | bash
```

Optionally, install [ripgrep](https://github.com/BurntSushi/ripgrep#installation). The harness needs it only for its `grep` tool.

## direnv for the MCP clients and the cloud

The `make` commands read `.env` by themselves. [direnv](https://direnv.net/) also loads it into your terminal, for the programs you start without `make`. For example, Claude Code reads the credentials of the MongoDB MCP server from it.

1. [Install direnv](https://direnv.net/docs/installation.html).
2. [Add its hook to your shell](https://direnv.net/docs/hook.html). For zsh, the default on macOS:

    ```bash
    echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc
    ```

3. Open a new terminal in the repository and allow direnv to load it. The command prints `direnv: loading ...`. Run it again whenever `.envrc` changes:

    ```bash
    direnv allow
    ```

## Next steps

If something doesn't work, continue with [Troubleshooting](04_troubleshooting.md). Otherwise, skip to [Chapter 1](../chapters/ch01/README.md).
