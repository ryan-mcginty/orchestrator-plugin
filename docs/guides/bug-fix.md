# A bug-fix batch

A batch of related bugs, run triage-first: one seat reproduces and root-causes the batch, you rule on scope, and each
root cause then gets its own fix slice, usually one or two seats at a time. Read
[Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**, **[your tools]**,
**[practice]**.

## When to use it

- Several reports probably share causes, so fixing them one by one would repeat work.
- You want a reproduction and evidence before anyone writes a fix.
- Fixes need your judgement on scope (split, fold in, defer) before they start.

## What you say to start

Name the batch and where the reports live: "Run the orchestrator skill. The batch is the bugs under this parent item.
Dispatch a triage seat to reproduce and root-cause them, with one evidence file per cause. Stop there and ask me."

- **[your tools]** The reports and their parent item live in your tracker. The orchestrator reads them with whatever
  tracker access the session has.
- **[plugin]** Triage is a seat's work, and the orchestrator keeps to adjudication (`orchestrator` § The boundary).

## What the orchestrator does

**Triage.** **[practice]** The first seat reproduces each report and writes an evidence file per cause: what was run, what
was seen, the root cause. The orchestrator checks the one claim each ruling rests on (`orchestrator` § Adjudicating).

**Rulings.** You decide scope: split or fold in, file or defer, design choices. **[plugin]** Each is asked as one
question with concrete options (`orchestrator` § Surfacing a decision), and each answer is recorded as a ruling in the
continuation. **[practice]** A ruling that must outlive the effort gets its own file.

**Tickets.** **[plugin]** Filing a ticket is the orchestrator's, once you rule it should exist
(`orchestrator` § Skill-driven work; the `orchestrator` skill's `references/filing-a-ticket.md` (§ Filing a ticket)), with the access your
tracker connector gives it. **[practice]** One ticket per root cause. Related fixes can share a PR as separate commits or
go to separate workspaces. A finding out of scope gets its own follow-up ticket, or stays deliberately unfiled when you
rule it pre-existing and minor.

**Fix slices.** One workspace per slice (`orchestrator` § One workspace per slice). The dispatch carries stop conditions,
**[practice]** typically: ready for your review; local commits with no push; an unexplained failure; any change to UI
behaviour. It also pins what collides between seats on one machine (a dev-server port, a cache shared across
worktrees) and bans scripts that wipe a shared cache.

**The pipeline for each fix.** **[practice]** Local lint, typecheck and tests green; browser proof for UI fixes, with
screenshots saved for you to attach; required CI green; the AI review bot and the bug-pattern bot on the head commit,
plus a full review of the local branch before the PR opens (`orchestrated-seat` § Project standards); then your own
browser pass on the final head. Any push voids that pass. Bots are **[your tools]**.

**The review request.** **[your tools]** Once the fix is ready, the orchestrator can post the human-review request in
your team channel. **[plugin]** That is an outward-facing action, so it needs your ask each time, or a standing
authorisation you have given for exactly that, with the trigger and the format fixed (`orchestrator` § The boundary).

## What you see and answer

- Triage rulings, as questions with options (above).
- A UI check on the final head, when the repo's readiness bar asks for your pass. **[plugin]** Get your design look
  before the PR opens, and batch the feedback into one push (`orchestrator` § Merging and readiness).
- The merge hand-off: "Merge PR <n>?" with the exact head-pinned command (`orchestrator` § Merging and readiness).
  **[your tools]** If your repo merges through a queue, you enqueue; the orchestrator hands you the command and a
  background watcher reads for the merged timestamp (`carrying-a-pr` § Merge queue, § Post-readiness watch).

## How it ends

- **Merged is the end of the fix for the effort.** **[plugin]** Read from the forge, not assumed
  (`orchestrator` § Merging and readiness). **[practice]** Whether the ticket then reads done is your tracker's rule: if
  closing means deployed, never hand-close it, and a fix that only changes tests will never ship in a deploy, so file it
  as a kind of ticket that closes on merge.
- **When a fix waits on something outside the repo** (a backend change that must be live first), **[practice]** a
  background watcher polls a public endpoint on an interval with a time cap, and a fresh seat is dispatched when the
  change lands. The watcher outlives a session swap, so look for an existing one before arming another.
- **Close-out.** **[plugin]** Close out a slice's workspace when the PR has merged, the seat's continuation is validated,
  any only copy is copied out and checked, and the worktree is clean (`orchestrator` § One workspace per slice).
  **[practice]** Stop the dev server first, delete the branch once the archive reports it deleted, and drop the seat from
  the roster.

## Pitfalls

- **A workspace's base-branch flag was ignored when the local default branch was stale.** Create the branch at the
  remote tip first (`carrying-a-pr` § Before the first commit: assert the base).
- **Message a seat by its session name,** not its terminal id. **[practice]**
- **Find the first error in a CI log,** not the loudest, before relaying a failure. **[practice]**
- **Update a dispatch when a ruling it calls pending is settled,** or the seat keeps working to the old line. **[practice]**
