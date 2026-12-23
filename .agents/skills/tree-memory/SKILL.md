---
name: tree-memory
description: "Query, explore, and write to Tree's memory through its MCP server (rag or graphrag mode)."
argument-hint: <natural language query or instruction>
disable-model-invocation: true
---

# Tree Memory

Each tool of the `tree-memory` MCP server describes what it takes and returns. This skill says which tools to chain, in what order, and why.

The query or instruction to run is: $ARGUMENTS

If no arguments are provided, ask the user what they want to know or do with Tree's memory.

## Steps

1. **Find the mode.** The tool list tells you. Without `query_memory`, the mode is `rag`, so read [`rag.md`](rag.md). With it, the mode is `graphrag`, so read [`graphrag.md`](graphrag.md).
2. **Pick the chain.** To read or see memory, use the read chains below plus the mode file. To add to memory, read [`write.md`](write.md).
3. **Run it to a checkable end.** A read is done when every claim carries an `[n]` that resolves in the References list, or you gave the no-hits answer of read chain 5. A write is done when you reported the receipt of every source.

## Read chains

1. **Answer every question from `search_memory` first, never from `search_web`.** The user asked their memory, and a web answer reads as something they stored. "Pull this page into memory" is a write, not a question, so use [`write.md`](write.md) chain 3.
   - Good: "what did I decide about Modal?" → `search_memory("Modal decision")`.
   - Bad: the same question → `search_web("Modal")`.
2. **Split a multi-topic question into one `search_memory` call per topic, in parallel.** One embedding of two topics lands between both and ranks neither well.
   - Good: "what do I know about Prefect limits and Voyage pricing?" → `search_memory("Prefect deployment limits")` + `search_memory("Voyage AI embedding pricing")`.
   - Bad: `search_memory("Prefect limits and Voyage pricing")`.

   **Then drop duplicates by `parent_id` (in graphrag, the row's `_id`) before you read or cite.** A passage kept twice counts twice and splits one source across two numbers.
   - Good: both queries return parent `66f1…a2` → read it once, cite it as `[1]` under both topics.
   - Bad: the same passage summarised twice, cited as `[1]` and `[3]`.
3. **Pass `top_k=5` per query (in graphrag, also `max_results=5`), then cite only the passages that answer the question.** Only count and list questions raise it, as the mode file says. The server already drops irrelevant hits. Never threshold the returned `score`, as it is a rank-fusion score (max ≈ 0.033), not a similarity.
   - Good: `search_memory("Modal cold starts", top_k=5)` → 2 of the 5 passages answer → cite those 2.
   - Bad: dropping every passage with `score < 0.85`, which drops all of them.
4. **Make at most 3 reader calls per topic, each from a new angle:** different entities or a different framing. In graphrag, `search_memory`, `query_memory`, and `deep_search_memory` count together. A synonym returns the same results. Stop as soon as the answer is covered.
   - Good: `"Prefect deployment slots"` → `"free-tier limit five deployments"`.
   - Bad: `"Prefect deployment slots"` → `"Prefect deployment slot"`, or two more calls "to be thorough" after the first one answered.
5. **With no hits, retry once from a new angle. Then answer exactly `I don't know. I couldn't find anything.`, name the queries you ran, and offer `search_web`. Search the web only on a yes.** No hits means an empty answer, which the mode file describes, or no passage that answers. An answer stitched from unrelated passages or general knowledge is a hallucination. In a multi-topic question, answer the topics that hit and give this line for the others.
   - Good: two empty searches → "I don't know. I couldn't find anything. I searched "sourdough starter decision" and "bread baking notes". Want me to search the web with `search_web`?" → yes → `search_web` → `scrape_web` → answer citing the URLs → offer to keep the useful pages ([`write.md`](write.md)).
   - Bad: answering from general knowledge, or calling `search_web` before the user says yes.
6. **For an answer with a picture, reuse the same `query` in the visual call,** so the picture shows the passages you quoted.
   - Good: `search_memory("Modal cold starts")`, then the mode's picture call with `"Modal cold starts"`.
   - Bad: a picture of the whole memory next to an answer about one topic.
7. **Never guess a cluster's topic from its label.** To say what a cluster holds, read its chunks.
   - Good: "what's in Cluster 2?" → `visualize_memory_embeddings(query=<the user's topic>)` or a `search_memory` on the user's own words.
   - Bad: "Cluster 2 is about Prefect".
8. **Relay the map's `don’t have a 2D embedding` warning verbatim, as the first line of the answer.** The map under-reports, or is missing when no clustering run exists. Offer to run `make memory-run-clustering-pipeline`.

If a `graphs://` link expired, run the visual tool again once.

## Answer format

**Write one answer in your own words, cite every claim inline with `[n]`, and end with a References list.** Number the sources in order of first citation. Use one number per memory document or web URL, and reuse it for every claim from that source. Drop `(<date>)` when it is unknown.

```
Modal cold starts dropped to about 2 s once memory snapshots were enabled [1]; the Prefect worker relies on that [2].

References
[1] Modal deployment notes — https://example.com/modal-notes (2026-09-12)
[2] Prefect worker setup — file:///notes/prefect.md (2026-08-30)
```

Bad: a dump of the passages grouped by document, or a claim with no `[n]`.

## Errors

When a tool answers `{"error_type", "retryable", "message"}`, act on `retryable`. If `true`, retry the same call once, then relay `message` and end the chain. If `false`, change the input, or relay `message` and end the chain, as the next step would work from missing data. Never retry a `configuration_error`. Its `message` says what the user or the operator must fix.
