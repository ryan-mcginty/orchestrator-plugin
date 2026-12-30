"""Idle-stop check: an orchestrator's turn announces its own next step and ends with nothing running to continue it.

A warning to the human, never a block: a block would order a session to act on a sentence that may name a step the human
has not approved, and nothing on disk tells in advance how often that is wrong. The pattern runs first (it is a regex on
the payload); then the facts, each of which can stop the warning. Every turn end that passes the pattern writes one log
line naming what stopped it, or `warned`, and the next Stop of the session writes how long after it came.

Run by the prose-ask hook's process, after its own check, under a deadline from that process's start.
"""
from __future__ import annotations

import json
import os
import re
import uuid

from orchlib import config, contextseam, procs, proseask, prwatchstate, sessionstate

OPTION_VAR = "CLAUDE_PLUGIN_OPTION_IDLE_STOP_CHECK"
MODES = ("warn", "log", "off")
LOG_NAME = "idle-stop.jsonl"
DEADLINE_SECONDS = 15.0  # from the hook process's start; the hook's own timeout is 20 s
NEEDED_SECONDS = 4.0
PS_TIMEOUT = 3.0
FRESH_STATE_SECONDS = 60  # how long a session start counts, before the seat's first prompt is written
NEW_ROW_SECONDS = 15 * 60  # a row with no session state yet: a seat still starting

# Verbs of an own step. Never one of waiting or reporting (check, wait, read, tell): the turn-end rule asks for those.
VERBS = (r"(?:start|begin|write|draft|dispatch|launch|create|open|run|build|fix|send|plan|set up|archive|close|update)")
FUTURE = re.compile(r"\bI(?:['’]ll| will|(?:['’]m| am) going to)\s+(?:(?:next|now|then)\s+)?" + VERBS + r"\b", re.I)
CONDITIONAL = re.compile(r"\b(?:if|when|after|once|until|as soon as|unless)\b", re.I)
ASKS = re.compile(r"\?[\"')\]*_`]*$|\b(?:want me to|would you like|shall I|should I)\b", re.I)
OFFER_WORD = re.compile(r"\b(?:say|reply|confirm|approve|tell me)\b", re.I)
AND_I = re.compile(r"\band I(?:['’]ll| will)\b", re.I)


def mode(env, manifest_path):
    """`warn`, `log` or `off`: the option, else the manifest default, else `warn`; any other value is `log`."""
    value = env.get(OPTION_VAR)
    if not value:
        cfg = (config.load_json_object(manifest_path) or {}).get("userConfig")
        opt = cfg.get("idle_stop_check") if isinstance(cfg, dict) else None
        value = opt.get("default") if isinstance(opt, dict) else "warn"
    value = str(value).strip().lower()
    return value if value in MODES else "log"


def last_paragraph(text):
    """The last block of non-blank lines, fenced code and quote lines left out. Line by line, so linear in the length."""
    kept, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and not line.lstrip().startswith(">"):
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    start = len(kept)
    while start and kept[start - 1].strip():
        start -= 1
    return "\n".join(kept[start:])


def _offers(unit):
    """A question, or a step offered on a word from the human (`say go and I'll ...`)."""
    if ASKS.search(unit):
        return True
    word = OFFER_WORD.search(unit)
    return bool(word and AND_I.search(unit, word.end()))


def announced(text):
    """The first sentence of the last paragraph that announces an own next step, or None. A negated sentence, one that
    offers or asks, and one with a condition on either side of the announcement do not count."""
    for unit in proseask.units(last_paragraph(text[-proseask.MAX_TEXT:])):
        if (FUTURE.search(unit) and not proseask.NEG.search(unit) and not CONDITIONAL.search(unit)
                and not _offers(unit)):
            return unit
    return None


def _ends_in_path(text):
    lines = [ln.strip().strip("`*") for ln in text[-proseask.MAX_TEXT:].split("\n") if ln.strip()]
    return bool(lines) and lines[-1].startswith("/") and "/" in lines[-1][1:]


def _tasks(payload):
    """None when both lists are present and empty, else why they stop the warning. An entry that runs is live; any
    other entry, and an absent list, say nothing."""
    lists = [payload.get("background_tasks"), payload.get("session_crons")]
    entries = [e for value in lists if isinstance(value, list) for e in value]
    if any(isinstance(e, dict) and e.get("status") == "running" for e in entries):
        return "tasks"
    if entries or not all(isinstance(value, list) for value in lists):
        return "tasks-unknown"
    return None


def _seam(data_dir, session, text):
    """A context-seam notice (soft or a tier, never a `.config.` note) or a last line that is a path: the session is
    handing over, not stalling. A marker folder that cannot be listed counts as a notice."""
    if _ends_in_path(text):
        return True
    marker = re.compile(re.escape(contextseam.marker_id(session)) + r"\.(?:soft|[0-9]+|hard\.[0-9]+)")
    try:
        names = os.listdir(os.path.join(data_dir, "seam"))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return any(marker.fullmatch(name) for name in names)


def _questions(records, data_dir, session):
    """`questions` when one is open, `filed` when one was filed this turn or that cannot be told, else None."""
    from orchlib import questioncount, questions

    if questions.read_open(records):
        return "questions"
    if not os.path.lexists(questioncount.questions_dir(records)):
        return None  # no question was ever filed here
    began = sessionstate.prompt_at(data_dir, session)
    filed = questioncount.filed_since(records, began) if began else None
    return None if filed is False else "filed"


def _in_flight(state, snap, now):
    from orchlib import checkin

    if not _present(state, snap):
        return False
    return (state.get("turn") == "open"
            or any(config.count_or_none(state.get(key)) for key in ("background_tasks", "session_crons"))
            or checkin.activity_of(state, now)["kind"] == "working?")


def _present(state, snap):
    """Whether the state's session may still be there: not ended, and its process not known to be gone."""
    return (state.get("event") != "end"
            and procs.proc_state(snap, state.get("pid"), state.get("pid_start")) != "gone")


def _just_started(state, now):
    """A session start under a minute old: a seat that has not written `turn: open` yet. A closed turn and an end never
    count by age: a seat's own stop is fresh right after it woke the orchestrator."""
    at = prwatchstate.epoch_or_none(state.get("at"))
    return (state.get("event") in sessionstate.START_EVENTS.values()
            and at is not None and now - at < FRESH_STATE_SECONDS)


def _may_wake(row, records, states, snap, now):
    """Whether this live seat row may still wake the orchestrator."""
    from orchlib import checkin, seatwait

    chosen, kind, _n = checkin.choose(states, row, snap)
    if kind == "none":
        dispatched = prwatchstate.epoch_or_none(row.get("dispatched")) if row.get("dispatched") else None
        return dispatched is not None and now - dispatched < NEW_ROW_SECONDS
    entry = seatwait.read(records, row.get("from"))
    if entry is not None and (entry[0] == "waiting" or entry[1].get("mode") == "every-turn"):
        # a person at that seat can still set it going
        if any(_present(state, snap) for state in checkin.candidates(states, row)):
            return True
    return any(_just_started(state, now) or _in_flight(state, snap, now)
               for state in ([chosen] if kind == "ok" else checkin.candidates(states, row)))


def _seats(records, data_dir, session, now, run_ps):
    """`seats` when a live roster row may wake the orchestrator, `roster` or `ps` when that cannot be told, else
    None."""
    from orchlib import roster

    try:
        parsed = roster.read(records)
    except (roster.RosterError, OSError):
        return "roster"
    snap = run_ps(PS_TIMEOUT)
    if not snap.ps_ok:
        return "ps"
    rows = parsed.seats if parsed is not None else []
    # the orchestrator's own state is no seat's, though a row placed by worktree alone would claim it
    states = [s for s in sessionstate.load_all(data_dir)[0] if s.get("session") != session] if rows else []
    return "seats" if any(_may_wake(row, records, states, snap, now) for row in rows) else None


def stopped_by(payload, records, data_dir, now, run_ps=procs.ps_snapshot):
    """The first fact that stops the warning for a turn whose text announces a step, or None."""
    session, text = payload["session_id"], payload["last_assistant_message"]
    return (_tasks(payload)
            or ("seam" if _seam(data_dir, session, text) else None)
            or _questions(records, data_dir, session)
            or _seats(records, data_dir, session, now, run_ps))


def warning(unit):
    """The one line the human sees: the sentence, then what was read and no more."""
    return ('Idle-stop check: "%s" announces a step, but this session has no background task or timer, and no seat on '
            "its roster was seen working, so it may stay stopped until you type." % proseask._cut(unit, proseask.WARN_UNIT))


# --- the log ---------------------------------------------------------------------------------------------------------

def _path(data_dir):
    return os.path.join(data_dir, proseask.LOG_DIR, LOG_NAME)


def settle(data_dir, session, now):
    """When the session's newest `warned` fire has no outcome yet, write one: the seconds from the fire to this Stop."""
    try:
        with open(_path(data_dir), encoding="utf-8") as fh:
            rows = fh.readlines()
    except OSError:
        return
    for row in reversed(rows):
        try:
            line = json.loads(row)
            if line.get("session") != session:
                continue
            if "outcome_of" in line:
                return
            if line.get("stopped") != "warned":
                continue
        except (ValueError, TypeError, AttributeError):
            continue
        began = prwatchstate.epoch_or_none(line.get("t"))
        if began is None:
            continue
        proseask.log_fire(data_dir, {"t": proseask._iso(now), "session": session, "outcome_of": line.get("id"),
                                     "seconds": int(now - began)}, now, LOG_NAME)
        return


# --- the hook's flow -------------------------------------------------------------------------------------------------

def decide(env, payload, now, data_dir, manifest_path, spoken, left, run_ps=procs.ps_snapshot):
    """Handle a Stop payload in the orchestrator pane and return the line the human sees, or None. `spoken` is True
    when the hook already printed a line, so this one only logs; `left` returns the seconds before the deadline."""
    from orchlib import questioncount

    if not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop" or payload.get("agent_id"):
        return None
    session, text = payload.get("session_id"), payload.get("last_assistant_message")
    setting = mode(env, manifest_path)
    if setting == "off" or not sessionstate.is_session_id(session):
        return None
    records = questioncount.here_records(env, session)
    if records is None:
        return None
    try:
        proseask.prune_log(data_dir, now, LOG_NAME)
        settle(data_dir, session, now)
    except (OSError, ValueError):
        pass  # a log that cannot be pruned or settled must not stop the check
    if payload.get("stop_hook_active") is True or not isinstance(text, str):
        return None
    unit = announced(text)
    if unit is None:
        return None
    if left() < NEEDED_SECONDS:
        stopped = "time"
    else:
        try:
            stopped = stopped_by(payload, records, data_dir, now, run_ps)
        except Exception:
            stopped = "error"
    if stopped is None:
        stopped = "prose-ask" if spoken else "log-only" if setting == "log" else "warned"
    try:
        proseask.log_fire(data_dir, {"t": proseask._iso(now), "id": uuid.uuid4().hex[:12], "session": session,
                                     "unit": proseask._cut(unit, proseask.MAX_UNIT), "stopped": stopped},
                          now, LOG_NAME)
    except (OSError, ValueError):
        pass  # the facts were read: a log that cannot be written keeps the warning
    return warning(unit) if stopped == "warned" else None
