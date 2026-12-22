---
name: verify-formally
description: "Check code that writes to MongoDB in several steps against every order of those steps, crashes included. Use after changing such code."
---

# Verify formally

Each subskill runs the **real functions** through every order of their database calls on a small graph. A code change is checked as is, with no model to update.

## Pick the subskills

List what you changed with `git diff --name-only main`, then read and run only the subskills that match. If none match, stop here: ordinary tests are enough.

| Subskill | Run it when you change | Guards against |
| --- | --- | --- |
| [Entity merge](entity-merge/SKILL.md) | `graph/review/core.py`, `graph/add_entity.py`, `graph/consolidation/dream.py`, `_apply_writes` in `pipeline.py`, or anything that writes `merged_into` or SAME_AS edges | Facts left on a merged-away entity, lost, or merged after a rejection |

Paths are relative to `apps/memory/src/tree/memory/`. Each subskill has its command, properties, open findings and scope.

## Read the result

A check takes under a minute and needs no database. Its last line is the verdict:

- `OK: only known findings`: the change broke nothing new. The subskill's open findings are still open bugs.
- `FAILED` with `NEW BREAK`: read the steps. Each is one database call, in order.
- `FAILED` with `no longer breaks`: the change fixed a finding in that scenario. Remove it from `known_findings` in the subskill's `scripts/check.py`, and from its `SKILL.md` once no scenario has it.
- `NotImplementedError`: the code uses a MongoDB operator that `scripts/memory_store.py` lacks. Add it, then run `--mongo`.

Add scenario names to the command to see their shortest failing order step by step.

A break is a real bug when each step is a call the code makes and nothing stops them from happening in that order. Otherwise the scenario or the store is wrong, so fix that. Never weaken a property or add a known finding to get to `OK`: a new finding needs the user's agreement.

- Good: "`NEW BREAK` in `confirm_crash_retry`: the audit edge is now stamped before the transfer, so a crash strands facts. I moved the stamp back."
- Bad: "Added `F5` to `known_findings` so the check passes."

## Change or add a subskill

Add one only where several writes can interleave or stop halfway, and a mistake silently damages data. Good: two updates to the same preference at once. Bad: a pure function, which a unit test covers.

1. Write `<area>/scripts/check.py`, which defines `CHECK` with the scenarios, properties and broken variants. Follow `entity-merge/scripts/check.py`. The scheduler, the in-memory database and the command line are shared, in `scripts/`.
2. Write `<area>/SKILL.md` with the command, properties, open findings, scope and coverage. Give it no frontmatter, so it stays part of this skill and doesn't load in every session.
3. Add its row to the table above. Leave this skill's description alone.

After any change to the scripts, run every subskill that uses them with each of these:

- `--broken` breaks a copy of the code in several ways and confirms that each property fails.
- `--mongo URI` replays every distinct write on a real MongoDB and compares the results. Use the local one only (`make env-status`). It creates its own database and drops it.
