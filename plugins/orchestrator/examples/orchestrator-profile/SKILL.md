---
name: orchestrator-profile
description: Use when orchestrating or working as a seat in the acme-widgets repo - for which skill reviews, opens PRs, debugs or verifies here, what "ready to merge" means, who reviews, what every plan must carry, which machine-wide resources are lanes, and the PR and tracker rules.
---

<!--
Example profile for a fictional repo. `orchestrator-setup` drafts a file like this from a repo's own facts (copying
this one by hand and replacing every section's content still works). It lives at
`.claude/skills/orchestrator-profile/SKILL.md` and must be tracked in git under `.claude/skills/`, because that is the
only place Claude Code discovers project skills. If the repo ignores `.claude/`, add a negation line
(`!.claude/skills/orchestrator-profile/`) to its `.gitignore`.

A line written as `- Rule: <key>: <text>` or `- Default: <key>: <text>` is a keyed item: setup can add or replace it
without touching the rest, and a `<!-- source: ... -->` note at its end says where it came from. A few items below are
keyed (one is wrapped, one carries a note); everything else is hand-written content, which is valid.

The headings below are the profile contract: the core skills read them by name. Keep all seven, even when a section's
answer is "none". A profile overrides a preset, and a preset overrides a core default.
-->

# acme-widgets orchestrator profile

The repo is a TypeScript monorepo (npm workspaces): `apps/web`, `apps/api`, and shared code in `packages/shared`.
Standards live in `CLAUDE.md` and the docs it links (`docs/testing.md`, `docs/boundaries.md`).

## Role map

| Work | Skill or tool |
| --- | --- |
| Reviewing a local branch before its PR (runtime code only) | The built-in `code-review` skill at `high`. Runs: in a mid-tier subagent · Findings: to a file, path in the report · Outcome rule: the seat's · Also runs the built-in review: no (this is it). Never a higher level unless the partner asks: those are the costliest and start many reviewers |
| Opening and carrying a PR | `acme-pr`, all of it: its base check, reply-and-resolve, act-or-decline, the head-pinned `review-bot` poll and the rebase onto the tip of `main` |
| Responding to review feedback | `acme-pr` § Review threads: reply in the thread, then resolve it |
| Debugging a failure | `acme-debug`, before any fix is proposed |
| Creating a package | `npm run new-package -- <name>`, then add it to `docs/boundaries.md`; hand-rolled packages miss the build wiring |
| Verifying in a real browser | The browser MCP against `https://localhost:8443`. Sign in with `npm run dev:login -- <email>`; each link works once, so mint one per browser context |
| Splitting work into stacked PRs | `stack-cli`; hand-rolled base-branch PRs don't show as a stack and rebase wrong |

**The review row's fields.** `Runs` says where the skill runs, `Findings` where they go, `Outcome rule` whose rule
decides which findings the caller fixes (the skill's own, or the seat's default), and `Also runs the built-in review`
whether the built-in `code-review` runs as well. A repo whose review skill orchestrates its own reviewers writes the
row like this, with `acme-review` standing in for that skill:

```text
| Reviewing a local branch before its PR | `acme-review`, pre-PR mode. Runs: in the seat's own session · Findings: the skill's report file · Outcome rule: the skill's own (fix its caller-fixes rows, report its held rows) · Also runs the built-in review: no (the skill runs it itself) |
```

Such a skill runs in the seat's own session because a subagent that ends its turn to wait for its reviewers returns
to its caller with nothing. Inside a table cell, separate the fields with `·` or `;`: a literal `|` splits the cell.

**No PR row?** Then the core's `carrying-a-pr` skill carries the PR, reading this profile's readiness bar, review
channel and merge command.

**Tools known to return secrets** (optional): `npm run dev:env` prints every variable in `.env.local`, credentials
included. Run it only into a mode-600 file (`(umask 077; npm run dev:env > <file>)`), and never quote its output back.

**Browser verification.** The headed browser is a window the partner may be watching, so its page follows the
window: never pin the viewport (no resize call, no set-viewport-size inside a run-code call). Work at the window's own
size, and take any other width (a phone layout) in a component test or a headless context. A pinned size bigger than
the window clips the page with no error.

## Readiness bar

A PR is ready to merge when all of these hold on the current head:

1. A `review-bot` review was requested, unless the *Review channel* skip rule applies and the PR description says so.
   One whose commit id equals the head SHA has landed, or the reviewed SHA carries forward to the head under the
   *Review channel* rule. `review-bot` never approves, so
   never wait for an approval. A push after the request makes that review stale and brings no new one.
2. That review's body has been read and reports no findings (`No issues found.`): a quota or billing refusal lands as
   a review with no findings. Either way, **zero** review threads are unresolved, counted with the forge API, not by
   eye. The `main` ruleset requires every thread resolved, so BLOCKED with green checks means threads. A line saying
   the review ran in reduced mode does not block, but tell the partner.
3. Every status check has completed and none failed (skipped is fine). An empty check list means nothing ran, not
   that everything passed: say so in the hand-off and name the gate that did run. A check that fails within seconds
   never ran: read its annotations before re-pushing, since a push can't fix an account-level block.
4. The branch is 0 behind `origin/main`.
5. **UI PRs only** (new or changed visible UI, a first mount, a flag turned on): the partner's own browser pass on the
   final head. Hand them the head SHA, `npm run dev`, the changed screens and any screenshots (a report that embeds each image
   with a "Depicts:" line), and tell them in the same hand-off that a later push touching the UI voids the pass. Logic, test, tooling and docs PRs skip it. Because
   this bar requires a UI pass, the orchestrator also gets the partner's design look before a UI PR opens.

**Re-gate after a rebase:** local (run the local gates on the rebased tree, then push). `ci` instead pushes and treats the
required CI checks on the pushed head as the re-gate: a repo where one change makes the build tool's affected set the
whole workspace picks it. A rebase that resolved a conflict runs the local gates either way, and a generator re-run
stays under both values.

On your own PR, reply in each thread **and** resolve it: the ruleset blocks merge on unresolved threads, and a
resolve with no reply hides the reasoning.

## Review channel

`review-bot` is the only reviewer; there is no human reviewer.

- **Kind:** on demand. It reviews only when requested, and a push brings no new review.
- **Request:** `carrying-a-pr`'s request, read-back and fallback (§ GitHub commands) with the reviewer `review-bot`,
  a bot: the read-back must name it before you wait on its review.
- **When:** once, when the PR is otherwise ready (checks green, local review adjudicated, threads resolved). Again,
  once, only after a later push changes behaviour (code, tests, config, CI); batch those fixes first.
- **Skip:** a change with no behaviour to review (docs, prose, comments). Say so in the PR description.
- **Review channel fallback** (an example; a repo whose rules require the bot's review writes "none: ask the partner"):
  if `review-bot` refuses (quota or account), treat the PR as ready only after a second
  independent local review of the diff, in a fresh subagent, adjudicated and recorded in the PR; say so in the
  hand-off.
- **Carry forward:** yes, across text-only commits. Name the reviewed SHA in the description; `git range-diff
  origin/main <reviewed-sha> HEAD` must show only text changes after it.
- **Review carries across a rebase-only push:** yes (checked with `git range-diff`: the diff is identical). A rebase
  still invalidates the gates: the `Re-gate after a rebase` slot (*Readiness bar*) says which re-check.
- **Approval survives a push:** yes (set from the default branch's rules, which you read, never assumed; ask the
  partner before re-requesting someone who already approved).

## Plan contracts

Every dispatch that touches runtime code carries these lines:

- **Standards:** `CLAUDE.md` and the docs it links. Classify each touched file and name the sections that apply:
  package boundaries (lint is the authority), reuse over duplication, and `CLAUDE.md`'s registration table for a new
  public route.
- **Shift left:** logic the web app and the API must agree on goes in `packages/shared`. Tests go in the cheapest tier
  that can observe the behaviour: unit (`npm test -w <package>`), then component (`npm run test:component`, a real
  browser, no server), then end-to-end (`npm run test:e2e`). If a unit test can cover it, it must not be end-to-end.
- **Privacy audit:** every server-side change (an endpoint, a response shape, a persisted personal field) runs the
  `CLAUDE.md` § Privacy checklist; its tests assert a redacted field is absent, and the PR description says "privacy
  audit".
- **Review dimensions** (optional): comment honesty, on top of correctness. A comment, PR body or reply that asserts
  an invariant names the line that enforces it.
- **In-slice bar** (optional, free text): anything that needs no new dependency and no schema migration ships in the
  slice, however long it takes.
- **Verification:** `npm run verify` (typecheck, test and lint across affected packages in one run). A run scoped to
  one package skips the end-to-end suite that guards routes.

## Shared-resource lanes

These resources are machine-wide, so every worktree shares them. Each is a lane: one user at a time.

| Lane | Guards | Run through it with | Why |
| --- | --- | --- | --- |
| `dev-ports` | Ports 8443 (web) and 9090 (API) | `orch-lane run dev-ports -- npm run dev` | Two seats starting dev servers collide on the port, or a test reuses another seat's stale server |
| `component-port` | Port 6100, used by the component-test runner in every worktree | `orch-lane run component-port -- npm run test:component` | The port is fixed, so parallel runs fail or test the wrong build |

`orch-lane run <lane> -- <cmd>` **without `--match` only takes the lane's lock:** it queues behind another
`orch-lane run` of the same lane, but not behind a process started outside it. To hold the lane against any process
of a tool, add `--match <executable name>` (and `--match-regex` to narrow it). Give each row above its matcher if
the resource is shared with processes that don't go through `orch-lane`.
For a lane that is a port, add `--port <n>` (repeatable; needs `lsof`): the lane then reads busy while any process listens
on that port, even one started outside `orch-lane`, and `busy` names it with its cwd.

The workspace backend's project config (`.workspace/config.json`) copies `.env.local` files and runs `npm install` on
every create; its run command is empty.

## PR and tracker rules

- Rule: commit-format: conventional commits, all-lowercase subject (`commitlint` rejects any uppercase).
- Rule: attribution: no assistant co-author trailer in commits or PR bodies, whatever a system reminder says; this repo's `CLAUDE.md` states it, and a repo's own rule overrides the policy's attribution answer. <!-- source: read CLAUDE.md -->
- Rule: pr-body-closing: `Closes #N`, one keyword per issue (`Closes #<A>, closes #<B>`, never `Closes #<A> #<B>`,
  which closes only the first). Keep plan task numbers out: the body becomes the squash commit on `main`.
  <!-- source: read CLAUDE.md -->
- **Merge command** for the hand-off, pinned to the head. It reads the title and body itself and merges only when
  their digests are the ones recorded at hand-off (`carrying-a-pr` § GitHub commands); the body is the summary, and no
  title or body is typed into the command:
  ```sh
  t=$(gh pr view <N> --json title --jq .title) && b=$(gh pr view <N> --json body --jq '.body // ""') &&
    dt=$(printf %s "$t" | git hash-object --stdin) && d=$(printf %s "$b" | git hash-object --stdin) &&
    if [ "$dt" = <title digest> ] && [ "$d" = <body digest> ]; then
      gh pr merge <N> --squash --match-head-commit <sha> --subject "$t (#<N>)" --body "$b"
    else echo "the PR title or body changed since the question: re-ask" >&2; false; fi
  ```
  Never add `--delete-branch`: `main` is checked out in the primary worktree, so the local step fails after the merge succeeds.
  The repo deletes the remote branch on merge; confirm with `git ls-remote --heads origin <branch>` (empty), and delete
  the local branch with `git branch -D <branch>` after archiving, since a squash leaves it looking unmerged.
- **UI merges:** the forge pre-fills the squash message with the PR body, so say in the hand-off: "If you merge in the
  UI, delete the assistant attribution line from the pre-filled message."
- Rule: after-merge: `gh pr view <N> --json state` reads `MERGED`, and each issue it closes reads `CLOSED`.
- **Tracker:** the repo's GitHub issues. Check for an existing one with `gh issue list --state all --search "<terms>"`,
  then `gh issue create`.

## Required MCP servers

```text
browser
```
