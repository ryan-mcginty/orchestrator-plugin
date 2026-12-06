# Mark open questions on your row

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Mark open questions on your row

While you have open questions, your own sidebar row starts with `? ` so your partner sees at a glance that you wait
on them. The prefix belongs to this command: `orch-workspace-mark --dir <records> --token <yours>`. It counts your
open questions (`orch-questions list --dir <records> --count`, the footer's own scan, so a file it can't parse
counts), then adds or strips exactly that leading `? ` on your workspace's name and prints `marked: <name>`,
`unmarked: <name>` or `unchanged: <name>`. It never passes `--tag`.

- **When:** the preset's hooks run it: before a form shows, after it returns, after each `orch-questions` call and at
  every turn end. Run it by hand at boot, after a name or tag fix, and when a hook printed that it failed.
- **Whose row:** only yours (`$SUPERSET_WORKSPACE_ID`, or `--workspace <id>`). It refuses (exit 3, nothing renamed)
  unless your token holds the address, so a seat, or you standing in a seat's worktree, cannot mark a row that
  isn't yours. Exit 1 renamed nothing: on a transient failure (the `superset` call failed or timed out) the command starts one
  retrier per records folder, session and row (with `--workspace`, that row) that re-tries every 60 s for up to 4 h and stops once the row is right or you no longer
  hold the address; any other failure prints what to fix and says so once (a hook: once per session and channel). A
  failed mark never blocks asking: the question on disk is the record.
- **Hooks:** the preset's hooks run the command for you (`docs/platform-notes.md` § The question tool's hooks); the
  hook acts only for the session the address names (`session:`), so a seat's hooks never mark.
- **A `?` nobody cleared:** a question withdrawn with `--orphan` from another pane leaves the `?` on the dead
  orchestrator's workspace, and so does an answer or withdrawal made from another orchestrator's pane (its own mark runs on its
  own row only); the `?` clears at that workspace's next mark or boot, or by hand (`superset workspaces update <id>
  --local --name "<name without the prefix>"`). A transient failure of the last unmark at close-out starts a retrier
  that stops at `closed` without unmarking: strip the `? ` by hand.
- **Your partner's own rename:** a rename between the command's read and its write is overwritten, and a `? ` the
  partner typed by hand is removed at the first run with nothing open. That is by design: the prefix is the mark's.
