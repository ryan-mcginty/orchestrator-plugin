# An epic

A planned body of work, split into slices, that runs for days or weeks with two to four seats live at once. Read
[Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**, **[your tools]**,
**[practice]**.

## When to use it

- The work is larger than one session's context and splits into slices you can describe up front.
- Slices differ in how risky they are, so the model and the review each needs differ.
- You want every PR carried to ready by a seat and merged by you, in an order that matters.

## What you say to start

Give the orchestrator the goal and let it plan; the plan is its judgement, not a seat's (`orchestrator` § Skill-driven
work). For example: "Run the orchestrator skill. Goal: move the settings screens to the new form components. Plan the
slices, show me the plan, and ask me about anything that is mine to decide."

- **[plugin]** It chooses a short domain name for the effort and one records folder, and keeps both for the life of the
  effort (`orchestrator` § One workspace per slice).
- **[plugin]** It reads the repo's profile first, if there is one: the review skill, the readiness bar, the plan
  contracts and the PR rules (`orchestrator` § What this skill reads first).
- **[practice]** Approve the slice plan once. After that, a recurring step the plan already names (for example filing
  each slice's ticket when the slice starts) can be a standing authorisation, which the orchestrator records and uses
  without re-asking (`orchestrator` § The boundary). Merging is never covered.

## What the orchestrator does

**Decomposes.** **[practice]** A classification table: one row per unit of work, one column naming its slice. Early
seats build it; later overrides are appended, not edited. Size slices by how many production files they touch.

**Orders by shared files, not by tickets.** **[practice]** Slices that edit the same hot file run in series.
Independent slices run in parallel once their common prerequisite has merged. A slice that settles a design decision can
gate several others.

**Dispatches each slice** to a seat in its own workspace, with a plan, the gates, the model for the next stretch and a
stop point (`orchestrator` § Dispatching, § Planning the clear). The model follows the work: the top tier where a seat
must decide or make claims about UI behaviour, the mid tier for settled mechanical work (`orchestrator` § The seat's
model).

**Keeps the roster.** **[plugin]** Each seat's name, workspace, session and slice go in the orchestrator's continuation,
so a successor can tell its own seats from another pool's (`orchestrator` § Seat ownership).

**Replaces a seat mid-slice, in the same workspace,** when the seat reaches a context seam or a stop condition:
the orchestrator drafts the seat's continuation, the seat validates it by editing it, and a fresh session starts from it
(`orchestrator` § Retiring a seat; `context-continuation` § Validate it cold). **[practice]** Retire only when the seat's
prompt is empty after its report, no shells or gate processes are running, the tree is clean or a WIP patch is saved
outside the worktree, and the continuation lints clean.

**Carries each PR to ready.** The seat opens and carries it with the repo's PR skill, or `carrying-a-pr`. The bar is the
profile's; **[practice]** a typical one: required CI green, the AI review bot approved on the head commit, the
bug-pattern bot has no gating findings, required human approvals present, zero unresolved threads, merge state clean,
and for UI work a browser check on the final head plus your own design pass over saved screenshots. The bots are
**[your tools]**.

## What you see and answer

- **Slice-plan and scope decisions** as questions with options and a recommendation (`orchestrator` § Surfacing a
  decision), batched when they do not block.
- **The merge hand-off.** **[plugin]** "Merge PR <n>: <one product line>?", with the pull request link and head in the
  context and the exact head-pinned merge command in the option you run. One head per question: if the head moves, the
  question is withdrawn and asked again (`orchestrator` § Merging and readiness).
- **[plugin]** Questions left on disk show as a count in a status-line footer once you have added the footer to your
  status line, and `/orch-questions` answers them ([README](../../README.md#the-questions-footer)).

## How it ends

- **After each merge.** **[plugin]** The orchestrator reads that the PR is merged (only the forge's merged timestamp
  counts, `carrying-a-pr` § Merge queue), checks that the tickets it should close read closed, reads the merge state of every other open PR in the effort
  for new conflicts, and closes out the slice's workspace once the PR has merged, the seat's continuation is validated,
  any only copy is copied out and the worktree is clean (`orchestrator` § Merging and readiness, § One workspace per
  slice). **[practice]** Move the ticket to its merged state, never hand-close it if your tracker closes on deploy.
- **When the last slice has merged,** the effort is closed out in a fixed order, with branches first and the archives last
  (the `orchestrator` skill's `references/effort-lifecycle.md` (§ Closing out the effort)).

## Pitfalls

- **Slices that share a hot file run in parallel,** and the second rebases into a conflict. Serialise them in the plan.
- **Re-requesting a review from someone who already approved** can void their approval; read the repo's branch-protection
  rules before assuming approvals reset on a push. **[practice]** The plugin's own rule is to read whether a PR is
  queued before sending a seat a change for it, because a push takes it out of the merge queue (`carrying-a-pr` § Merge
  queue).
- **A push takes a queued PR out of the merge queue,** and re-queueing it is yours: read the queue entry before you send
  a seat a change for it. **[plugin]** `carrying-a-pr` § Merge queue.
- **Long runs die when the laptop sleeps;** wrap them so the machine stays awake. **[practice]**
- **A remote-cache auth error means a human re-authenticates;** it never means turning the cache off. **[practice]**
- **Every fact has one home.** **[practice]** State in the continuation, rulings in ruling files, evidence in a reports
  folder, each cited by path ([Habits](habits.md#context-discipline)).
