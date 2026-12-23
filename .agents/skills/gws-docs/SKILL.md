---
name: gws-docs
description: "Read and write Google Docs."
disable-model-invocation: true
---

# Google Docs (v1)

Before you start, read `../gws-shared/SKILL.md` for auth, global flags, and security rules. If it is missing, run `gws generate-skills` to create it.

```bash
gws docs <resource> <method> [flags]
```

- To append text to a document, use [`+write`](../gws-docs-write/SKILL.md).
- For everything else, use the `documents` resource: `get`, `create`, or `batchUpdate`. `create` uses only the title and ignores any content. `batchUpdate` applies all of its requests, or none if one is invalid.

Before you call a method, inspect it, and build `--params` and `--json` from its schema:

```bash
# Browse resources and methods
gws docs --help

# Inspect a method's required params, types, and defaults
gws schema docs.<resource>.<method>
```
