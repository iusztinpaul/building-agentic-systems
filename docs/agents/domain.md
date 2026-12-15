# Domain docs

How the engineering skills should use this repo's domain documentation when exploring the codebase.

## Before exploring, read

- [`GLOSSARY.md`](../../GLOSSARY.md) at the repo root: the one glossary for both apps.

`docs/notes/` holds unofficial development notes. Use them only as a last resort to fill in gaps.

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in `GLOSSARY.md`. Don't drift to synonyms.

If the concept you need isn't in the glossary yet, either you're inventing language the project doesn't use (reconsider) or there's a real gap (add the term).

## ADRs

This repo no longer keeps ADRs. Mentions such as `ADR-009` or `task 175` in the code, the glossary, and the notes point to deleted records, which you can still read in the git history. For the ADRs:

```bash
git ls-tree --name-only 3a10c9b docs/adrs/
git show 3a10c9b:docs/adrs/009_embedding_roles_and_modal_embedding_catalog.md
```
