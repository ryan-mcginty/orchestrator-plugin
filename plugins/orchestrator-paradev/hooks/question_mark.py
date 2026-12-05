#!/usr/bin/env python3
"""Keep the orchestrator's own sidebar row's `? ` current: run the mark at the question tool (PreToolUse and
PostToolUse), after a Bash call that ran `orch-questions`, and at every turn end (Stop, StopFailure).

It asks the core's `orch-questions hook-sync` (by its full path: a hook's PATH holds no plugin `bin/`) whether this
session is the online holder of a records folder; that call also files or records a form question (idempotent with
the core's own hook) and returns the records dir and the open count. Not the holder, no core, an older core: nothing
happens. Then it marks, every time (the mark is idempotent and bounded at 8 s per `superset` call). A transient
failure starts one detached retrier per records folder (`--retry`, gated on the session id, every 60 s, up to 240
attempts); a failure that needs a fix is said once per session, reason and channel: `additionalContext` for the
model at the question tool, `systemMessage` for the partner at a turn end.

`question_mark.py --retry <records>` is the retrier itself. It exits at once when another holds the lock.

The hook never blocks: every path exits 0, and nothing is printed but that one JSON object.
"""
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))

MAX_STDIN = 1 << 20
FORM_TOOL = "AskUserQuestion"
CONTEXT_EVENTS = ("PreToolUse", "PostToolUse")
TURN_END_EVENTS = ("Stop", "StopFailure")
REPORTED_KEEP_SECONDS = 14 * 86400


def wanted(data):
    """Whether this payload is one the mark follows."""
    event, tool = data.get("hook_event_name"), data.get("tool_name")
    if event in TURN_END_EVENTS:
        return True
    if event not in CONTEXT_EVENTS:
        return False
    if tool == FORM_TOOL:
        return not data.get("agent_id")  # a subagent's form is not the orchestrator's question
    if tool == "Bash" and event == "PostToolUse":
        command = (data.get("tool_input") or {}).get("command") if isinstance(data.get("tool_input"), dict) else None
        return isinstance(command, str) and "orch-questions" in command  # a subagent's call counts too
    return False


def report_once(data_dir, session, channel, reason):
    """True the first time this session reports this reason on this channel (an O_EXCL marker); prunes markers older
    than 14 days."""
    folder = os.path.join(data_dir, "mark-reported")
    os.makedirs(folder, exist_ok=True)
    now = time.time()
    for name in os.listdir(folder):
        try:
            if now - os.path.getmtime(os.path.join(folder, name)) > REPORTED_KEEP_SECONDS:
                os.unlink(os.path.join(folder, name))
        except OSError:
            pass
    key = hashlib.sha1(("%s\0%s\0%s" % (session, channel, reason)).encode("utf-8")).hexdigest()
    try:
        os.close(os.open(os.path.join(folder, key), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return False
    return True


def emit(event, text):
    if event in TURN_END_EVENTS:
        out = {"systemMessage": text}
    else:
        out = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def hook(raw):
    import workspacemark
    from paradevws import Stop

    data = json.loads(raw)
    if not isinstance(data, dict) or not wanted(data):
        return
    session, event = data.get("session_id"), data.get("hook_event_name")
    core = workspacemark.core_bin(PLUGIN_ROOT, os.environ)
    if not core or not isinstance(session, str) or not session:
        return
    records = None
    try:
        synced = workspacemark.hook_sync(core, raw, os.environ)
        if synced is None:
            return
        records, count = synced
        workspacemark.mark(count, None, timeout=workspacemark.HOOK_TIMEOUT)
    except Stop as stop:
        if stop.transient:  # a hook-sync that timed out has no records yet: the next hook or turn end tries again
            if records:
                workspacemark.start_retrier(os.path.abspath(__file__), records, session, os.environ)
            return
        channel = "system" if event in TURN_END_EVENTS else "context"
        if report_once(workspacemark.data_dir(__file__, os.environ), session, channel, str(stop)):
            emit(event, "orch-workspace-mark: the sidebar mark failed: %s. It cannot succeed until that is fixed; then "
                        "run orch-workspace-mark --dir %s --token <yours> once." % (stop, records or "<records>"))


def retrier(records):
    import workspacemark
    from paradevws import Stop

    session = os.environ.get("ORCH_MARK_SESSION")
    core = workspacemark.core_bin(PLUGIN_ROOT, os.environ)
    if not session or not core:
        return
    lock = workspacemark.take_lock(workspacemark.retry_lock_path(__file__, os.environ, records))
    if lock is None:
        return  # one retrier per records folder
    payload = json.dumps({"session_id": session, "hook_event_name": "Retry"})

    def attempt():
        try:
            synced = workspacemark.hook_sync(core, payload, os.environ)
            if synced is None or os.path.realpath(synced[0]) != os.path.realpath(records):
                return "refused"  # a re-seat, a clear, a close: this session no longer holds the address online
            workspacemark.mark(synced[1], None, timeout=workspacemark.HOOK_TIMEOUT)
            return "done"  # marked, unmarked or unchanged: the row matches the count (0 open needs no prefix)
        except Stop as stop:
            return "again" if stop.transient else "failed"

    with lock:
        workspacemark.retry(attempt, time.sleep)


def main(argv):
    if len(argv) == 2 and argv[0] == "--retry":
        retrier(argv[1])
        return
    raw = sys.stdin.read(MAX_STDIN + 1)
    if len(raw) <= MAX_STDIN:
        hook(raw)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except BaseException:  # the hook never blocks or breaks the session, and the retrier dies quietly
        pass
    sys.exit(0)
