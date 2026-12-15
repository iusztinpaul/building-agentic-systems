"""``make memory-verify`` — the module-siloed end-to-end property verifier (task 202).

Ingests the pinned corpus (``verify.corpus``) into an isolated stack (its own
Prefect server, MongoDB database, tenant and Opik project), runs the pipeline
phases the selected modules need ONCE, then checks shape, data flow, interfaces,
indexes and retrieval, and reports cost and latency. A property verifier, not an
eval: it asserts lengths, presence, types and referential integrity — never the
exact values an LLM or a chunker produced.
"""
