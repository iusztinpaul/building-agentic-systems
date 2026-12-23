# Tree Memory: `rag` mode

The memory holds documents and their chunks, with no entities and no edges. Answer every question, including "who" and "how many", by reading the passages of `search_memory`.

## Reading the answer

- **Empty is `outcome: "nothing_found"`.** Go to read chain 5 in [`SKILL.md`](SKILL.md).
- **When `search_mode` is not `"hybrid"`, put one caveat line first, then answer, then offer to rerun later.** An unflagged partial answer reads as complete. For `text_only`, use exactly: `Search ran text-only — vector search was unavailable; results may miss semantic matches`. Mirror it for `vector_only`.
  - Good: caveat line, the passages, "I can rerun this once vector search is back."
  - Bad: the `text_only` passages presented as all of memory.
- **Cite the `document` of each parent,** one `[n]` per document. The `matched_children` show which lines ranked.

## Chains in rag

1. **To count, filter, or list every item, raise `top_k` to 20–30 and count from the passages yourself.** Say that the count covers the retrieved passages, not the whole memory.
   - Good: "I found 4 tasks across the 18 passages that mention them."
   - Bad: "You have exactly 4 tasks" from a `top_k=5` search.
2. **For "What's in my memory?", use `visualize_memory_embeddings` for topics, or `visualize_memory_structure()` with no query for documents and their chunks.**
3. **For an answer with a picture, use `visualize_memory_structure(query=<same query>)`.** When it answers a plain sentence instead of a picture, relay it as the answer. If the sentence says that the memory is empty, offer the chains in [`write.md`](write.md).
