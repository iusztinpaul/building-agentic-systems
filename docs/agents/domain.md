# Domain docs

Before you explore the codebase, read [`GLOSSARY.md`](../../GLOSSARY.md), the one glossary for both apps. `docs/notes/` holds unofficial development notes. Use them only as a last resort to fill in gaps.

## Use the glossary's vocabulary

When you name a domain concept in an issue title, a proposal, or a test name, use the term from `GLOSSARY.md`, not a synonym.

If a concept isn't in the glossary, either you're inventing language the project doesn't use, so reconsider, or there's a real gap, so add the term.

## ADRs

This repo keeps no ADRs. Any mention of one, as in `docs/notes/`, points to a deleted record that you can read in the git history:

```bash
git ls-tree --name-only 3a10c9b docs/adrs/
git show 3a10c9b:docs/adrs/009_embedding_roles_and_modal_embedding_catalog.md
```
