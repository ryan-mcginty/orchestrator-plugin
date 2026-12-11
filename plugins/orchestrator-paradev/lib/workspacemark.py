"""The `? ` on the orchestrator's own sidebar row: the gate, the mark, the hook's run, the retrier and its lock.

`bin/orch-workspace-mark` (by hand) and `hooks/question_mark.py` (the hooks and the retrier) both call this; the bin
and the hook print. A failure is `paradevws.Stop`; `transient` says whether trying again later can fix it (the
`superset` call failed, timed out or printed nothing usable), as against a failure that needs a fix first (no
`superset`, no such row, a name that cannot be marked).
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import orcname
import privatefs
from paradevws import EXIT_FAILED, EXIT_REFUSED, Stop, entries, find, run

PREFIX = orcname.MARK
HOOK_TIMEOUT = 8
RETRY_INTERVAL = 60
RETRY_ATTEMPTS = 240
WORKSPACE_ENV = "ORCH_MARK_WORKSPACE"  # the row a by-hand --workspace run hands its retrier; a hook's has none


def holds(records, token, timeout=60):
    """The by-hand gate: `orch-inbox address get` (on the Bash tool's PATH) says this token holds it online."""
    proc = run(["orch-inbox", "address", "get", "--dir", records, "--token", token], timeout=timeout)
    if proc.returncode != 0:
        raise Stop(EXIT_REFUSED, "cannot read the address: %s" % (proc.stderr.strip() or proc.returncode))
    fields = {}
    for line in proc.stdout.splitlines():  # the last `holder:` line is the real one; an extra key may print earlier
        key, sep, value = line.partition(": ")
        if sep:
            fields[key.strip()] = value.strip()
    return fields.get("holder") == "yes" and fields.get("state") == "online"


def count_by_hand(records, timeout=60):
    """The open count for the bin, by `orch-questions list --count` on the Bash tool's PATH. A hook never calls this:
    a hook's PATH holds no plugin `bin/`, so it takes the count from `hook-sync`."""
    proc = run(["orch-questions", "list", "--dir", records, "--count"], timeout=timeout)
    try:
        if proc.returncode != 0:
            raise ValueError(proc.stderr.strip() or proc.returncode)
        return int(proc.stdout.strip())
    except ValueError as exc:
        raise Stop(EXIT_FAILED, "cannot count the open questions: %s" % exc)


def rename(entry, name, timeout=60):
    if name.startswith("-"):  # the unmark path renames `? -x` to `-x`; superset would read it as an option
        raise Stop(EXIT_REFUSED, "a workspace name starting with '-' is not passed to superset")
    proc = run(["superset", "workspaces", "update", str(entry.get("id")), "--local", "--name", name, "--json"],
               timeout=timeout)
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "the rename failed, so the name was not changed: %s"
                   % (proc.stderr.strip() or proc.returncode), transient=True)
    try:
        back = json.loads(proc.stdout)
    except ValueError:
        back = None
    if not isinstance(back, dict) or back.get("name") != name:
        raise Stop(EXIT_FAILED, "the update did not confirm the name %r" % name, transient=True)


def mark(count, workspace=None, timeout=60):
    """Make the row match the count: `? ` in front while `count` > 0, stripped at 0. Returns `(status, name)` with
    status `marked`, `unmarked` or `unchanged`. The tag set is never passed, so it is never replaced."""
    entry = find(entries(timeout=timeout), workspace)
    name = entry.get("name")
    if not isinstance(name, str):
        raise Stop(EXIT_FAILED, "the workspace has no name")
    if count > 0 and not name.startswith(PREFIX):
        if name.startswith("-"):  # the unmark would have to restore it, and a name like that is never passed to superset
            raise Stop(EXIT_REFUSED, "a workspace name starting with '-' is not marked: it could not be restored")
        rename(entry, PREFIX + name, timeout)
        return "marked", PREFIX + name
    if count == 0 and name.startswith(PREFIX):
        if not name[len(PREFIX):]:
            raise Stop(EXIT_FAILED, "the name is only the prefix; not renaming it to an empty name")
        rename(entry, name[len(PREFIX):], timeout)
        return "unmarked", name[len(PREFIX):]
    return "unchanged", name


def retry(attempt, sleep, interval=RETRY_INTERVAL, attempts=RETRY_ATTEMPTS):
    """Run `attempt()` until it returns something other than `again`, at most `attempts` times, `sleep(interval)`
    between tries. Counted, not timed: a laptop asleep past four hours wakes to one more attempt, not an exit.
    Returns the last result."""
    if interval <= 0 or attempts < 1:
        raise ValueError("retry needs interval > 0 and attempts >= 1 (interval %r, attempts %r)" % (interval, attempts))
    result = "again"
    for index in range(attempts):
        result = attempt()
        if result != "again":
            return result
        if index < attempts - 1:
            sleep(interval)
    return result


def derive_data_dir(script_path):
    """The plugin data dir implied by a cached install layout, or None (a copy of the core's `pointer.derive_data_dir`:
    plugins install separately)."""
    parts = os.path.realpath(script_path).split(os.sep)
    for i in range(len(parts) - 4):
        if parts[i] == "plugins" and parts[i + 1] == "cache" and i + 4 < len(parts):
            ident = re.sub(r"[^A-Za-z0-9_-]", "-", "%s@%s" % (parts[i + 3], parts[i + 2]))
            return os.sep.join(parts[:i] + ["plugins", "data", ident])
    return None


def data_dir(script_path, env):
    """The install layout's data dir first, so the hook and the bin agree on a cached install (the bin's environment
    has no `CLAUDE_PLUGIN_DATA`, a hook's does); then `CLAUDE_PLUGIN_DATA`; then a per-user folder under the temp dir.
    Never a records folder. A plugin loaded in place has no install layout, so there the hook and the bin can hold
    different retry locks and two retriers can run; each re-checks the holder and writes the same name."""
    found = derive_data_dir(script_path) or env.get("CLAUDE_PLUGIN_DATA")
    if found:
        return found
    fallback = os.path.join(tempfile.gettempdir(), "orchestrator-paradev-%d" % os.getuid())
    if not privatefs.safe_dir(fallback):  # an OSError, not None from take_lock: that one reads as "another holder"
        raise OSError("%s is a link or another user's folder; not written through" % fallback)
    return fallback


def retry_lock_path(script_path, env, records, session, workspace=None):
    """One lock per records folder, session and row: a retrier sleeping for a predecessor session is no coverage for
    its successor, which starts its own (the predecessor's exits at its next attempt, on the changed session), and a
    retrier for the env/cwd row is no coverage for a `--workspace` row. With no workspace the key is records and
    session alone, the key every hook's retrier uses."""
    key = "%s\0%s" % (os.path.realpath(records), session)
    if workspace:
        key += "\0" + workspace
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return os.path.join(data_dir(script_path, env), "mark-retry", digest + ".lock")


def take_lock(path):
    """An open file holding an exclusive lock on `path`, or None when another process holds it."""
    privatefs.make_dirs(os.path.dirname(path))
    fh = os.fdopen(privatefs.open_lock(path), "r+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def lock_held(path):
    """True when another process holds the lock at `path`. Raises OSError when the lock cannot be written."""
    fh = take_lock(path)
    if fh is None:
        return True
    fh.close()
    return False


def start_retrier(hook_script, records, session, env, workspace=None):
    """Start the detached retrier for `records`, `session` and row unless one holds its lock. Returns `started`, `running`, or
    `unavailable: <why>` when the lock cannot be written or the child cannot start (a retrier there could never take
    the lock). The child gets the session id in its environment, never a token, and holds nothing of the caller's:
    no stdio, own session, so a hook or a command that starts it never waits on it. `workspace` (the bin's
    `--workspace`) is handed to the child as `ORCH_MARK_WORKSPACE`."""
    try:
        if lock_held(retry_lock_path(hook_script, env, records, session, workspace)):
            return "running"
        child_env = dict(env, ORCH_MARK_SESSION=session)
        child_env.pop(WORKSPACE_ENV, None)  # the row is this call's to name, never one inherited from the caller
        if workspace:
            child_env[WORKSPACE_ENV] = workspace
        subprocess.Popen([sys.executable, hook_script, "--retry", records], env=child_env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except OSError as exc:
        return "unavailable: %s" % exc
    return "started"


def core_bin(plugin_root, env, marker="orch-questions"):
    """The core plugin's bin/ directory holding `marker` (a core command), or None. From installed_plugins.json
    (`orchestrator@<marketplace>`), else the sibling of this plugin (a marketplace loaded in place). A copy of
    `orchestrator-nx`'s lookup: plugins install separately."""
    cfg = env.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        with open(os.path.join(cfg, "plugins", "installed_plugins.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    plugins = data.get("plugins") if isinstance(data, dict) and isinstance(data.get("plugins"), dict) else {}
    for name, items in sorted(plugins.items()):
        if name.split("@")[0] != "orchestrator" or not isinstance(items, list):
            continue
        for item in items:
            path = item.get("installPath") if isinstance(item, dict) else None
            if path and os.path.isfile(os.path.join(path, "bin", marker)):
                return os.path.join(path, "bin")
    sibling = os.path.join(os.path.dirname(plugin_root), "orchestrator", "bin")
    return sibling if os.path.isfile(os.path.join(sibling, marker)) else None


def hook_sync(core, payload_text, env, timeout=10, context=False):
    """Run the core's `orch-questions hook-sync` by its full path with `payload_text` on stdin. Returns
    `(records, count, line)` when this session is the online holder (`line`: the model's line for a form question
    when `context` asked for it and this call said it first, else None); None when it is not (exit 3). Raises Stop for an exit
    2 (an older core without the subcommand, or a payload it cannot read) or anything else unreadable."""
    if context:
        env = dict(env, ORCH_HOOK_SYNC_CONTEXT="1")
    try:
        proc = subprocess.run([sys.executable, os.path.join(core, "orch-questions"), "hook-sync"], input=payload_text,
                              capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise Stop(EXIT_FAILED, "orch-questions hook-sync timed out", transient=True)
    except OSError as exc:
        raise Stop(EXIT_FAILED, "could not run orch-questions hook-sync: %s" % exc)
    if proc.returncode == 3:
        return None
    lines = proc.stdout.splitlines()
    said = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
    if proc.returncode == 0 and len(lines) in (2, 3) and lines[1].strip().isdigit():
        try:
            line = json.loads(lines[2]) if len(lines) == 3 else None
        except ValueError:
            line = None
        return lines[0], int(lines[1]), line if isinstance(line, str) else None
    if proc.returncode in (0, 2):  # an older core without the subcommand, or output it cannot parse
        raise Stop(EXIT_FAILED, "the core plugin at %s gave no hook-sync answer (exit %s%s): update it"
                   % (core, proc.returncode, ": " + said if said else ""))
    raise Stop(EXIT_FAILED, said or "orch-questions hook-sync failed (exit %s)" % proc.returncode)


RETRIER_STARTED = ("-> a retrier re-tries the mark every 60 s, up to 240 times, and stops once the row is right or you "
                   "no longer hold the address. It is not a task of this session: it never holds a turn end or a "
                   "re-seat. Nothing to do")
RETRIER_RUNNING = "-> a retrier is already running for these records: nothing to do"
NO_SESSION = "-> no session id here, so no retrier: run this command again later"
NOT_HERE = ("-> no retrier (this session is not the online holder the hooks act for): run this command again later")
NEEDS_FIX = "-> the mark cannot succeed until that is fixed; then run this command once"


def after_failure(stop, hook_script, plugin_root, records, env, workspace=None):
    """The one `->` line the bin prints after an exit-1 failure. Transient: start the retrier, gated on this
    session's id (from the Bash tool's environment), and only when that session is the online holder the hooks act
    for, since the retrier's every attempt is gated the same way. Deterministic: say it needs a fix first. `workspace`
    is the bin's `--workspace`; the retrier marks that row."""
    if not stop.transient:
        return NEEDS_FIX
    session = env.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        return NO_SESSION
    core = core_bin(plugin_root, env)
    try:
        synced = hook_sync(core, json.dumps({"session_id": session, "hook_event_name": "Retry"}), env) if core else None
    except Stop:
        synced = None
    if synced is None or os.path.realpath(synced[0]) != os.path.realpath(records):
        return NOT_HERE
    started = start_retrier(hook_script, records, session, env, workspace)
    if started.startswith("unavailable"):
        return "-> no retrier (%s): run this command again later" % started
    return RETRIER_STARTED if started == "started" else RETRIER_RUNNING


# --- The hook (`hooks/question_mark.py`): which payloads it follows, its run, and the retrier's run. ---------------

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
        return isinstance(command, str) and re.search(r"orch?-questions", command) is not None  # a subagent's call counts too
    return False


def report_once(folder_root, session, channel, reason, now=None):
    """True the first time this session reports this reason on this channel (an O_EXCL marker); prunes markers older
    than 14 days."""
    folder = os.path.join(folder_root, "mark-reported")
    privatefs.make_dirs(folder)
    now = time.time() if now is None else now
    for name in os.listdir(folder):
        try:
            if now - os.path.getmtime(os.path.join(folder, name)) > REPORTED_KEEP_SECONDS:
                os.unlink(os.path.join(folder, name))
        except OSError:
            pass
    key = hashlib.sha1(("%s\0%s\0%s" % (session, channel, reason)).encode("utf-8")).hexdigest()
    try:
        os.close(privatefs.open_new(os.path.join(folder, key)))
    except FileExistsError:
        return False
    return True


def hook_output(event, text):
    """The one JSON object the hook prints: `systemMessage` for the partner at a turn end, `additionalContext` for the
    model at the question tool."""
    if event in TURN_END_EVENTS:
        return {"systemMessage": text}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def run_hook(raw, hook_script, plugin_root, env):
    """One hook payload (`raw`, the stdin text): the object to print, or None. Marks every time it is the holder's
    session (the mark is idempotent and bounded); a transient failure starts the retrier, and a failure that needs a
    fix is said once per session, reason and channel."""
    data = json.loads(raw)
    if not isinstance(data, dict) or not wanted(data):
        return None
    session, event = data.get("session_id"), data.get("hook_event_name")
    core = core_bin(plugin_root, env)
    if not core or not isinstance(session, str) or not session:
        return None
    records, line = None, None
    try:
        synced = hook_sync(core, raw, env, context=True)
        if synced is None:
            return None
        records, count, line = synced
        mark(count, None, timeout=HOOK_TIMEOUT)
    except Stop as stop:
        if stop.transient:  # a hook-sync that timed out has no records yet: the next hook or turn end tries again
            said = line
            if records:
                started = start_retrier(hook_script, records, session, env)
                if started.startswith("unavailable"):  # no retrier will ever run: say so, though the store may fail
                    note = ("orch-workspace-mark: the sidebar mark failed and no retrier could start (%s): run "
                            "orch-workspace-mark --dir %s --token <yours> once" % (started[len("unavailable: "):], records))
                    said = "%s %s" % (line, note) if line else note
            return hook_output(event, said) if said else None
        channel = "system" if event in TURN_END_EVENTS else "context"
        try:
            first = report_once(data_dir(hook_script, env), session, channel, str(stop))
        except OSError:  # the marker store is unwritable: say it rather than lose it
            first = True
        if first:
            failed = ("orch-workspace-mark: the sidebar mark failed: %s. It cannot succeed until that is fixed; then "
                      "run orch-workspace-mark --dir %s --token <yours> once." % (stop, records or "<records>"))
            return hook_output(event, "%s %s" % (line, failed) if line else failed)
        return hook_output(event, line) if line else None
    return hook_output(event, line) if line else None


def run_retrier(records, hook_script, plugin_root, env, sleep=time.sleep):
    """The detached retrier for `records`: one per folder, session and row (its lock), gated on the session id it was
    started with (`ORCH_MARK_SESSION`), marking the row `ORCH_MARK_WORKSPACE` names when a `--workspace` run started
    it, else the env/cwd row; stops once the row is right, the session no longer holds the address online, a failure
    needs a fix, or the attempts run out."""
    session = env.get("ORCH_MARK_SESSION")
    core = core_bin(plugin_root, env)
    if not session or not core:
        return
    workspace = env.get(WORKSPACE_ENV) or None
    try:
        lock = take_lock(retry_lock_path(hook_script, env, records, session, workspace))
    except OSError:
        return  # the lock folder is not ours or not writable: no retrier, as on any other lock failure
    if lock is None:
        return  # one retrier per records folder, session and row
    attempt = retry_attempt(core, json.dumps({"session_id": session, "hook_event_name": "Retry"}), records, env,
                            workspace)
    with lock:
        retry(attempt, sleep)


VERIFY_ROUNDS = 3


def retry_attempt(core, payload, records, env=None, workspace=None):
    """The retrier's `attempt()`: read the count, mark, then read the count and the row again, and say `done` only
    when the row matches the count read after the write. A question filed between the first read and the write
    would otherwise leave the form open with no mark (the stale count wins the write). A mismatch re-marks at once,
    up to `VERIFY_ROUNDS` times, then `again` (the next try is a minute on)."""
    env = os.environ if env is None else env

    def synced():
        got = hook_sync(core, payload, env)
        if got is None or os.path.realpath(got[0]) != os.path.realpath(records):
            return None
        return got[1]

    def attempt():
        try:
            count = synced()
            if count is None:
                return "refused"  # a re-seat, a clear, a close: this session no longer holds the address online
            for _ in range(VERIFY_ROUNDS):
                mark(count, workspace, timeout=HOOK_TIMEOUT)
                count = synced()
                if count is None:
                    return "refused"
                name = find(entries(timeout=HOOK_TIMEOUT), workspace).get("name")
                if isinstance(name, str) and name.startswith(PREFIX) == (count > 0):
                    return "done"  # the row matches the count read after the write (0 open needs no prefix)
            return "again"
        except Stop as stop:
            return "again" if stop.transient else "failed"
    return attempt
