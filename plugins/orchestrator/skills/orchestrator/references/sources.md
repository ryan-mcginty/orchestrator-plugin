# An effort that spans repos

How to read another repo's profile and personal file when an effort spans repos; reached from
`orchestrator` § What this skill reads first, which holds the rule and when it applies.

## An effort that spans repos

- **Take another repo's profile from a checkout on this machine** (no checkout: ask your partner).
  `orch-profile-detect --cwd <checkout>` names its remote and default branch, never a fixed `origin`: run
  `git -C <checkout> fetch <that remote>` (the only write there), then the `cat-file`/`show` form of `orchestrator`
  § What this skill reads first with `-C <checkout>`.
- The detect command's `--personal-path` and `--effective` take `--cwd` too; `--effective` reads that working tree
  first, so it can differ from the default branch's copy.
- A subagent may return the review row and bar verbatim to a file.
- **Your continuation records each repo and its checkout path.**
