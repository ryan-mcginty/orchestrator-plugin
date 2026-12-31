"""`orch-prompt-wait ask|clear`: ask the human about a seat that waits at a prompt, and put the waiting sign on its
sidebar row; take both away when the prompt is gone.

The core is reached through its commands (`orch-wait-watch --check`, `orch-roster`, `orch-questions`), never imported:
plugins install separately. `<records>/prompt-asks.json` is this command's own file: `{asks: {"<session>:<stamp>":
{seat, session, stamp, question, asked_at, workspace}}}`. The watch only reads it.
"""
import fcntl
import json
import os
import subprocess
import time

import closerun
import orcname
import paradevws
import privatefs
import promptdialog
import workspacemark
from paradevws import EXIT_FAILED, EXIT_REFUSED, Stop
from shown import shown

ASKS = "prompt-asks.json"
LOCK = "prompt-asks.lock"
ROUNDS = 3
HEADER = "Prompt wait"
ANSWER = "Answer in the pane"
LEAVE = "Leave it for 2 hours"


def _holds(records, token):
    if not workspacemark.holds(records, token):
        raise Stop(EXIT_REFUSED, "--token does not hold the address in %s" % records)


def check(records, token, seat):
    """The seat's wait as the core reads it now, or None."""
    proc = paradevws.run(["orch-wait-watch", "--dir", records, "--token", token, "--check", "--seat", seat])
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "orch-wait-watch --check failed: %s"
                   % paradevws.failure_text(proc.stderr, proc.returncode))
    text = proc.stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        raise Stop(EXIT_FAILED, "orch-wait-watch --check printed no JSON")


def _roster_row(records, seat, kinds):
    try:
        rows = closerun.read_roster(paradevws.run, records)
    except closerun.Refused as exc:
        raise Stop(EXIT_FAILED, str(exc))
    for wanted in kinds:
        for kind, fields in rows:
            if kind == wanted and fields.get("name") == seat:
                return fields
    return None


def load(records):
    try:
        with open(os.path.join(records, ASKS), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return {}
    entries = data.get("asks") if isinstance(data, dict) else None
    return {k: v for k, v in entries.items() if isinstance(v, dict)} if isinstance(entries, dict) else {}


def _update(records, change):
    """Apply `change(asks)` to the file under its lock: two calls of one turn must not drop each other's entry."""
    fh = os.fdopen(privatefs.open_lock(os.path.join(records, LOCK)), "r+")
    with fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        asks = load(records)
        change(asks)
        data = json.dumps({"version": 1, "asks": asks}, indent=1, sort_keys=True) + "\n"
        privatefs.write_replace(os.path.join(records, ASKS), data.encode("utf-8"))


def _is_open(records, qid):
    proc = paradevws.run(["orch-questions", "list", "--dir", records])
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "orch-questions list failed: %s"
                   % paradevws.failure_text(proc.stderr, proc.returncode))
    name = "%s.json " % qid
    return any(line.startswith("open ") and name in line for line in proc.stdout.splitlines())


def _row(workspace):
    for entry in paradevws.entries():
        if entry.get("id") == workspace:
            return entry
    return None


def _rename_until(workspace, want):
    """Rename the workspace's row until its name is what `want(name)` gives, reading it again after each write: a
    session's own mark can rename the row between the read and the write. Returns `(status, name)`: `changed`,
    `unchanged` or `gone` (no such row)."""
    status = "unchanged"
    for _ in range(ROUNDS):
        entry = _row(workspace)
        if entry is None or not isinstance(entry.get("name"), str):
            return "gone", None
        name = entry["name"]
        if want(name) == name:
            return status, name
        workspacemark.rename(entry, want(name))
        status = "changed"
    entry = _row(workspace)
    name = entry.get("name") if entry else None
    if isinstance(name, str) and want(name) == name:
        return status, name
    raise Stop(EXIT_FAILED, "the row of workspace %s would not keep its name; run it again" % workspace,
               transient=True)


def _own_row(records, seat_row, env):
    """The seat's workspace entry, only when it carries this effort's tag and is not an orchestrator's."""
    workspace = seat_row.get("workspace")
    if not workspace:
        raise Stop(EXIT_REFUSED, "the seat's row names no workspace")
    listing = paradevws.entries()
    mine = paradevws.find(listing, workspacemark.target(records, None, env))
    for entry in workspacemark.effort_rows(listing, mine):
        if entry.get("id") == workspace:
            name = entry.get("name")
            if not isinstance(name, str) or orcname.parse(orcname.without_sign(name).replace(orcname.SEAT_MARK, "", 1)):
                raise Stop(EXIT_REFUSED, "workspace %s is not a seat's row" % workspace)
            return entry
    raise Stop(EXIT_REFUSED, "workspace %s does not carry this effort's tag" % workspace)


def _age(seconds):
    minutes = int(seconds) // 60
    return "%dm" % minutes if minutes < 60 else "%dh%02dm" % (minutes // 60, minutes % 60)


def _bare(name):
    for mark in (orcname.MARK, orcname.SEAT_MARK) + orcname.SIGNS:
        while name.startswith(mark):
            name = name[len(mark):]
    return orcname.without_sign(name)


def _screen(workspace, terminal):
    if not terminal:
        return None
    try:
        text = paradevws.read_text(workspace, terminal)
    except Stop:
        return None
    return promptdialog.read(text)


def _add(records, token, seat, row_name, wait, context):
    question = {
        "question": "Seat %s has waited %s at a prompt (%s): answer it in its pane?"
                    % (shown(seat), _age(wait["age_s"]), shown(wait["reason"])),
        "header": HEADER,
        "options": [
            {"label": ANSWER, "description": "Open the row %s and answer its prompt there." % shown(row_name)},
            {"label": LEAVE, "description": "Nothing is sent. A prompt still waiting 2 hours after the answer is asked "
                                            "about again."}]}
    try:
        proc = subprocess.run(["orch-questions", "add", "--dir", records, "--token", token, "--file", "-",
                               "--context", context], input=json.dumps(question), capture_output=True, text=True,
                              timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Stop(EXIT_FAILED, "orch-questions add did not run: %s" % exc)
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "orch-questions add failed: %s"
                   % paradevws.failure_text(proc.stderr, proc.returncode))
    path = proc.stdout.strip()
    if not path.endswith(".json"):
        raise Stop(EXIT_FAILED, "orch-questions add printed no question path")
    return os.path.basename(path)[:-len(".json")], proc.stderr


def ask(records, token, seat, env):
    """File the question for the seat's wait, then sign its row. Returns `(lines, notes)`: what to print, and the
    core's own next steps for stderr. Safe to run again: an open question of this wait is not filed twice."""
    _holds(records, token)
    wait = check(records, token, seat)
    if wait is None:
        raise Stop(EXIT_REFUSED, "seat %s does not wait now: nothing to ask" % shown(seat))
    seat_row = _roster_row(records, seat, ("seat",))
    if seat_row is None:
        raise Stop(EXIT_REFUSED, "no live seat row named %s" % shown(seat))
    entry = _own_row(records, seat_row, env)
    workspace = entry["id"]
    key = "%s:%d" % (wait["session"], wait["statusUpdatedAt"])
    asked = load(records).get(key)
    lines, notes = [], ""
    if asked and asked.get("question") and _is_open(records, asked["question"]):
        lines.append("already asked: %s" % asked["question"])
    else:
        context = promptdialog.context(_screen(workspace, wait.get("terminal") or seat_row.get("terminal")))
        qid, notes = _add(records, token, seat, _bare(entry["name"]), wait, context)
        record = {"seat": seat, "session": wait["session"], "stamp": wait["statusUpdatedAt"], "question": qid,
                  "asked_at": int(time.time()), "workspace": workspace}
        _update(records, lambda asks: asks.__setitem__(key, record))
        lines.append("asked: %s" % qid)
    status, name = _rename_until(workspace, orcname.with_sign)
    lines.append("row gone" if status == "gone" else "%s: %s" % ("signed" if status == "changed" else "unchanged",
                                                                 shown(name)))
    return lines, notes


def clear(records, token, seat):
    """Take the sign off the seat's row and withdraw the questions of its waits that have ended. A row that is gone is
    no error. Returns the lines to print."""
    _holds(records, token)
    seat_row = _roster_row(records, seat, ("seat", "retired"))
    mine = {k: v for k, v in load(records).items() if v.get("seat") == seat}
    workspaces = [seat_row["workspace"]] if seat_row and seat_row.get("workspace") else []
    if not workspaces:
        workspaces = sorted({v["workspace"] for v in mine.values() if isinstance(v.get("workspace"), str)})
    lines = []
    for workspace in workspaces:
        status, name = _rename_until(workspace, orcname.without_sign)
        lines.append("row gone" if status == "gone" else
                     "%s: %s" % ("unsigned" if status == "changed" else "unchanged", shown(name)))
    wait = check(records, token, seat)
    current = "%s:%d" % (wait["session"], wait["statusUpdatedAt"]) if wait else None
    for key, record in sorted(mine.items()):
        if key == current:
            continue
        qid = record.get("question")
        if qid and _is_open(records, qid):
            proc = paradevws.run(["orch-questions", "withdraw", qid, "--dir", records, "--token", token, "--reason",
                                  "the prompt is gone"])
            if proc.returncode != 0:
                raise Stop(EXIT_FAILED, "orch-questions withdraw failed: %s"
                           % paradevws.failure_text(proc.stderr, proc.returncode))
            lines.append("withdrawn: %s" % qid)
        _update(records, lambda asks, key=key: asks.pop(key, None))
    return lines
