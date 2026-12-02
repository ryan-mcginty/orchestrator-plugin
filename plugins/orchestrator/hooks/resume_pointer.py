#!/usr/bin/env python3
"""SessionStart(clear) hook: after a human /clear, point the new session at the continuation to read.

Reads the pointer recorded for this project by `orch-resume-pointer set`, prints it as additionalContext
("Read <path> and continue from it."), and deletes it so it fires once. Pointers older than 24 hours are dropped.
Only source == "clear" injects. The hook is read-only apart from deleting pointers, and it never fails loudly:
exit status is always 0.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE), "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import pointer  # noqa: E402


def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return 0
    if not isinstance(payload, dict) or payload.get("source") != "clear":
        return 0
    data_dir = os.environ.get("CLAUDE_PLUGIN_DATA")
    cwd = payload.get("cwd")
    if not data_dir or not cwd:
        return 0
    pointer.sweep_stale(data_dir)
    path = pointer.find(data_dir, cwd)
    record = pointer.read(path)
    if record is None:
        pointer.remove(path)  # unreadable leftovers are dropped
        return 0
    pointer.remove(path)
    target = record["path"]
    if os.path.isfile(target):
        text = "Read %s and continue from it." % target
    else:
        text = (
            "The continuation recorded for this project (%s) no longer exists. Ask your human for the current "
            "continuation path." % target
        )
    json.dump({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}, sys.stdout)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:
        code = 0
    sys.exit(code)
