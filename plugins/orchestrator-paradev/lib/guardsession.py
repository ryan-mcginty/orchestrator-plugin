"""Is this session one a records folder names? The close guard hook's question, answered by the core's finder.

`is_guarded(session_id, core, env)` runs `orch-inbox address find --session <id>` by its full path (a hook's PATH holds no
plugin `bin/`) and reads its answer; the scan itself, the one address parser and the policy's records root are the core's
(one scanner, one parser). A session is guarded when a folder names it in `session:` (any state), `closed_session:` or `prev_session:`.

Finder exits: 0 at least one `match` line; 1 no match, printing a `none` line first (and a `skipped <folder>: <reason>` line
for each folder it could not read); 2 bad input, which is also what an older core without `find` answers. Exit 1 without the
`none` line is a crash, and any other exit or a timeout is a failure: all of those come back as a `note`, never as a
verdict, so the hook says so instead of allowing in silence. No `sys.exit` here.
"""
import collections
import os
import subprocess
import sys

TIMEOUT = 5  # seconds: the hook's own timeout is 10

Guard = collections.namedtuple("Guard", "guarded note skipped")


def is_guarded(session_id, core, env, timeout=TIMEOUT):
    """Guard(guarded, note, skipped). `note` is a sentence when the finder could not answer (guarded is then False);
    `skipped` is the list of `skipped ...` lines of a clean no-match."""
    argv = [sys.executable, os.path.join(core, "orch-inbox"), "address", "find", "--session", session_id]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return Guard(False, "the session finder timed out after %d s" % timeout, [])
    except (OSError, ValueError) as exc:
        return Guard(False, "could not run the session finder: %s" % exc, [])
    lines = proc.stdout.splitlines()
    if proc.returncode == 0 and any(line.startswith("match ") for line in lines):
        return Guard(True, None, [])
    if proc.returncode == 1 and lines[:1] == ["none"]:
        return Guard(False, None, [line for line in lines[1:] if line.startswith("skipped ")])
    if proc.returncode == 2:
        return Guard(False, "the core plugin has no session finder (`orch-inbox address find`): update the orchestrator plugin", [])
    return Guard(False, "the session finder answered unreadably (exit %d)" % proc.returncode, [])
