#!/usr/bin/env python3
"""Close guard hook: a PreToolUse hook on Bash that logs (default) or refuses a raw destructive `superset`/`paradev` verb
(`panes close`, `terminals close`, `workspaces archive`, `stop`, ...) in a session a records folder names, and points at
`orch-close`.

It ships log-only: on such a call in a guarded session it exits 0 and appends one would-refuse line under
`$CLAUDE_PLUGIN_DATA/close-guard/`. The `close_guard_mode` option set to `refuse` makes it exit 2 with the reason. The
logic (the detector, the session check, the log, the refusal text, what the hook cannot cover and who is not guarded) is
`lib/closehook.py`'s, with its docstring; this file reads stdin, prints and exits. The platform facts it rests on are in
docs/platform-notes.md § Close guard hook.

Every failure of the hook's own, a missing lib included, is a `systemMessage` note and exit 0: it never blocks or breaks
the session. Only the refusing mode exits 2.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def main():
    raw = sys.stdin.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        return 0, "", "close guard: the hook input is over 1 MiB, so the call was allowed"
    import closehook  # inside the never-fail wrapper: a missing lib/ is a note, not a crash

    out = closehook.run(raw, dict(os.environ), PLUGIN_ROOT)
    return out.code, out.stderr, out.message


if __name__ == "__main__":
    code, stderr, message = 0, "", None
    try:
        code, stderr, message = main()
    except BaseException as exc:  # a broken helper must not wedge every Bash call
        code, stderr = 0, ""
        message = "close guard: internal error (%s: %s); the Bash call was allowed" % (type(exc).__name__, exc)
    if stderr:
        sys.stderr.write(stderr)
    if message and code != 2:  # one JSON object on stdout, never beside a refusal
        json.dump({"systemMessage": message}, sys.stdout)
    sys.exit(code if code == 2 else 0)
