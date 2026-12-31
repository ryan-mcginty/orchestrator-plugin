"""Is a session waiting for a person now: Claude Code's session registry, read so that a format it no longer has says
nothing rather than something false.

The registry (`sessionlocate.registry_dir`) holds one `<pid>.json` per live process. A wait is `status` `waiting`, its
time `statusUpdatedAt` and its reason `waitingFor`; `(session id, statusUpdatedAt)` names one wait. An entry counts
only when its pid is its file name, it is the only entry naming its session, its `pidDomain` is this platform's, its
times are plain ints with `startedAt <= statusUpdatedAt <= now + CLOCK_SLACK`, and its process is alive with that
start.

`UNKNOWN` is "could not tell", never "not waiting": the process list cannot be trusted, the registry cannot be listed,
or the session's own file cannot be parsed. A caller never ends a wait on it.
"""
from __future__ import annotations

import os
import sys

from . import config, pointer, procs, sessionlocate, sessionstate

UNKNOWN = "unknown"
CLOCK_SLACK = 60  # seconds a registry time may lie ahead of this clock
REASON_MAX = 80
# The one reason of a question form. A seat whose entry in `waiting/` already counts it is skipped, and only for this
# exact text: any other is reported, since a seat in `every-turn` mode is in `waiting/` after every turn and a
# subagent's prompt under it must not be hidden.
FORM_REASON = "input needed"


def read_registry(registry):
    """`(entries, unreadable)`: `{file name: object}` for every entry that parses and the names that do not, or None
    when the folder cannot be listed."""
    try:
        names = os.listdir(registry)
    except OSError:
        return None
    entries, unreadable = {}, set()
    for name in names:
        if not name.endswith(".json"):
            continue
        data = config.load_json_object(os.path.join(registry, name))
        if data is None:
            unreadable.add(name)
        else:
            entries[name] = data
    return entries, unreadable


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def printable(raw, limit=REASON_MAX):
    """`raw` as one printable line of at most `limit` characters (a copy of the Paradev preset's `printable_line`:
    plugins install separately), then `pointer.shown`."""
    text = " ".join("".join(c if c.isprintable() else " " for c in (raw if isinstance(raw, str) else "")).split())
    if len(text) > limit:
        text = text[:limit - 3] + "..."
    return pointer.shown(text)


def _alive(snap, pid, proc_start):
    want = sessionstate.lstart_seconds(proc_start)
    if want is None:
        return False
    for proc in snap.procs:
        if proc["pid"] == pid:
            got = sessionstate.lstart_seconds(proc["start"])
            return got is not None and abs(got - want) <= sessionlocate.START_SLACK
    return False


def wait_of(read, session, snap, now, pid=None, counted_form=False):
    """The wait of `session`: `{"session", "stamp", "reason"}`, None when it does not wait, or `UNKNOWN`. `read` is
    `read_registry`'s answer, `now` in seconds, `pid` the session state's process (so a file of its own that does not
    parse reads as `UNKNOWN`), `counted_form` that its seat's entry in `waiting/` already counts a question form."""
    if read is None or not snap.ps_ok:
        return UNKNOWN
    entries, unreadable = read
    found = [(name, data) for name, data in entries.items() if data.get("sessionId") == session]
    if not found:
        return UNKNOWN if pid is not None and "%s.json" % pid in unreadable else None
    if len(found) != 1:
        return None
    name, data = found[0]
    number = _int(data.get("pid"))
    started, stamp = _int(data.get("startedAt")), _int(data.get("statusUpdatedAt"))
    if number is None or name != "%d.json" % number or data.get("pidDomain") != sys.platform:
        return None
    if started is None or stamp is None or not started <= stamp <= (now + CLOCK_SLACK) * 1000:
        return None
    if data.get("status") != "waiting" or not _alive(snap, number, data.get("procStart")):
        return None
    raw = data.get("waitingFor")
    if not isinstance(raw, str) or not raw.strip():
        return None
    if counted_form and raw == FORM_REASON:
        return None
    return {"session": session, "stamp": stamp, "reason": printable(raw)}


def key(session, stamp):
    """The one name of a wait."""
    return "%s:%d" % (session, stamp)


def snapshot():
    return procs.ps_snapshot(10)
