"""The watch for seats that wait for a person, and the one-seat read `--check` gives.

A wait is `(session id, statusUpdatedAt)` (`sessionwait`). The sessions are the live `seat` rows', found as the
check-in finds them. The watch remembers what it has reported in `<records>/prompt-waits.json`, its own file: a
memory, never an authority. `<records>/prompt-asks.json` is the asking command's (`orch-prompt-wait`); it is only read
here, to report a wait again once its question has been answered for `AGAIN` seconds. A wait with no entry there was
reported and never asked about, so it is `new` again `RETRY` seconds after its first report and every `AGAIN`
seconds after that (without the Paradev preset there is never an entry, and each report costs a turn).

A wait that cannot be read is neither new nor gone (`sessionwait.UNKNOWN`, an ambiguous session, an unreadable state
file): the watch ends a reported wait only on a read that shows it is over.
"""
from __future__ import annotations

import fcntl
import json
import os
import time

from orchlib import address, checkin, config, pointer, private, procs, prwatchstate, questions, roster, seatwait
from orchlib import sessionstate, sessionwait

POLL = 15
AGAIN = 120 * 60
RETRY = 10 * 60
MEMORY = "prompt-waits.json"
ASKS = "prompt-asks.json"
LOCK = "prompt-waits.lock"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 3


class Refused(Exception):
    """One line why the watch cannot run (exit 3)."""


def require_holder(records, token):
    try:
        addr = address.read(records)
    except (address.BadInput, OSError, UnicodeDecodeError) as exc:
        raise Refused("cannot read the address file: %s" % exc)
    if not address.is_holder(addr, token):
        raise Refused("--token does not hold the address in %s" % records)


def _document(records, name, field):
    data = None
    try:
        with open(os.path.join(records, name), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, RecursionError):
        pass
    entries = data.get(field) if isinstance(data, dict) else None
    return {k: v for k, v in entries.items() if isinstance(v, dict)} if isinstance(entries, dict) else {}


def asks(records):
    """`{wait key: {seat, session, stamp, question, asked_at, ...}}` of `prompt-asks.json`; empty when missing or bad."""
    return _document(records, ASKS, "asks")


def _remembered(records):
    return _document(records, MEMORY, "waits")


def _remember(records, waits):
    data = json.dumps({"version": 1, "waits": waits}, indent=1, sort_keys=True) + "\n"
    private.write_replace(os.path.join(records, MEMORY), data.encode("utf-8"))


def look(records, data_dir, registry, snap, now, only=None, own=None):
    """`(waits, doubtful)`: `{wait key: info}` of every seat (or of the seat `only`) that waits, and the seat names
    that could not be told. None when nothing can be told at all (the roster, the process list or the registry)."""
    try:
        ros = roster.read(records)
    except (roster.RosterError, OSError):
        return None
    if ros is None:
        return {}, set()
    states, unreadable = sessionstate.load_all(data_dir)
    read = sessionwait.read_registry(registry)
    if read is None or not snap.ps_ok:
        return None
    waits, doubtful = {}, set()
    for row in ros.seats:
        name = row["name"]
        if only is not None and name != only:
            continue
        st, status, _n = checkin.choose(states, row, snap)
        if status == "ambiguous" or (status == "none" and unreadable):
            doubtful.add(name)
            continue
        if st is None or st.get("event") == "end" or not isinstance(st.get("session"), str):
            continue
        from_ = row.get("from")
        entry = seatwait.read(records, from_) if seatwait.valid(from_) else None
        found = sessionwait.wait_of(read, st["session"], snap, now, pid=st.get("pid"),
                                    counted_form=bool(entry) and entry[0] == "waiting", own=own)
        if found == sessionwait.UNKNOWN:
            doubtful.add(name)
        elif found:
            waits[sessionwait.key(found["session"], found["stamp"])] = {
                "seat": name, "session": found["session"], "stamp": found["stamp"], "reason": found["reason"],
                "age_s": max(int(now - found["stamp"] / 1000.0), 0), "workspace": row.get("workspace"),
                "terminal": st.get("terminal") or row.get("terminal")}
    return waits, doubtful


def _event(name, info, **extra):
    out = {"event": name, "seat": pointer.shown(info["seat"]), "session": info["session"],
           "statusUpdatedAt": info["stamp"]}
    if name != "gone":
        for field in ("age_s", "reason", "workspace", "terminal"):
            out[field] = info.get(field)
    out.update(extra)
    return out


def _answered_at(records, qid):
    try:
        _folder, data = questions.read_question(records, qid)
    except (address.Refused, address.BadInput, OSError, TypeError):
        return None
    return prwatchstate.epoch_or_none(data["answer"].get("at"))


def _unasked(kept, now):
    """Whether a reported wait that was never asked about is due again, and `kept` brought up to date. An entry that
    does not say when and how often it was reported counts as reported now."""
    at, times = config.count_or_none(kept.get("reported_at")), config.count_or_none(kept.get("reports"))
    if at is None or times is None or times < 1 or at > now + sessionwait.CLOCK_SLACK:
        kept["reported_at"], kept["reports"] = int(now), 1
        return False, True
    if now - at < (RETRY if times == 1 else AGAIN):
        return False, False
    kept["reported_at"], kept["reports"] = int(now), times + 1
    return True, True


def step(records, data_dir, registry, snap, now, minutes, pending, own=None):
    """One poll: `(events, pending)`. `pending` are the keys that were old enough at the last poll and not yet
    reported: a wait is `new` only when it still stands at the next one."""
    looked = look(records, data_dir, registry, snap, now, own=own)
    if looked is None:
        return [], pending
    waits, doubtful = looked
    memory, asked = _remembered(records), asks(records)
    events, changed, still_pending = [], False, set()
    for key, kept in list(memory.items()):
        if key in waits:
            if key not in asked:
                due, touched = _unasked(kept, now)
                changed = changed or touched
                if due:
                    events.append(_event("new", waits[key]))
                continue
            qid = asked[key].get("question")
            if qid and kept.get("still_for") != qid:
                at = _answered_at(records, qid)
                if at is not None and now - at >= AGAIN:
                    events.append(_event("still", waits[key], question=qid))
                    kept["still_for"], changed = qid, True
        elif kept.get("seat") not in doubtful:
            events.append(_event("gone", kept))
            del memory[key]
            changed = True
    for key, info in waits.items():
        if key in memory or info["age_s"] < minutes * 60:
            continue
        if key in pending:
            events.append(_event("new", info))
            memory[key] = {k: info[k] for k in ("seat", "session", "stamp", "reason")}
            memory[key].update(reported_at=int(now), reports=1)
            changed = True
        else:
            still_pending.add(key)
    if changed:
        _remember(records, memory)
    return events, still_pending


def _take_lock(records):
    fh = os.fdopen(private.open_lock(os.path.join(records, LOCK)), "r+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def watch(records, token, data_dir, registry, minutes, max_minutes, clock=time.time, sleep=time.sleep,
          snapshot=sessionwait.snapshot, own=None):
    """Poll until there is something to say: `(events, exit code)`. Raises Refused."""
    require_holder(records, token)
    lock = _take_lock(records)
    if lock is None:
        raise Refused("already running: another wait watch holds %s" % os.path.join(records, LOCK))
    with lock:
        deadline = clock() + max_minutes * 60
        pending = set()
        while True:
            require_holder(records, token)
            events, pending = step(records, data_dir, registry, snapshot(), clock(), minutes, pending, own=own)
            if events:
                return events, EXIT_OK
            if clock() >= deadline:
                return [{"event": "deadline"}], EXIT_OK
            sleep(POLL)


def check(records, token, data_dir, registry, seat, now=None, snapshot=sessionwait.snapshot, own=None):
    """One read of `seat`'s wait, writing nothing and taking no lock: the object, or None when it does not wait.
    Raises Refused; raises `LookupError` when it could not be told."""
    require_holder(records, token)
    looked = look(records, data_dir, registry, snapshot(), time.time() if now is None else now, only=seat,
                  own=own)
    if looked is None or seat in looked[1]:
        raise LookupError("cannot tell whether seat %s waits (roster, process list or registry)"
                          % pointer.shown(seat))
    for info in looked[0].values():
        return {"seat": pointer.shown(seat), "session": info["session"], "statusUpdatedAt": info["stamp"],
                "age_s": info["age_s"], "reason": info["reason"], "workspace": info["workspace"],
                "terminal": info["terminal"]}
    return None
