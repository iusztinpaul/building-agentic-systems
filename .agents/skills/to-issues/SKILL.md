---
name: to-issues
description: "Turn a plan, a bug report or the current conversation into GitHub issues that an agent can implement. Use when asked to file, write, split or triage issues."
disable-model-invocation: true
---

# To issues

The commands are in [`docs/agents/issue-tracker.md`](../../../docs/agents/issue-tracker.md) and the labels in [`docs/agents/triage-labels.md`](../../../docs/agents/triage-labels.md).

1. **Gather.** Work from the conversation, a plan file of pstack's Multi-phase plan playbook, or the referenced issue with its comments. Reproduce a bug report before you write it up. If you cannot, label it `needs-info` and comment with what you established and the specific questions left.
2. **Slice.** Split the work into issues that each fit one pull request, and give each issue the issues that block it. In a pstack plan, each pull request section is one issue and the dependency graph gives the blockers.
3. **Draft** each issue with the template below.
4. **Show the list to the user and wait for approval,** as the repository is public and an issue cannot be deleted. Show the title, the blockers and what each issue delivers.
5. **Publish** the blockers first, so that each later issue can point at a real number. Label each issue with its category and its state.

## Slices

Each issue cuts through every layer that the behaviour needs and ends in a check, so that it can merge on its own. Good example: "Ingest X posts through the X scraper", with the fetch, the document mapping and a test. Bad example: "Add the X config keys", which changes nothing that a user can observe.

## Template

```markdown
## Problem

What is wrong or missing, as its user sees it, with the command that shows it.

## Scope

- The behaviour to build.

Out of scope: what looks related and must stay untouched.

## Acceptance criteria

- [ ] A command or a result that passes or fails.
```

- **Every acceptance criterion passes or fails,** as the agent stops when all of them pass. Good example: `query_terms("1, 2") == ["1", "2"]`. Bad example: "the tokenizer handles numbers correctly".
- **Name behaviour, symbols and commands, never line numbers,** as the issue may wait for weeks while the code moves. Good example: "`TOKEN_PATTERN` splits `1,000` into `1` and `000`". Bad example: "fix the regex on line 42".
- **Paste no keys, connection strings or private data,** as anyone can read the issue.
