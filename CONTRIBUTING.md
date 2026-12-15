# Contributing

We accept fixes to the code and the guides, not new features. The [README](README.md#questions-feedback-and-contributing) explains why, and where to post questions and ideas.

## Sending a fix

1. Fork the repository and go through [Base setup](setup/README.md) in your clone.
2. Create a branch off `main`, such as `fix/my-fix` or `docs/my-fix`.
3. Make the change. [Repo layout](README.md#repo-layout) shows where everything lives, and [`AGENTS.md`](AGENTS.md) holds the design and documentation rules, for people and agents alike.
4. [Run the checks](#running-the-checks).
5. Open a pull request against `main`.

## Running the checks

If you changed only docs, this is the only check you need:

```bash
make pre-commit
```

For code changes, install [Bun](setup/03_optional_tools.md#bun-for-the-harness) and the packages of both apps once:

```bash
make memory-build && make harness-install
```

Then, run the same checks as the CI, on the local environment:

```bash
make format-check && make lint-check && make typecheck && make tests
```
