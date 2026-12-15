# Configuring hooks

An optional guide for Chapter 6 on running your own shell commands around the harness's actions. It assumes the harness runs, as shown in [Running the harness](01_running_the_harness.md).

## 1. Where hooks live

Hooks are read from two files, and the project file runs first:

- `./.tree/settings.json`: the project's hooks.
- `~/.tree/settings.json`: your hooks for every project.

## 2. An example

Each of the four events takes a list of hooks. `matcher` narrows a tool hook to a tool and an argument prefix:

```json
{
  "hooks": {
    "PreToolUse":       [ { "matcher": "bash:rm ",    "command": "./scripts/deny-rm.sh" } ],
    "PostToolUse":      [ { "matcher": "edit:./src/", "command": "./scripts/audit-edit.sh" } ],
    "UserPromptSubmit": [ { "command": "./scripts/rewrite-prompt.sh" } ],
    "Stop":             [ { "command": "echo 'session ended' >> ~/tree-activity.log" } ]
  }
}
```

## 3. What a hook can do

A hook receives the event as JSON on stdin.

- **Block the call** by exiting non-zero, or by printing `{ "decision": "block", "reason": "..." }`.
- **Rewrite the prompt**, from `UserPromptSubmit` only, by printing `{ "prompt": "..." }`.

> **Gotcha.** A hook has 5 seconds. A hook that times out counts as a block.

## Next steps

To add observability, continue with [Chapter 7](../ch07/README.md).
