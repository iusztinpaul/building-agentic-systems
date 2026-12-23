# Configuring hooks

This bonus guide runs your own shell commands around the harness's actions. It assumes the harness runs, as shown in [Running the harness](01_running_the_harness.md).

## 1. Where hooks live

The harness reads hooks from two files and runs the project's first:

- `./.tree/settings.json`: the project's hooks.
- `~/.tree/settings.json`: your hooks for every project.

## 2. An example

`matcher` narrows a tool hook to a tool and an argument prefix:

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

> **Gotcha.** A hook that runs for more than 5 seconds counts as a block.

## Next steps

To add observability, continue with [Chapter 7](../ch07/README.md).
