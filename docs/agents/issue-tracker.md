# Issue tracker

Agent tasks live as GitHub issues in this repository. A task that exists only in a chat is lost when the session ends.

Run every operation with `gh api`, which fills `{owner}` and `{repo}` inside a clone. `<n>` is an issue number.

| Operation | Command |
|---|---|
| Create | `gh api repos/{owner}/{repo}/issues -f title="<title>" -F body=@<file> -f "labels[]=<category>" -f "labels[]=<state>"` |
| Read | `gh api repos/{owner}/{repo}/issues/<n>`, then `gh api repos/{owner}/{repo}/issues/<n>/comments` |
| Comment | `gh api repos/{owner}/{repo}/issues/<n>/comments -f body="<text>"` |
| Add a label | `gh api repos/{owner}/{repo}/issues/<n>/labels -f "labels[]=<label>"` |
| Remove a label | `gh api -X DELETE repos/{owner}/{repo}/issues/<n>/labels/<label>` |
| Claim | `gh api repos/{owner}/{repo}/issues/<n>/assignees -f "assignees[]=$(gh api user --jq .login)"` |
| Release | `gh api -X DELETE repos/{owner}/{repo}/issues/<n>/assignees -f "assignees[]=$(gh api user --jq .login)"` |
| Block `<n>` by `<blocker>` | `gh api repos/{owner}/{repo}/issues/<n>/dependencies/blocked_by -F issue_id=$(gh api repos/{owner}/{repo}/issues/<blocker> --jq .id)` |
| Reject | Comment the reason, then `gh api -X PATCH repos/{owner}/{repo}/issues/<n> -f state=closed -f state_reason=not_planned` |

The labels are in [`triage-labels.md`](triage-labels.md).

## The queue

The queue holds the issues that an agent can start now: open, labeled `ready-for-agent`, unassigned, and with every blocker closed. It lists the oldest first.

```bash
gh api 'repos/{owner}/{repo}/issues?state=open&labels=ready-for-agent&sort=created&direction=asc&per_page=100' --jq '.[] | select(.pull_request | not) | select((.assignees | length) == 0 and .issue_dependencies_summary.blocked_by == 0) | "#\(.number) \(.title)"'
```
