#!/usr/bin/env python3
"""Warn about a turn's final prose ask that no open question names, at Stop, in the orchestrator's pane only.

A regex gate nominates the turn, a Haiku child process (`orchlib/proseaskjudge.py`) judges it, and on an ASK verdict
one `{"systemMessage": ...}` line goes to the partner: nothing reaches the model (no context, no block). Every
nominated turn is logged to <plugin data dir>/prose-ask/fires.jsonl (0600; lines older than 14 days are dropped), and
a later outcome line says whether a question was filed afterwards. Exit status is always 0.
`prose_ask_check` (userConfig) turns it off. The judge's child inherits `ORCH_PROSE_ASK_JUDGE`, on which this hook
exits first, so the child can never start another judge.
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
    _line, warn = proseask.decide(os.environ, data, time.time(), data_dir, manifest)
    if warn:
        sys.stdout.write(json.dumps({"systemMessage": warn}) + "\n")
    return 0


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # the hook only logs; no failure may block or print
        pass
    sys.exit(0)
