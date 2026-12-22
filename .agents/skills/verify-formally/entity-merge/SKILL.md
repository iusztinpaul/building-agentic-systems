# Entity merge

Confirming a duplicate takes about ten separate MongoDB writes with no transaction. Dreams, reviewers and ingestion can run between them, and a process can die between them.

```bash
uv --directory apps/memory run python ../../.agents/skills/verify-formally/scripts/run.py entity-merge
```

| Property | Must hold | Harm when it breaks |
| --- | --- | --- |
| `nothing_stranded` | No fact stays attached to a person who was merged away. | The surviving person no longer shows the fact directly, and confirming the pair again doesn't move it. |
| `review_matches_graph` | A confirmed pair is merged, and a rejected pair is not. | The audit trail says "not a duplicate" about two people who were merged. |
| `no_fact_lost` | Every mention keeps its edge and its sources. | A fact or its provenance is gone for good. |

`no_fact_lost` is checked in every state, the other two once every caller has finished.

## Open findings

| Id | What happens | Scenarios |
| --- | --- | --- |
| F1 | One dream merges Bob into Anna, then Cleo into Bob, who is already merged away. Cleo's facts end up on Bob. | `dream_chain` |
| F2 | Bob was merged into Anna, and a new document mentions "Bob". The search flags Anna instead of auto-merging, so the document is attached to the merged-away Bob. | `ingest_after_confirm`, `ingest_during_confirm` |
| F3 | A reject lands after a confirm has merged the pair but before it is recorded, or after a crash at that point. The pair ends up merged and marked rejected. | `crash_then_reject`, `confirm_and_reject_at_once` |
| F4 | Two reviewers confirm Anna = Bob and Bob = Cleo at the same time. Facts end up on Bob, or lose part of their sources. | `overlapping_confirms_at_once` |

## Scope

An `OK` covers up to three people, two mentions each, two callers and two crashes, in the scenarios that `scripts/check.py` lists. It assumes that one single-row write is atomic and that a `find` returns one consistent snapshot, which holds here for up to 101 edges per person.

Not covered:

- The vector search, replaced by one read that flags the other person while that person isn't merged away.
- Auto-merge during ingestion, the `merge_properties` and `keep_aliases` strategies, and the `sources` and `aliases` caps.
- Facts between two people in the pair, aliases, and the dream's sweep and supersession.
- A confirm that crashes after moving facts but before the merge is marked, and is then rejected. The facts stay moved, and no property checks it.

## Coverage

| File in `apps/memory/src/tree/memory/` | Functions the check runs |
| --- | --- |
| `graph/review/core.py` | `review_duplicate`, `_handle_confirm`, `_handle_reject`, `_decide_winner`, `_transfer_edges` |
| `graph/add_entity.py` | `add_entity`, `_upsert_node`, `_apply_merge`, `_merge_keep_primary`, `_upsert_pending_same_as_edge` |
| `graph/consolidation/dream.py` | `_apply_dream_decisions` |
| `pipeline.py` | `_apply_writes`, `_dispatch_entity_write`, `_build_edge_op` |

Last confirmed at commit `740f3e5`. To see what changed since:

```bash
git diff 740f3e5 -- apps/memory/src/tree/memory/graph/review/core.py apps/memory/src/tree/memory/graph/add_entity.py apps/memory/src/tree/memory/graph/consolidation/dream.py apps/memory/src/tree/memory/pipeline.py
```

If the diff adds a caller, a write to `merged_into` or a SAME_AS edge, or a new merge path, add a scenario for it. Move the commit forward only after you confirm that the scenarios and this page describe the code at the new commit.
