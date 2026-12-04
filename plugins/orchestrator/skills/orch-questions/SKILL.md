---
name: orch-questions
description: For the partner to type in an orchestrator's pane: puts up the questions the orchestrator recorded on disk as the form, records the answers, and has the orchestrator act on them.
disable-model-invocation: true
---

# Questions waiting for you

The partner typed `/orch-questions` (or `/orchestrator:orch-questions`) in this pane. You are the orchestrator, and
the footer said questions wait. Rules and commands only; `orchestrator` § Surfacing a decision holds the why.

1. **Find the records folder** (your continuation's records path). Refuse unless
   `orch-inbox address get --dir <records> --token <yours>` prints `holder: yes` and `state: online`. On a refusal say
   which session holds the address (its name and state) and put up no form: an old pane must not record answers.
2. **`orch-questions list --dir <records>`.** Handle its rows in this order:
   - `orphan-withdrawn`: say what was taken and why, then `orch-questions acted <id> --dir <records> --token <yours>`.
   - `unreadable`: a file that is not valid JSON; the footer still counts it. No command clears it: tell the
     partner its `path`, and delete the file by hand once they agree.
   - `answered`: act on each, then `acted`.
   - `open`, oldest first: put up at most four per form, **one form question per file** (two questions with the same
     text go in separate forms), the file's `question` object as given. Print each one's `context` line first, so the
     partner sees what the answer unblocks.
3. **For each answer** run `orch-questions answer <id> --dir <records> --token <yours> --choice <label>`, with
   `--other` for free text. **A pick list** (`multiSelect: true`) comes back as an array of labels or as the labels
   joined by `, ` (documented, not probed: `docs/platform-notes.md`): split a string on `,`, strip each part, record
   each part that is an exact label as its own `--choice`, and put any remainder in `--notes` as the partner's typed
   text; never `--other` on a pick list. A part that is neither a label nor plainly typed text is asked about, never
   guessed. A reply with no label at all (typed text only) calls nothing: the question stays open, as for a skip, and
   a clarification goes back as a new question. **Skip:** an unanswered question, a free-text answer of `skip`, or a "please clarify"
   reply calls nothing. The question stays open, and a clarification goes back as a new question.
   After the answers are recorded, run your backend's mark step if it has one (a preset may mark your own
   workspace while questions are open). A failed mark is reported once and never blocks acting.
4. **Act on the answers in this turn,** then `acted` each (a to-do answered "Later" is re-filed as a new question first).
5. **Other orchestrators.** `orch-questions list --all` lists every domain with open questions (domain, address name
   and state, oldest age; the row's domain is its folder's name, and `list --dir` on that folder gives the ids). Show
   the partner the state and age. Only on their explicit word, run `orch-questions withdraw <id> --dir <that domain>
   --reason "partner: <their words>" --orphan` for a domain that is absent, `closed`, `reseating` past its bound, or
   `online` but whose session the partner says is gone. A withdrawal is not a deletion: a live holder sees it at its
   next `list`.
6. **What the footer reads.** It reads the global policy's `records-root` and `ask-mode` only (never the per-repo
   personal file), shows nothing in a `--plugin-dir` session, and shows only the cross-orchestrator count when the
   orchestrator booted without `CLAUDE_CODE_SESSION_ID` (it is then never "here", so it shows neither the mode nor
   the `/orch-ask` hint). In the orchestrator's own pane it shows a row that starts `ask:<mode> (/orch-ask)` (`ask:?` when two efforts share the
   session and cannot be told apart):
   the partner switches the mode with `/orch-ask`. The mode is the partner's switch; you never set it yourself (run
   `orch-questions mode --set` only on their explicit word naming the mode).
