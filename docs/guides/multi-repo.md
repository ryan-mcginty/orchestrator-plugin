# One effort across several repos

An effort whose slices land in more than one repo: for example a backend service that owns an API spec and a frontend
monorepo that consumes it. It is the epic or bug-fix pattern with one change: a seat for each repo, under that repo's own
rules. Read [Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**, **[your tools]**,
**[practice]**.

## When to use it

- One change needs a PR in each of two or more repos, and their merge order matters.
- The repos have different review skills, review bots and required reviewers.

There is no separate multi-repo mode: nothing tracks cross-repo order for you. The roster's PR rows carry a repo
(`orch-roster pr add <number> repo=<r>`), but its seat rows and the dispatch have no repo field. What follows is how
today's pieces fit.

## What you say to start

Start one orchestrator, in the repo where most of the work or the integration lands, and name the other repos: "Run the
orchestrator skill. This effort changes the service repo and the frontend monorepo. One records folder; a seat per
repo, each under its own repo's rules."

- **[plugin]** One orchestrator, one domain, one records folder for the whole effort, whatever the number of repos
  (`orchestrator` § One workspace per slice, § The inbox and the address file).
- **[plugin]** Run the repo-profile step of `orchestrator-setup` in each repo, so each has its own profile
  (`orchestrator-setup` § The repo profile); a repo's personal file is keyed by its remote.
- **[practice]** With the `orchestrator-paradev` preset (`paradev-adapter` § Operations), create a seat's workspace in the
  project of the repo it works in. Without a backend, a seat in another repo gets its own worktree of that repo.

## What the orchestrator does

**Each seat runs under its own repo's rules.** A seat gets that repo's house rules by running in that repo's checkout:
Claude Code loads its `CLAUDE.md`, and `orchestrated-seat` reads its reading list and profile (`orchestrated-seat`
§ Project standards). **[plugin]** The orchestrator reads each target repo's profile, from a checkout on the machine, before writing that
repo's first dispatch and again after every clear
(`orchestrator`'s `references/sources.md` § An effort that spans repos); it records each repo and its checkout path in
its continuation. It also checks that repo's readiness bar before a merge question; it does not apply its own repo's
house rules to
another repo's seat. A repo with no profile takes the core's no-profile path: the orchestrator derives each gate from
that repo's own skills and `CLAUDE.md`, marked as derived, or asks you (`orchestrator` § Dispatching).

**Order is written into the plan.** **[practice]** A cross-repo order goes into the slice plan, for example "slice X after
PR N merges". For an API change the usual flow is: the spec change lands in the service repo; the generated client
bindings are regenerated in the frontend; the package version is bumped and installed; the consumer slices rebase onto
it.

**One seat edits one repo at a time.** **[practice]** A seat that changes the service repo gets its own workspace in that
repo, and the same orchestrator tracks both PRs. A seat never edits two repos in one stretch.

**Generated files are regenerated, never hand-merged.** **[practice]** Regenerated specs and bindings tend to merge
cleanly, which is exactly why a clean merge cannot be trusted: after a merge, re-run the generator on the merged tree.

**Version truth.** **[plugin]** After a rebase or any ref move, re-install dependencies before trusting a red, a green or
a complete (`orchestrated-seat` § Evidence rules). **[practice]** Reads made against stale installed packages are void.

**Shared clones.** **[practice]** If one repo is a shared clone instead of a per-seat worktree, its HEAD moves under the
seats. Record a base commit for every measurement and diff against it, never against a moving HEAD.

**Readiness is per repo.** **[plugin]** Each repo has its own review skills, bots and required reviewers, and the
orchestrator reads each repo's profile for its bar rather than carrying one bar across both
(`orchestrator` § Merging and readiness).

## What you see and answer

- **One merge question per PR.** **[plugin]** When one PR must merge before another, the option you run says so,
  and a dependent PR is handed off only once the first reads merged (`orchestrator` § Merging and readiness). Merge in the
  order the question states.
- Scope and design rulings as questions, as in the other patterns (`orchestrator` § Surfacing a decision).

## How it ends

Each slice closes out by the usual conditions once its PR has merged (`orchestrator` § One workspace per slice), and the
effort closes once the last slice in any repo has merged
(the `orchestrator` skill's `references/effort-lifecycle.md` (§ Closing out the effort)). After each merge, the orchestrator reads the merge state of every other open PR in the
effort, in every repo, because a merge in one can break a ready PR in another (`orchestrator` § Merging and readiness).

## Pitfalls

- **Reading one repo's profile and applying it to the other.** The bots, the readiness bar and the reviewers differ; the
  seat in each repo follows its own.
- **A seat that edits both repos** loses track of which base, which install and which rules apply. One repo per stretch.
- **A hand-merged generated file** that "auto-merged cleanly".
- **Trusting results after a ref move** without reinstalling.
