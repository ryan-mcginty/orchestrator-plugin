"""What a seat's session does now, as `orch-roster status` prints it: the `status` of its entry in Claude Code's session
registry (`sessionwait.vet`), tied to the process the plugin's own session state names.

Two forms. With a seat name the session is found from its row, by the walk the wait watch has (`checkin.choose`). With
a session id no roster is read: a re-seat writes the row's `dispatched` before its launch, which drops the seat's state
from that walk. Anything that cannot be tied is `unknown`, with the reason, and never a word a caller could act on.
"""
from __future__ import annotations

import re

from orchlib import checkin, config, pointer, roster, sessionlocate, sessionstate, sessionwait

WORDS = ("idle", "busy", "shell", "waiting")
# The version ends a space-separated line, so it is one token of the characters versions are written with.
VERSION = re.compile(r"[0-9A-Za-z.+-]{1,32}\Z")


def _from_row(data_dir, records, seat, snap):
    """`(state, None)` of the seat's session, or `(None, why)`."""
    try:
        ros = roster.read(records)
    except (roster.RosterError, OSError) as exc:
        return None, "the roster cannot be read (%s)" % exc.__class__.__name__
    row = ros.seat(seat) if ros is not None else None
    if row is None:
        return None, "no seat row of that name"
    states, unreadable = sessionstate.load_all(data_dir)
    state, status, _n = checkin.choose(states, row, snap)
    if status == "ambiguous" or (status == "none" and unreadable):
        return None, "the seat's session cannot be told from its state files"
    if state is None:
        return None, "no session state matches the seat's row"
    if state.get("terminal") != row.get("terminal"):
        return None, "the session state's terminal is not the row's"
    return state, None


def _answer(data_dir, registry, snap, now, records, seat, session, own):
    """`(line, None)` or `(None, why)`."""
    if seat is not None:
        state, why = _from_row(data_dir, records, seat, snap)
        if state is None:
            return None, why
        session = state.get("session")
    else:
        state = sessionstate.load(data_dir, session)
        if state is None:
            return None, "no session state for %s" % session
    if not sessionstate.is_session_id(session) or state.get("event") == "end":
        return None, "the seat's session has ended or its state names none"
    pid, started = config.count_or_none(state.get("pid")), sessionstate.process_started(state)
    if pid is None or started is None:
        return None, "the session state names no process (pid and start)"
    reasons = []
    entry = sessionwait.vet(sessionwait.read_registry(registry), session, snap, now, pid=pid, own=own, why=reasons)
    if entry is None or entry == sessionwait.UNKNOWN:
        return None, reasons[0]
    # The state's process, not merely one that names the session: a resume elsewhere is another terminal's.
    reg_start = sessionstate.lstart_seconds(entry.get("procStart"))
    if entry["pid"] != pid or reg_start is None or abs(reg_start - started) > sessionlocate.START_SLACK:
        return None, "the entry's process is not the session state's"
    word, version = entry.get("status"), entry.get("version")
    if word not in WORDS:
        return None, "the entry holds no status this version reads"
    if not isinstance(version, str) or not VERSION.match(version):
        return None, "the entry holds no readable version"
    return "status %s since %d session %s version %s" % (word, entry["statusUpdatedAt"], session, version), None


def read(data_dir, registry, snap, now, records=None, seat=None, session=None, own=None):
    """`("status", line)` or `("unknown", line)`, each line what `orch-roster status` prints. `seat` with `records`, or
    `session`; `registry` is Claude Code's registry folder, `snap` a `procs` snapshot, `now` in seconds, `own` the
    caller's session id (its entry says which `pidDomain` counts)."""
    line, why = _answer(data_dir, registry, snap, now, records, seat, session, own)
    if line is not None:
        return "status", line
    return "unknown", "unknown %s (registry %s)" % (why, pointer.shown(registry))
