---
name: implement-issues
description: "Implement GitHub issues labeled `ready-for-agent`, one pull request per issue. Use when asked to implement an issue or to work through the issue queue."
---

# Implement issues

The commands are in [`docs/agents/issue-tracker.md`](../../../docs/agents/issue-tracker.md) and the labels in [`docs/agents/triage-labels.md`](../../../docs/agents/triage-labels.md).

1. **Pick.** For a named issue, read its body and comments. For the queue, run the queue command and take the first issue. Implement only an issue labeled `ready-for-agent`, unless the user tells you to take another one.
2. **Claim** the issue before the first edit, so that another session skips it.
3. **Implement** it on a new branch from the latest `main`, then run the verification cadence of [`AGENTS.md`](../../../AGENTS.md).
4. **Open a draft pull request.** Its description holds `Closes #<n>` and, for each acceptance criterion, the command you ran and its output.

## Rules

- **One issue, one branch, one pull request,** so that each issue merges or fails alone. For several issues, start one subagent per issue, each in its own worktree. Good example: issues 71 and 72 as two pull requests. Bad example: one pull request that closes both.
- **The acceptance criteria and the scope are the contract.** A gap you find on the way becomes a new issue through the `to-issues` skill. Good example: a new issue for a second bug in the same function. Bad example: fixing it in the same pull request.
- **Never weaken a criterion to pass.** If you cannot meet one, comment on the issue with what you established and what blocks you, replace `ready-for-agent` with `ready-for-human` or `needs-info`, and release the issue. Good example: "criterion 3 needs a Modal deploy, which this session cannot run". Bad example: a pull request that ticks the criterion with a mocked deploy.
