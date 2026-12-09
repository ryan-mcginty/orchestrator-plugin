#!/usr/bin/env python3
"""The plugin's one SessionStart hook (every source). Thin: the logic is `orchlib.activation.session_start`.

It points a session cleared by `/clear` at the continuation to read (the resume pointer), marks a session that is an
orchestrator's or a seat's, watches one that may be a seat's, and records the start in the session's state file. In a
plain session it writes nothing. It runs on every source and is not gated: the gates of the other hooks depend on what
it writes, and Claude Code awaits it before the session's first prompt.

It never fails loudly: exit status is always 0, and whatever it printed before a failure stands.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE), "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def emit(obj):
    json.dump(obj, sys.stdout)
    sys.stdout.flush()


def main():
    from orchlib import activation, pointer  # inside the wrapper: a missing lib/ must still exit 0

    try:
        raw = sys.stdin.read(MAX_STDIN + 1)
        if len(raw) > MAX_STDIN:
            return 0
        payload = json.loads(raw or "{}")
    except (ValueError, OSError):
        return 0
    if not isinstance(payload, dict):
        return 0
    activation.session_start(payload, os.environ, pointer.data_dir_for(None, os.environ, __file__), emit=emit)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:  # the hook observes; no failure may block or print
        code = 0
    sys.exit(0 if code is None else code)
