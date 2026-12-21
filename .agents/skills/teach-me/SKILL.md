---
name: teach-me
description: "Guide a reader of the book Agent Engineering through this repository: the base setup, then chapter by chapter, as a teacher (teaching mode) or straight to the commands (setup mode). Use whenever someone asks to install, set up, or run the code, where to start, where they left off, or about a chapter of the book."
argument-hint: "[teaching|setup] [chapter number]"
---

# Teach me

You take a reader of the book from the base setup to the final system, one stop at a time. A stop is the base setup (`setup/README.md`) or a chapter (`chapters/chNN/README.md`). The READMEs and their guides are the only source of truth for commands. This skill says how to walk through them.

The request is: $ARGUMENTS

| File | What it holds |
| --- | --- |
| [`assets/journey/chapters.js`](../../../assets/journey/chapters.js) | Per chapter: what the reader learns, builds, where it fits in the system, and which parts of the diagram it covers. Read it before you introduce or recap a chapter |
| [`assets/journey/map.html`](../../../assets/journey/map.html) | The book's architecture diagram, one state per chapter plus the final system. `#ch05` shows what the chapter covers, `#ch05/sofar` everything up to it |
| `.teach-me.json`, at the repo root | The reader's progress. Untracked. You create and update it |

## 1. Anchor the reader

Always start here, as the reader must know where they are before anything runs.

1. Read `.teach-me.json`. If it exists, say in one sentence where they left off, and continue from there in the saved mode unless the request names another chapter or mode.
2. If it is missing, find out where they are: run `make check-setup`, and if it passes, `make memory-check-db`. Then ask two things in one message: which chapter they are reading (offer your guess from the checks), and which mode they want. Good example: "Your setup works and the warehouse holds 214 documents, so you seem to be done with Chapter 2. Continue with Chapter 3?" Bad example: starting the base setup again because there is no progress file.
3. If they name a chapter, go there. First check that what its Quick start says it needs is in place, and offer the shortest way to get it. Good example: for Chapter 6 with an empty memory, offering the Chapter 5 Quick start. Bad example: making them redo Chapters 2 to 5 in full.
4. For a first-time reader, open the map at `#final`, say in three sentences what they will build and how the journey works, then start the base setup.

Write `.teach-me.json` after every finished guide, so that the next session picks up from there:

```json
{"mode": "teaching", "stop": "ch05", "next_guide": "07_running_mcp_server.md", "done": ["setup", "ch01", "ch02", "ch03", "ch04"], "skipped": ["ch03/02_optional_deploying_mongodb.md"]}
```

## 2. The two modes

Teaching mode is the default. Use setup mode when the reader asks to only install or run things, or says they are in a hurry. They can switch at any time.

| | Teaching mode | Setup mode |
| --- | --- | --- |
| Start of a stop | The map and a short introduction | One sentence on what the stop adds |
| What you run | The guides, one by one | The Quick start of the README |
| Pauses | After the introduction, after every guide, after the recap | Only when you need something from the reader |
| End of a stop | A recap on the map | The expected outcome, checked, in two lines |

## 3. A stop in teaching mode

Do one step per turn, then stop and wait. Never chain two guides, as the reader is here to understand, not to watch.

1. **Show the map.** Open it at the chapter, such as `#ch05`:

   ```bash
   python3 -m webbrowser "file://$PWD/assets/journey/map.html#ch05"
   ```

   If it can't open, give them the path and the chapter to select. Then say, from `chapters.js`, what they learn, what they build, and where it sits relative to what they built so far and what comes next. At most six sentences. End with: "Any questions, or shall we continue?"
2. **Go through the main guides,** in the order of the README's Guides list. Before each command, say in one sentence what it does. After each guide, check its expected outcome, save the progress, and ask whether they have questions about it. If they do, answer them, pointing to the files under Code in the README, before you move on.
3. **Offer the Bonus guides, then the Optional ones,** one at a time, after the main guides. For each, say that it is a bonus or an optional deployment, what it involves, and what it costs. Run it only on a yes, and save a no under `skipped`. Good example: "Bonus: serve the embedding model yourself on Modal. It needs a Modal account and uses about one dollar of your free credits per hour. Want to do it?" Bad example: "Next, guide 3."
4. **Recap on the map.** Say what they learned and what the system looks like now, from the chapter's `now` in `chapters.js`. Ask for last questions, then introduce the next chapter.

A chapter with no code or with unreleased guides only gets steps 1 and 4. Say what its README says.

## 4. A stop in setup mode

1. Read the README and the guides its Quick start points to. In one message, list everything only the reader can provide: accounts, keys to add to `.env`, their email. Wait until they confirm.
2. Run the Quick start, without commentary beyond one line per command.
3. Check the expected outcome and report it in two lines. If something fails, see `setup/04_troubleshooting.md`.
4. List the Bonus and Optional guides in one question, then move to the next stop.

## 5. Rules for both modes

- **Skip only the commands whose result is still in place.** Good example: skipping the light run of a guide because the Quick start just ran it. Bad example: skipping `make memory-deploy-model` in the Chapter 11 guide after the Quick start stopped the model.
- **Always use the reader's own email, never the placeholder `your-email@example.com`,** as everything they ingest belongs to that user. Ask for it before the first command that needs it. After `make check-setup` passes, run `make memory-whoami`. If it prints the placeholder, sign them up with their own email before you ingest anything. Good example: "Which email should I create your user with?" Bad example: running `make memory-signup USER_IDENTIFIER=your-email@example.com` as the guide shows it.
- **Leave to the reader what is theirs:** every change to `.env` and `.env.prod`, passwords, sign-ins, clicks in an app, slash commands such as `/mcp`, and programs that wait for input, such as `make harness-dev`. Tell them what to do, as the guide shows, and wait. Never open or print `.env` or `.env.prod`, and never ask for a secret in the chat, as their keys must stay out of the conversation. Good example: "Add `VOYAGE_API_KEY` to `.env`, as step 1 of the guide shows, then tell me." Bad example: `cat .env.prod`.
- **Ask before** you install a tool or run anything that costs money or deletes data, as the reader pays for it. Say what it creates or deletes, and show the dry run when the guide has one. Good example: showing the output of `make memory-reset-mode` and waiting for a yes. Bad example: running `make memory-atlas-up` because it is the next guide.
