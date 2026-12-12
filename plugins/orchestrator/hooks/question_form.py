#!/usr/bin/env python3
"""The question tool's hook (PreToolUse and PostToolUse, matcher `AskUserQuestion`): files each form question on disk
before the form shows and records each reply when it returns, so the footer and a backend's sidebar mark count it.

It acts only for the records folder whose address names this session and is online (`questioncount.here_records`),
and every write re-checks that under the records lock (`questions._session_holder`). It prints one JSON object with
`additionalContext` for the model (what was filed or recorded, what to do next), or nothing. It never denies the tool
and always exits 0: a failure is a line for the model, and a failure to print is swallowed.

In a registered seat's session it also moves the seat's waiting entry (`seatreg.sync`): waiting while the form is open,
idle once it returns. That part prints nothing.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def main():
    # Imported here, inside the never-fail wrapper: a missing lib/ must still print nothing and exit 0.
    from orchlib import questions

    raw = sys.stdin.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        return 0
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return 0
    try:
        from orchlib import seatreg

        seatreg.sync(os.environ, data)
    except Exception:  # the waiting entry is a signal; its failure never stops the form's filing
        pass
    _records, line = questions.form_hook(os.environ, data)
    if line:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": data.get("hook_event_name"),
                                                            "additionalContext": line}}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # the hook never blocks or breaks the session
        pass
    sys.exit(0)
