# Contributing

## Repo layout

This is a monorepo — see [`README.md`](README.md#repo-layout) for the layout and [Base setup](setup/README.md) for the installation.

## Development workflow

We accept fixes to the code and the guides, not features that extend the chapters' code. For ideas, open a [discussion](https://github.com/iusztinpaul/building-agentic-systems/discussions).

1. Branch off `main`: `git checkout -b fix/my-fix` (or `docs/...`).
2. Work inside the app that owns the change — memory code goes in `apps/memory/src/`, harness code in `apps/harness/src/`.
3. Run targets via the root Makefile — `make help` lists them (see [QA and tests](#qa-and-tests)).
4. Before committing: `make memory-format-fix && make memory-lint-fix && make pre-commit`.
5. Open a PR against `main`. CI runs format, lint, and tests (`.github/workflows/ci.yml`).

The development workflow, test conventions, and design rules live in [`AGENTS.md`](AGENTS.md).

## QA and tests

Run them only on the local environment (`make env-local`), with [Bun](setup/03_optional_tools.md#bun-for-the-harness) and both apps installed:

```bash
make memory-build && make harness-install
```

Run the unit tests of both apps, in about 2 minutes. Both suites must end with no failures:

```bash
make tests
```

Run the format and lint checks. Every check must print `Passed` or `Skipped`:

```bash
make format-check && make lint-check && make pre-commit
```

## One-time local setup

After cloning, tell git to ignore the monorepo-restructure commit in `blame` output so line authorship reflects the original authors:

```bash
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

## Editor settings

`.editorconfig` defines indent / line-ending / trailing-whitespace rules per file type. VS Code, JetBrains IDEs, and Zed read it natively; Vim / Emacs need a plugin. No manual setup beyond opening the repo.
