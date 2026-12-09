# Orchestrator auto-re-seat: design notes

Status: in scope for v1 of this plugin (see `design.md`, goal 7). These are the pre-build notes; the build closes the gaps listed below.

## Problem
The model cannot run `/clear`. The idea: the orchestrator re-seats ITSELF via Superset (fresh session in its own
workspace, read back, close the old terminal), and broadcasts a "hold reports" message to seats and an
"online" message afterwards, ideally under a stable name.

## Facts checked before the build
- `superset agents create` has no name flag (options: workspace, host, local, agent, prompt, resume-session,
  fork-session, from-terminal, context-chars, model, effort, attachment*).
- Session names look like `<workspace>-NN` (e.g. `<workspace>-01` for the first session). A successor in the
  same workspace is PROBABLY `-02` — inference, untested.
- Unknown: whether SendMessage to a closed session errors or silently drops. Probe it in the effort.

## Proposed design (replaces the hold broadcast, which races a seat already mid-send or cleared since)
1. Disk inbox: a seat writes every report to `<records>/inbox/<seat>-<ts>.md` BEFORE messaging.
2. Address file: the orchestrator writes its session name to `<records>/ORCHESTRATOR` at boot; seats read it before
   every send. On a failed send: re-read, retry once, else leave the file in the inbox.
3. Re-seated orchestrator boot: write address file -> read inbox -> optional "now at <name>" broadcast.
4. Re-seat gate shrinks to: no in-process subagent/background task running, no question pending with the partner; seats owing
   reports no longer block it. Hung subagent => hold and tell the partner, never fire.
5. Needs a new standing authorisation in the orchestrator skill (re-seat SELF), written with RED/GREEN per
   writing-skills. Old terminal closes only after the new banner reads back.
Earlier option also offered and declined for now: a SessionStart(`clear`) hook that injects the continuation path.

## Addendum: does the file say a re-seat is happening, and do seats wait?
- Address file carries a state: `name` + `state: reseating | online`.
- Reports: seats do NOT wait. Inbox write, attempt send, carry on to the stop point. Inbox covers a lost send.
- Blocking questions: under `reseating`, the seat writes the question to the inbox and waits idle (no polling); the
  successor answers from the inbox. The marker exists so a seat does not misread silence as a dead orchestrator.
- Old session order: write `reseating` -> ignore further inbound (inbox covers it) -> launch successor -> read back
  banner -> close. Successor: write own name + `online` -> read inbox -> optional broadcast.
- `reseating` left standing past a bound => the hand-over failed; a seat escalates to the partner (bound TBD in the effort).

## Known gaps (from "why don't harnesses do this?")
- Not novel: it is compaction at a CHOSEN boundary with a task-specific, on-disk summary (cf. progress-file +
  fresh-session patterns for long-running agents). Default harnesses compact because they cannot know boundaries.
- **Idempotence (real gap):** a report acted on before `reseating` is still in the inbox, so the successor re-acts
  (duplicate dispatch / ticket). Fix: acting on an item MOVES it to `inbox/done/`; the continuation is written after
  the last move; the successor processes only `inbox/`.
- **Backstop:** if no boundary arrives, the gated re-seat never fires and the window fills (auto-compact is held off once the soft notice has fired).
  Define a forced path at the hard tier.
- **Split-brain:** the old session must truly stop acting after writing `reseating`.
- The orchestrator's own continuation has no validator (seats do); compaction shares this flaw.
