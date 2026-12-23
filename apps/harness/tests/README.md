# Harness tests

`tests/unit/` mirrors `src/`, so the tests of `src/foo/bar.ts` live in `tests/unit/foo/bar.test.ts`. Shared fakes and setup live in `tests/helpers/`.

## Rules

- Tests must pass without any setup: no local stack, no `GOOGLE_API_KEY`, and no `ripgrep`. If a test needs a real subprocess, use a POSIX command such as `echo`.
- Pass fakes in as arguments, as `SlashActions.listSessions` and `McpConnectDeps` allow. Don't use `mock.module`, because Bun's module mocks are global and leak into other test files.
- Write parametrized tests with `test.each`.
- Create temporary directories with `mkTmpDir`, which deletes them after each test.

## Running the tests

Run all of them from the repository root:

```bash
make harness-tests
```

Rerun them on every change:

```bash
make harness-test-watch
```

From `apps/harness/`, run a single file:

```bash
bun test tests/unit/permissions/policy.test.ts
```

Or run only the tests whose name matches a pattern:

```bash
bun test --test-name-pattern "matches prefix"
```
