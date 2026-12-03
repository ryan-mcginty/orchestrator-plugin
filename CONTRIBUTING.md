# Contributing

Thanks for helping. Changes go through pull requests, squash merged, with a conventional-commit title
(`fix: ...`, `feat: ...`, `docs: ...`). `CLAUDE.md` holds the working rules for agents; they apply to people too.

## Before you open a pull request

- Python is 3.9 compatible and standard library only; shell is POSIX `sh`.
- Run the unit suite, the shell suites and `tools/test_leak_check.sh` (see the README's Development section).
- Run `tools/leak-check.sh` before every commit. It scans for personal or private content, so keep real names, home
  paths, private repo names and credentials out of the tree.

## Continuous integration

Every pull request and every push to `main` runs the test suites on GitHub Actions (`.github/workflows/ci.yml`): the
unit and shell suites on Linux (`python:3.9-slim`) and on macOS, and the leak check on the tree and the history. Run
`sh tools/ci-suites.sh` locally to see what it sees (set `CI_REQUIRE_PY=3.9` and the skip counts from `ci.yml` to see
the version and skip gates too). The leak check's `--history` scans every commit on every branch of
the clone, so one stale branch holding a hit turns every pull request red: delete the branch or fix the hit. The
private leak patterns stay a local check (`CLAUDE.md`, Leak check); CI uses the public ones only. CI runs the leak check
and its allow-lists from the pull request's own checkout, so review any change to `tools/leak-check.sh`, its pattern
files or `tools/leak-history-accepted.txt` by hand. The unit and lane jobs compare each suite's skip count to the one
measured on that runner (`CI_EXPECT_UNIT_SKIPS`, `CI_EXPECT_LANE_SKIPS` in `ci.yml`): when you add a test that skips on
one platform, update the count in the same pull request. `CI_SUITES_SKIP=lane` leaves out the lane suite when another
session holds the lane lock on your machine.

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
