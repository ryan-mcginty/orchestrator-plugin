# Archive a workspace

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Archive a workspace

This is the command core's close-out rule calls (`orchestrator` § *One workspace per slice*). Run it only once every
condition there holds, each re-checked right before acting, because archiving removes the worktree folder with any
uncommitted change in it:

1. The PR has merged, read from the forge.
2. The seat validated its continuation, or had nothing to hand over.
3. Every only-copy in the worktree was copied out and the copy verified.
4. `git -C <worktree> status --porcelain` is empty, and the local head equals the merged PR's head (`git -C
   <worktree> rev-parse HEAD` against the PR's `headRefOid`; if the forge advanced the branch past your head, fetch and check that every local
   commit is in the PR's head).
5. No process the seat started is still running in the worktree.

A seat with no PR (a review seat, a brainstorm seat): conditions 1 and the PR-head half of 4 do not apply;
`git -C <worktree> status --porcelain` is empty and every local commit is on a remote ref; a brainstorm seat's `git -C
<worktree> rev-parse HEAD` must also equal the `base=` on its roster row (it commits nothing). A brainstorm seat's `git status --porcelain --ignored` equals the baseline file written at its start; on a
difference in the `--ignored` listing alone, read each new entry and copy out any only copy first.

Then `superset workspaces archive <workspace id> --local --json`, as a background task when the worktree holds large
dependency trees: it deletes the folder, and a large delete blocks your session for its whole run. Check that the id
is in `deleted` and that `failed` is empty, then run `orch-roster --dir <records> retire <name> archived=<iso>`, which keeps the workspace id in the file's `retired` row; copy it to the history file under its own `##` heading when the record is trimmed (`orchestrator` § *Writing the record*): an
effort's close-out finds archived workspaces only by those ids. The branch survives an archive; delete it only if your
partner's policy says so. One stated exception: a brainstorm seat's branch is deleted after the archive when `git
rev-parse <branch>` equals the row's `base=`, because it then holds nothing.

## Closing out the effort

The backend steps of the `orchestrator` skill's `references/effort-lifecycle.md` (§ Closing out the effort). The end
state is no `<domain>` folder in the sidebar. Read from the app's code (version in `docs/platform-notes.md`), not
seen: a folder is derived from the tags of workspaces that are not archived; an archive keeps the archived
workspace's tag; a folder ever collapsed, renamed or recoloured in the app is a stored row that only the app's delete
removes.

- **Each remaining domain workspace, one at a time, as one unit:** record its id in your continuation, re-check the
  conditions above, archive it, check the id is in `deleted`, then `superset workspaces update <id> --local
  --clear-tags`. Never clear the tags of a workspace you are not archiving in that unit: the tag is how a later look
  finds it, and a seat your partner keeps keeps its tags.
- **Workspaces archived earlier:** clear the tags by id of each one whose id you still have (the history file, the
  continuation), and report any you cannot identify: an un-archive would bring its tag, and the folder, back.
- **Your own workspace, last.** The final report ends with these commands, run from outside the worktree, and the
  look that decides:

  ```
  superset workspaces archive <your workspace id> --local --json
  superset workspaces update <your workspace id> --local --clear-tags
  git -C <another checkout of the repo> branch -D <your branch, only if the close-out's step 1 recorded it>
  rmdir <the branch-prefix parent the archive left empty>
  ```

  "After they run, look at the sidebar: if the `<domain>` folder is still there, delete it there (delete, not
  hide)." `rmdir` only a parent the archive left empty, never `rm -r`. If your partner named you to run it: one
  chained call as your literal last call, `cd` out of the worktree first and the tag cleared before the archive
  (`cd <outside the worktree> && superset workspaces update <id> --local --clear-tags && superset workspaces archive
  <id> --local --json`). The archive ends the session that runs it, so nothing chained after it runs; the branch
  delete, the `rmdir` and the look stay your partner's.
