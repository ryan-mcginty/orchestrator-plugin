# A review queue

A standing orchestrator that, when you ask, finds the pull requests waiting for your review, runs one review seat per
PR, puts the findings to you to pick, and has the seat post the review. Read [Choosing a pattern](choosing-a-pattern.md)
first for what the labels mean: **[plugin]**, **[your tools]**, **[practice]**.

## When to use it

- Review requests arrive faster than you want to read diffs, and a review is worth a seat's full attention each.
- You want findings checked against the code before anything is posted under your name.
- The same shape fits feedback intake or any other stream of items that each need a bounded piece of work.

**[your tools]** The plugin watches no channel. Requests reach the orchestrator however your setup delivers them: you
paste a link, a chat connector the session has is read from a stored position, a forge search lists the PRs waiting on
you or your teams, or a loop you run asks it to check. Check both a chat channel and a forge search if you can: a
request routed by a code-owner rule never appears in chat.

## What you say to start

Start one orchestrator for the queue and give it its standing rules once: where requests come from, what to skip, how
to rank, which model reviews. For example: "Run the orchestrator skill as the review queue. When I say 'check reviews',
list the PRs waiting on me from the forge search, skip any a human has already approved unless I name it, rank the PRs I
name first, and run each review on the mid tier."

- **[plugin]** The orchestrator picks a domain name and creates one records folder for the queue, kept for good
  (`orchestrator` § One workspace per slice, § The inbox and the address file).
- **[practice]** Write the intake filters down as a standing-rules file the dispatches point to, so they are stated once.
  Useful filters: skip PRs a human has already approved (a bot approval alone does not count), always count
  code-owner requests, and do not offer a skipped PR again unless it materially changes.
- **[practice]** Reviews run on a cheaper model by default, and escalate only when you ask.
  **[plugin]** The seat's model is stated in every dispatch (`orchestrator` § The seat's model).

## What the orchestrator does

For each PR it takes:

1. **One seat, in a fresh workspace.** **[plugin]** A seat is a workspace created for one slice and closed out when the
   slice is done, not a pool member kept for the next review (`orchestrator` § One workspace per slice). **[practice]** A PR in another
   repo gets its seat in a worktree of that repo, so that repo's own review skills load ([multi-repo](multi-repo.md)).
2. **A dispatch** (**[plugin]** `orchestrator` § Dispatching says what one holds) naming the PR, the head commit, the repo's review skill (from its profile), where the findings file
   goes, and where the seat stops: after the findings, before anything is posted.
3. **The seat reviews and writes a findings file:** path, line and quoted evidence for each finding. **[practice]** Line
   numbers in a dispatch are hints; the seat re-derives them at the head commit, and re-reads each "plausible" finding
   before it counts.
4. **The orchestrator spot-checks the important findings** at the head commit with cheap reads (`orchestrator`
   § Adjudicating: take a seat's data, re-derive the one claim a decision rests on).

## What you see and answer

**[plugin]** One question per PR, through the question form or on disk (`orchestrator` § Surfacing a decision). The
useful shape, a **[practice]**:

- The review event (approve or comment), plus a multi-select of findings. Each finding is described in prose first,
  what is wrong and what it causes, because bare labels cannot be answered. (The plugin's form holds up to four
  questions with two to four options each, so a long list of findings is split across questions.)
- The orchestrator checks the recommended event against the PR's actual approval state before offering it.

Before the seat posts, two checks, both **[practice]**: the head commit has not moved (if it has, review the delta or ask
again), and no human approved in the meantime (if one did, say a merge may be imminent).

The seat then **posts the review with inline comments and severity labels, and only the picks the dispatch names.**
**[your tools]** The post itself is your forge's review API; **[plugin]** the seat reports what it posted as an inbox
item, and the seat is the one that edits, pushes and posts (`orchestrator` § The boundary).

## How it ends

**[plugin]** A review seat closes out when its review is posted and verified, not when the PR merges: the review id,
its event and its comment count read back (`orchestrator` § One workspace per slice). **[practice]** Then archive the workspace, delete
the local branch, and check the worktree is clean with nothing ahead.

**[practice]** The orchestrator, not the seat, reads the posted review back from the forge API, filtered by review id.
A seat's own read-back has been wrong.

## Pitfalls

- **Approvals belong to a commit.** Read which commit an approval was given on before saying someone approved the
  current head. **[practice]**
- **A claim about another service is checked against that service's source,** not a local copy of its spec. **[practice]**
- **Never put in a dispatch a check the standing rules forbid.** **[practice]**
- **Fast-forward the orchestrator's own checkout and reinstall dependencies** before any read that depends on installed
  packages. **[practice]** The plugin's rule for a seat is the same (`orchestrated-seat` § Evidence rules: after a rebase or
  any ref move, re-install dependencies before trusting a red, a green or a complete).
- **A review bot's review on the head is not a review until you have read its body.** The bot is **[your tools]**; the
  rule is **[plugin]** (`carrying-a-pr` § The review channel).
