# Security policy

## Reporting a vulnerability

Report it privately through GitHub: open this repository's **Security** tab and choose **Report a vulnerability**.
Please do not open a public issue, pull request or discussion for a vulnerability: those are readable by everyone
before a fix exists.

Say what you found, the plugin and version (`claude plugin list`), and how to reproduce it. Leave out real names, home
paths, tokens and other private content; paste only the lines that matter.

## Supported versions

Only the latest release is supported. A fix ships as a new release; older releases are not patched.

## Scope

In scope: the plugins under `plugins/` (their skills, hooks, commands and bin scripts) and the release workflow
(`.github/workflows/`, `tools/release.py` and `tools/release_push.py`).

Out of scope: Claude Code itself, GitHub, and the other tools the plugins call; report those to their own projects.
