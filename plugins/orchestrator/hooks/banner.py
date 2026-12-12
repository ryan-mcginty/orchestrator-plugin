#!/usr/bin/env python3
"""The orchestrator's startup banner (`PostToolUse` and `PostToolUseFailure`, Bash). Thin: the logic is
`orchlib.banner`.

`gate.sh banner` starts it only while `orch-boot` has armed this session's flag (the gate needs the session id in the
environment, which is where this reads it too). It takes the flag and prints the banner as one `systemMessage`, which
Claude Code shows to the partner and does not send to the model. A subagent's Bash call (its payload names a string
`agent_id`; its hook messages are not drawn in the main view) leaves the flag for the main session's next call.

It never fails loudly: exit status is always 0.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE), "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def main():
    from orchlib import banner, pointer  # inside the wrapper: a missing lib/ must still exit 0

    try:
        raw = sys.stdin.read(MAX_STDIN + 1)
        payload = json.loads(raw or "{}") if len(raw) <= MAX_STDIN else None
    except (ValueError, OSError):
        return 0
    if not isinstance(payload, dict) or isinstance(payload.get("agent_id"), str):
        return 0
    text = banner.take(pointer.data_dir_for(None, os.environ, __file__), os.environ.get("CLAUDE_CODE_SESSION_ID"))
    if text:
        json.dump({"systemMessage": text}, sys.stdout)
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:  # the hook observes; no failure may block or print
        code = 0
    sys.exit(0 if code is None else code)
