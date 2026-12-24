---
name: implement-issues
description: "Implement GitHub issues labeled `ready-for-agent` with pstack, one pull request per issue. Use when asked to implement an issue or to work through the issue queue."
---

# Implement issues

This skill picks and reports the work, and the pstack plugin implements it. If pstack is not installed, stop and say so.

The commands are in [`docs/agents/issue-tracker.md`](../../../docs/agents/issue-tracker.md) and the labels in [`docs/agents/triage-labels.md`](../../../docs/agents/triage-labels.md).

1. **Pick.** For a named issue, read its body and comments. For the queue, run the queue command. Implement only an issue labeled `ready-for-agent`, unless the user tells you to take another one.
2. **Claim** each issue before its first edit, so that another session skips it.
3. **Implement** under pstack's `poteto-mode` skill. Its goal is the issue's Problem and its bar is the issue's acceptance criteria. A `bug` issue runs the Bug fix playbook and any other issue runs the Feature playbook. Several issues run the Autopilot-stack playbook, with one owner per issue, which stops at verified pull requests and never merges.
4. **Open the pull request** with pstack's Opening a PR playbook, changed as below.

## Pull request

- **Open it as a draft,** which overrides pstack's rule to open it ready. Taking a pull request out of draft starts the end-to-end verification of [`AGENTS.md`](../../../AGENTS.md), so the user chooses that moment.
- **The verification cost comes first,** above `## Why`, in the format of [`AGENTS.md`](../../../AGENTS.md#verification-cadence).
- **`## Why` ends with `Closes #<n>`,** so that the merge closes the issue.
- **`## Verification` holds one line per acceptance criterion,** with the command you ran and its result. Good example: "`make memory-tests`: 2285 passed, with the new `test_comma_grouped_number`". Bad example: "all criteria met".

## Rules

- **One issue, one branch, one pull request,** so that each issue merges or fails alone. Good example: issues 71 and 72 as two pull requests. Bad example: one pull request that closes both.
- **The acceptance criteria and the scope are the contract.** A gap you find on the way becomes a new issue through the `to-issues` skill. Good example: a new issue for a second bug in the same function. Bad example: fixing it in the same pull request.
- **Never weaken a criterion to pass.** If you cannot meet one, comment on the issue with what you established and what blocks you, replace `ready-for-agent` with `ready-for-human` or `needs-info`, and release the issue. Good example: "criterion 3 needs a Modal deploy, which this session cannot run". Bad example: a pull request that ticks the criterion with a mocked deploy.
