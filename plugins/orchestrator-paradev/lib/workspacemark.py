"""The `? ` on the orchestrator's own sidebar row: the gate, the mark, the retrier's loop and its lock.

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

from paradevws import EXIT_FAILED, EXIT_REFUSED, Stop, entries, find, run

PREFIX = "? "
HOOK_TIMEOUT = 8
RETRY_INTERVAL = 60
RETRY_ATTEMPTS = 240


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
    """One answer for the hook and the bin: the install layout's data dir first (the bin's environment has no
    `CLAUDE_PLUGIN_DATA`, a hook's does), then `CLAUDE_PLUGIN_DATA`, then a folder under the temp dir. Never a records
    folder."""
    return (derive_data_dir(script_path) or env.get("CLAUDE_PLUGIN_DATA")
            or os.path.join(tempfile.gettempdir(), "orchestrator-paradev"))


def retry_lock_path(script_path, env, records):
    digest = hashlib.sha1(os.path.realpath(records).encode("utf-8")).hexdigest()
    return os.path.join(data_dir(script_path, env), "mark-retry", digest + ".lock")


def take_lock(path):
    """An open file holding an exclusive lock on `path`, or None when another process holds it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fh = open(path, "a")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def lock_held(path):
    fh = None
    try:
        fh = take_lock(path)
    except OSError:
        return False
    if fh is None:
        return True
    fh.close()
    return False


def start_retrier(hook_script, records, session, env):
    """Start the detached retrier for `records` unless one holds its lock. Returns `started` or `running`. The child
    gets the session id in its environment, never a token, and holds nothing of the caller's: no stdio, own
    session, so a hook or a command that starts it never waits on it."""
    if lock_held(retry_lock_path(hook_script, env, records)):
        return "running"
    child_env = dict(env, ORCH_MARK_SESSION=session)
    subprocess.Popen([sys.executable, hook_script, "--retry", records], env=child_env, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    return "started"


def core_bin(plugin_root, env):
    """The core plugin's bin/ directory holding `orch-questions`, or None. From installed_plugins.json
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
            if path and os.path.isfile(os.path.join(path, "bin", "orch-questions")):
                return os.path.join(path, "bin")
    sibling = os.path.join(os.path.dirname(plugin_root), "orchestrator", "bin")
    return sibling if os.path.isfile(os.path.join(sibling, "orch-questions")) else None


def hook_sync(core, payload_text, env, timeout=10):
    """Run the core's `orch-questions hook-sync` by its full path with `payload_text` on stdin. Returns
    `(records, count)` when this session is the online holder; None when it is not (exit 3). Raises Stop for an exit
    2 (an older core without the subcommand, or a payload it cannot read) or anything else unreadable."""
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
    if proc.returncode != 0 or len(lines) != 2 or not lines[1].strip().isdigit():
        raise Stop(EXIT_FAILED, "the core plugin at %s gave no hook-sync answer (exit %s%s): update it"
                   % (core, proc.returncode, ": " + proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""))
    return lines[0], int(lines[1])


RETRIER_STARTED = ("-> a retrier re-tries the mark every 60 s, up to 240 times, and stops once the row is right or you "
                   "no longer hold the address. It is not a task of this session: it never holds a turn end or a "
                   "re-seat. Nothing to do")
RETRIER_RUNNING = "-> a retrier is already running for these records: nothing to do"
NO_SESSION = "-> no session id here, so no retrier: run this command again later"
NOT_HERE = ("-> no retrier (this session is not the online holder the hooks act for): run this command again later")
NEEDS_FIX = "-> the mark cannot succeed until that is fixed; then run this command once"


def after_failure(stop, hook_script, plugin_root, records, env):
    """The one `->` line the bin prints after an exit-1 failure. Transient: start the retrier, gated on this
    session's id (from the Bash tool's environment), and only when that session is the online holder the hooks act
    for, since the retrier's every attempt is gated the same way. Deterministic: say it needs a fix first."""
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
    return RETRIER_STARTED if start_retrier(hook_script, records, session, env) == "started" else RETRIER_RUNNING
