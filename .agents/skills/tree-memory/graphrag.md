# Tree Memory: `graphrag` mode

The memory is a knowledge graph: documents, chunks, extracted entities (people, organizations, events, tasks, preferences, …), and the edges between them. The readers answer rows tagged `kind: "node"` or `kind: "edge"`.

**Empty is `[]`** from `search_memory` and `query_memory`, or `No results found.` from `deep_search_memory`. Go to read chain 5 in [`SKILL.md`](SKILL.md).

## Read chains in graphrag

1. **Pick the first reader by question shape, then escalate.**

   | Question | Start with | Escalate to |
   |---|---|---|
   | Open-ended, semantic, unsure | `search_memory` | `deep_search_memory` when the answer clearly spans more than the 5 returned rows |
   | Count, filter, aggregate, exact lookup | `query_memory` | `search_memory` when the aggregate comes back empty, as the generated pipeline may have filtered on the wrong field |
   | "Summarise what's in my memory" | `query_memory` (counts by type) | `search_memory` for the details a count points at |
   | "Show me how X connects" / "show me the graph" | `visualize_memory_structure` (with `query` for X, none for the whole graph) | `search_memory` on the nodes the picture surfaces |

   - Good: "how many open tasks?" → `query_memory` → an aggregate row (e.g. a count of 4) → answer.
   - Bad: `search_memory("tasks")`, then counting the 10 returned rows.
2. **After `deep_search_memory`, scan each entry's `context` in the index, then fetch only what you need.**
   - Local server: `Read` `<directory>/<file>` for the chosen entries.
   - Deployed server: the files are on the remote host. Answer from the `context` lines, or run `search_memory` on the entity names they mention.
   - Bad: reading every file in the index.
3. **For an answer with a picture, pass `visualize=true` on the same reader call.** Drop it for counting questions, as an aggregate cannot be drawn. If the answer ends with `Visualization skipped`, relay the rows.
4. **If the picture's summary line says `0 nodes, 0 edges`, tell the user nothing matched.**
5. **When preferences or facts conflict, follow `superseded_by`, which points from new to old, and present the newer node.** Mention the older one only as history.

## Write → Read in graphrag

**After ingests, entity dedup may flag near-duplicate pairs.** When the user ingested several sources, or the answers show two nodes for one person or thing ("Paul" and "Paul Iusztin"), offer the review loop:

1. Run `review_list_pending` and show each pair with both names, `entity_type`, and `similarity_score`.
2. Act on each pair only on the user's explicit decision, with the user's identifier as `reviewed_by`. `review_confirm` merges the pair. `review_reject` marks it as a false positive for good.
3. Run `review_list_pending` again to confirm that the queue shrank. An `invalid_state` error means the pair was already decided, so list again.

- Good: list 3 pairs → user confirms 2, rejects 1 → the new list shows 0.
- Bad: confirming every pair above 0.9 similarity without asking.

## Provenance

Group rows by node type and lead with the relationship the user asked about. `related_to` edges carry the specific relation in `semantic_type`. Cite the document each claim's rows came from, by its `title` and `source_uri`.
