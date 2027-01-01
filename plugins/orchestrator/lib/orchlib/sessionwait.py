"""Is a session waiting for a person now: Claude Code's session registry, read so that a format it no longer has says
nothing rather than something false.

The registry (`sessionlocate.registry_dir`) holds one `<pid>.json` per live process. A wait is `status` `waiting`, its
time `statusUpdatedAt` and its reason `waitingFor`; `(session id, statusUpdatedAt)` names one wait. An entry counts
only when its pid is its file name, it is the only running entry naming its session, its `pidDomain` is the one the caller's
own entry carries (with no such entry, this platform's name), its times are plain ints with `startedAt <= statusUpdatedAt <= now + CLOCK_SLACK`, and its process is alive with that
start.

`UNKNOWN` is "could not tell", never "not waiting": the process list cannot be trusted, the registry cannot be listed,
the session's own file cannot be parsed, or two running processes name the session. A caller never ends a wait on it.
"""
from __future__ import annotations

import os
import sys

from . import config, pointer, procs, sessionlocate, sessionstate

UNKNOWN = "unknown"
CLOCK_SLACK = 60  # seconds a registry time may lie ahead of this clock
REASON_MAX = 80
NO_REASON = "no reason given"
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


def _domain(entries, own):
    """The `pidDomain` an entry must carry. What Claude Code writes is only known from the entries it writes, so the
    caller's own entry says; `sys.platform` stands in when there is none."""
    mine = {d.get("pidDomain") for d in entries.values() if own and d.get("sessionId") == own}
    domain = mine.pop() if len(mine) == 1 else None
    return domain if isinstance(domain, str) else sys.platform


def vet(read, session, snap, now, pid=None, own=None, why=None):
    """The one registry entry of `session` that passes every check: its object, None when no entry counts, or
    `UNKNOWN`. `read`, `now`, `pid` and `own` as `wait_of`; `why`, a list, gets the reason of a None or `UNKNOWN`."""
    def no(answer, reason):
        if why is not None:
            why.append(reason)
        return answer

    if read is None:
        return no(UNKNOWN, "the registry cannot be listed")
    if not snap.ps_ok:
        return no(UNKNOWN, "the process list cannot be read")
    entries, unreadable = read
    found = [(name, data) for name, data in entries.items() if data.get("sessionId") == session]
    if not found:
        if pid is not None and "%s.json" % pid in unreadable:
            return no(UNKNOWN, "the entry of process %s does not parse" % pid)
        return no(None, "no entry names the session")
    if len(found) > 1:
        # a killed process can leave its file behind; two that run cannot be told apart, which ends no wait
        found = [(n, d) for n, d in found if _alive(snap, config.count_or_none(d.get("pid")), d.get("procStart"))]
        if len(found) > 1:
            return no(UNKNOWN, "two running processes name the session")
        if not found:
            return no(None, "no process that names the session runs")
    name, data = found[0]
    number = config.count_or_none(data.get("pid"))
    started, stamp = config.count_or_none(data.get("startedAt")), config.count_or_none(data.get("statusUpdatedAt"))
    if number is None or name != "%d.json" % number or data.get("pidDomain") != _domain(entries, own):
        return no(None, "the entry's pid, file name or pidDomain does not fit")
    if started is None or stamp is None or not started <= stamp <= (now + CLOCK_SLACK) * 1000:
        return no(None, "the entry's times do not fit")
    if not _alive(snap, number, data.get("procStart")):
        return no(None, "process %d does not run with the entry's start" % number)
    return data


def wait_of(read, session, snap, now, pid=None, counted_form=False, own=None):
    """The wait of `session`: `{"session", "stamp", "reason"}`, None when it does not wait, or `UNKNOWN`. `read` is
    `read_registry`'s answer, `now` in seconds, `pid` the session state's process (so a file of its own that does not
    parse reads as `UNKNOWN`), `counted_form` that its seat's entry in `waiting/` already counts a question form, `own`
    the caller's session id."""
    data = vet(read, session, snap, now, pid=pid, own=own)
    if data is None or data == UNKNOWN:
        return data
    if data.get("status") != "waiting":
        return None
    raw = data.get("waitingFor")
    if counted_form and raw == FORM_REASON:
        return None
    return {"session": session, "stamp": data["statusUpdatedAt"], "reason": printable(raw) or NO_REASON}


def key(session, stamp):
    """The one name of a wait."""
    return "%s:%d" % (session, stamp)


def snapshot():
    return procs.ps_snapshot(10)
