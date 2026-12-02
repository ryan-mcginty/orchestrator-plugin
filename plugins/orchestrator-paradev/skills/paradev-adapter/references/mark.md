# Mark open questions on your row

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Mark open questions on your row

While you have open questions, your own sidebar row starts with `? ` so your partner sees at a glance that you wait
on them. The prefix belongs to this command: `orch-workspace-mark --dir <records> --token <yours>`. It counts your
open questions (`orch-questions list --dir <records> --count`, the footer's own scan, so a file it can't parse
counts), then adds or strips exactly that leading `? ` on your workspace's name and prints `marked: <name>`,
`unmarked: <name>` or `unchanged: <name>`. It never passes `--tag`.

- **When:** at boot, and after each `orch-questions add`, `answer` and `withdraw`. Not after `acted`: that never
  changes the open count.
- **Whose row:** only yours (`$SUPERSET_WORKSPACE_ID`, or `--workspace <id>`). It refuses (exit 3, nothing renamed)
  unless your token holds the address, so a seat, or you standing in a seat's worktree, cannot mark a row that
  isn't yours. Exit 1 renamed nothing, or the rename was not confirmed: report it once and carry on; a failed mark
  never blocks asking, the question on disk is the record.
- **A `?` nobody cleared:** a question withdrawn with `--orphan` from another pane leaves the `?` on the dead
  orchestrator's workspace, and so does an answer or withdrawal made from another orchestrator's pane (its own mark runs on its
  own row only); the `?` clears at that workspace's next mark or boot, or by hand (`superset workspaces update <id>
  --local --name "<name without the prefix>"`).
- **Your partner's own rename:** a rename between the command's read and its write is overwritten, and a `? ` the
  partner typed by hand is removed at the first run with nothing open. That is by design: the prefix is the mark's.
