#!/usr/bin/env python3
"""Two checks at Stop, in the orchestrator's pane only: a turn's final prose ask that no open question names, then
(`orchlib/idlestop.py`) a turn that announces its next step and ends with nothing running. At most one line in all.

A regex gate nominates the turn, a Haiku child process (`orchlib/proseaskjudge.py`) judges it, and on an ASK verdict
one `{"systemMessage": ...}` line goes to the partner: nothing reaches the model (no context, no block). Every
nominated turn is logged to <plugin data dir>/prose-ask/fires.jsonl (0600; lines older than 14 days are dropped), and
a later outcome line says whether a question was filed afterwards. Exit status is always 0.
`prose_ask_check` (userConfig) turns it off, and `idle_stop_check` the second check; each switches its own only. The judge's child inherits `ORCH_PROSE_ASK_JUDGE`, on which this hook
exits first, so the child can never start another judge.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time

STARTED = time.monotonic()  # the idle-stop check's deadline counts from here

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def main():
    # Imported inside the never-fail wrapper: a missing lib/ must still print nothing and exit 0.
    from orchlib import pointer, proseask, proseaskjudge

    if os.environ.get(proseaskjudge.CHILD_ENV):
        return 0
    try:
        raw = sys.stdin.read(MAX_STDIN + 1)
        if len(raw) > MAX_STDIN:
            return 0
        data = json.loads(raw or "{}")
    except (ValueError, OSError):
        return 0
    data_dir = pointer.data_dir_for(None, os.environ, __file__)
    if not data_dir:
        return 0
    manifest = os.path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json")
    spoken = False
    try:
        _line, warn = proseask.decide(os.environ, data, time.time(), data_dir, manifest)
        if warn:
            spoken = True
            _say(warn)  # said before the next check starts, so nothing it does can take the line back
    except Exception:
        pass  # this check's failure must not stop the next one
    from orchlib import idlestop

    # The second check must not run into the hook's timeout, which loses the output of the whole hook: at its own
    # deadline the process ends itself (at least a second in, so a late start can still log `time`).
    signal.signal(signal.SIGALRM, lambda *_: os._exit(0))
    signal.setitimer(signal.ITIMER_REAL, max(idlestop.DEADLINE_SECONDS - (time.monotonic() - STARTED), 1.0))
    warn = idlestop.decide(os.environ, data, time.time(), data_dir, manifest, spoken,
                           lambda: idlestop.DEADLINE_SECONDS - (time.monotonic() - STARTED))
    if warn:
        _say(warn)
    return 0


def _say(text):
    sys.stdout.write(json.dumps({"systemMessage": text}) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # the hook only logs; no failure may block or print
        pass
    sys.exit(0)
