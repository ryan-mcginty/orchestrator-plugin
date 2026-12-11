# Ready to merge

Carrying a PR to ready; reached from `orchestrated-seat` § Ready to merge, when you start or resume carrying a PR to
ready, and before your first push. The rules that stay in `SKILL.md`: you never merge, the readiness bar is the profile's, and you carry the
PR in your own session.

## Ready to merge

- **The PR skill's waits (the checks on your head, then a review pinned to your head SHA) each run as a background
  task with a deadline,** not a foreground loop that burns context and blocks. On GitHub the CI wait is `orch-pr-watch ...
  --watch --until green` (`carrying-a-pr` § Never wait on merge state); the plain `--watch` never ends on green. A
  GREEN or TIMEOUT whose detail starts `src=runs` is reported with that detail: it says what the read could not see.
- **A push makes every reading before it stale.** Whether it also buys a new review depends on the review channel:
  an automatic reviewer reviews each push; an on-demand one reviews only what you request, so a push after a request
  makes that review stale and nothing new arrives until you request again. **Never wait on a review nobody
  requested.**
- **Zero checks is not green, and a review on your head isn't one until you have read its body** (`carrying-a-pr`
  § Never wait on merge state, § The review channel).
- **A head-pinned poll proves a review exists; its timeout doesn't prove one is absent.** On timeout, re-list the
  review threads before concluding nothing came.
- **If a reviewer raises something real or a check fails, fix it or decline it with a reason.** Don't treat the bar as
  met over a live finding.
- **When the bar holds, report READY** with the PR link, the head SHA, one line in product terms, the reading behind
  each condition, each conditional row's classification as re-checked on the final diff, and a drafted merge command
  pinned to the head and naming its squash message (the profile gives its form; with none, `carrying-a-pr` § GitHub
  commands). The orchestrator verifies the readings rather than re-deriving
  them.
  The post-readiness watch is one more reading: a report written before the arm says "arming next"; one that says
  "armed" names the watcher's task id and quotes the `ARMED` line from that task's own output (`carrying-a-pr`
  § Post-readiness watch).
