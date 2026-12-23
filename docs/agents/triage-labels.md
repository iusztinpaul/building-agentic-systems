# Triage labels

An open issue carries one category label and at most one state label. An issue without a state label is not triaged yet.

| Category label | Meaning |
|---|---|
| `bug` | Something is broken. |
| `enhancement` | A new feature or an improvement. |
| `documentation` | A change to the guides or to the agent-facing docs only. |

| State label | Meaning |
|---|---|
| `needs-info` | Waiting on the reporter. A comment lists what is established and the questions left. |
| `ready-for-agent` | An agent can finish it without a person. |
| `ready-for-human` | It needs a person. A comment says why. |

Apply `ready-for-agent` only when every acceptance criterion is a check that the agent can run itself, as nobody answers questions during the run. Good example: "`make memory-tests` passes with a new test for comma-grouped numbers". Bad examples: "pick the better of the two layouts" (a judgment call), "deploy to Modal and confirm the endpoint" (outside access).

A rejected issue is closed as not planned, with a comment that gives the reason.
