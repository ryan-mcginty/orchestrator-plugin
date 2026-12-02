# Contributing

Thanks for helping. Changes go through pull requests, squash merged, with a conventional-commit title
(`fix: ...`, `feat: ...`, `docs: ...`). `CLAUDE.md` holds the working rules for agents; they apply to people too.

## Before you open a pull request

- Python is 3.9 compatible and standard library only; shell is POSIX `sh`.
- Run the unit suite, the shell suites and `tools/test_leak_check.sh` (see the README's Development section).
- Run `tools/leak-check.sh` before every commit. It scans for personal or private content, so keep real names, home
  paths, private repo names and credentials out of the tree.

## Use a GitHub noreply address for your commits

A commit carries the author email in its history for good. GitHub gives every account a noreply address of the form
`<id>+<username>@users.noreply.github.com`. Set it for this repository before your first commit:

```sh
git config user.email "<id>+<username>@users.noreply.github.com"
```

In your GitHub email settings, turn on "Keep my email addresses private" and "Block command line pushes that expose my
email", so a commit made with a personal address is refused instead of published. The leak check does not read author
or committer emails, so this is your own safeguard.

## Pull request text

The PR title and description become the squash commit message on `main`. Write them in plain words, with no secrets and
no personal details.
