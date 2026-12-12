#!/usr/bin/env python3
"""Record a per-session state file on UserPromptSubmit, Stop, StopFailure and SessionEnd (the SessionStart record is the
dispatcher's: `session_start.py`). `gate.sh state` starts it only in a marked or watched session.

The file (<plugin data dir>/sessions/<session_id>.json) says what the session last did: whether a turn is open, when
it last opened or closed, the Claude process, the backend terminal, the last assistant line. `orch-check-in` reads it.
The files hold session content, so the directory is 0700 and each file 0600; they are pruned 14 days after their last
write.

After the record, it applies the event to a registered seat's waiting entry (`seatreg.sync`): a seat in `every-turn`
mode waits at its turn's end, and a prompt the partner typed or the session ending clears it.

The hook observes; it never blocks. Exit status is always 0 and every path prints nothing.
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def main():
    # Imported here, inside the never-fail wrapper: a missing lib/ must still print nothing and exit 0.
    from orchlib import activation, pointer, sessionstate

    try:
        raw = sys.stdin.read(MAX_STDIN + 1)
        if len(raw) > MAX_STDIN:
            return 0
        data = json.loads(raw or "{}")
    except (ValueError, OSError):
        return 0
    if not isinstance(data, dict):
        return 0
    data_dir = pointer.data_dir_for(None, os.environ, __file__)
    if not data_dir:
        return 0
    now = time.time()
    sessionstate.record(data_dir, data, os.environ, now, sessionstate.default_ps)
    activation.touch(data_dir, data.get("session_id"), now)
    try:
        from orchlib import seatreg  # after the record: a prompt is compared with the previous Stop's cron prompts

        seatreg.sync(os.environ, data, data_dir, now)
    except Exception:  # the waiting entry is a signal; its failure never touches the record above
        pass
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:  # the hook observes; no failure may block or print
        code = 0
    sys.exit(0 if code is None else code)
