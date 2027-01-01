"""`orch-prompt-wait ask|clear`: ask the human about a seat that waits at a prompt, and put the waiting sign on its
sidebar row; take both away when the prompt is gone. `promptreject` is the command's third action.

The core is reached through its commands (`orch-wait-watch --check`, `orch-roster`, `orch-questions`), never imported:
plugins install separately. `<records>/prompt-asks.json` is this command's own file: `{asks: {"<session>:<stamp>":
{seat, session, stamp, question, asked_at, workspace, digest, sent_at}}}`. `digest` is there when the question offers
a reject, `sent_at` once its key has been sent. The watch only reads it.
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
REJECT = "Reject it"
# The registry's reason at a permission dialog: a form and any other dialog give another, and get no key.
PROMPT_REASON = "permission prompt"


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
    """Apply `change(asks)` to the file under its lock: two calls of one turn must not drop each other's entry. Returns
    what `change` returns."""
    fh = os.fdopen(privatefs.open_lock(os.path.join(records, LOCK)), "r+")
    with fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        asks = load(records)
        result = change(asks)
        data = json.dumps({"version": 1, "asks": asks}, indent=1, sort_keys=True) + "\n"
        privatefs.write_replace(os.path.join(records, ASKS), data.encode("utf-8"))
        return result


def wait_key(wait):
    """The one name of a wait in `prompt-asks.json`, from what `check` gives."""
    return "%s:%d" % (wait["session"], wait["statusUpdatedAt"])


def question_lines(records):
    """The lines of `orch-questions list`."""
    proc = paradevws.run(["orch-questions", "list", "--dir", records])
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "orch-questions list failed: %s"
                   % paradevws.failure_text(proc.stderr, proc.returncode))
    return proc.stdout.splitlines()


def _is_open(records, qid):
    name = "%s.json " % qid
    return any(line.startswith("open ") and name in line for line in question_lines(records))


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


def _own_row(records, seat_row, env, listing):
    """The seat's workspace entry, only when it carries this effort's tag, is not an orchestrator's and can be renamed
    back: what a sign may be put on or taken off."""
    workspace = seat_row.get("workspace")
    if not workspace:
        raise Stop(EXIT_REFUSED, "the seat's row names no workspace")
    mine = paradevws.find(listing, workspacemark.target(records, None, env))
    for entry in workspacemark.effort_rows(listing, mine):
        if entry.get("id") == workspace:
            name = entry.get("name")
            if not isinstance(name, str) or orcname.parse(orcname.bare_name(name)):
                raise Stop(EXIT_REFUSED, "workspace %s is not a seat's row" % workspace)
            if orcname.bare_name(name).startswith("-"):
                raise Stop(EXIT_REFUSED, "the name of workspace %s starts with '-': it could not be renamed back"
                           % workspace)
            return entry
    raise Stop(EXIT_REFUSED, "workspace %s does not carry this effort's tag" % workspace)


def _age(seconds):
    minutes = int(seconds) // 60
    return "%dm" % minutes if minutes < 60 else "%dh%02dm" % (minutes // 60, minutes % 60)


def _screen(workspace, terminal):
    """The text of the terminal's screen, or "" when it cannot be read."""
    if not terminal:
        return ""
    try:
        return paradevws.read_text(workspace, terminal)
    except Stop:
        return ""


def _reject_option(dialog):
    if " \u00b7 from " in dialog.title:
        what = "The subagent's call alone is denied (not observed for a subagent in the foreground)"
    else:
        what = "Every stacked call of the turn is denied and the turn ends"
    return {"label": REJECT, "description": "The orchestrator sends Esc once. %s; a session in plan mode stays in it. "
                                            "Nothing is approved." % what}


def _add(records, token, seat, row_name, wait, context, reject=None):
    where = "the row %s" % shown(row_name) if row_name else "the pane of seat %s" % shown(seat)
    question = {
        "question": "Seat %s has waited %s at a prompt (%s): answer it in its pane?"
                    % (shown(seat), _age(wait["age_s"]), shown(wait["reason"])),
        "header": HEADER,
        "options": [
            {"label": ANSWER, "description": "Open %s and answer its prompt there." % where},
            {"label": LEAVE, "description": "Nothing is sent. A prompt still waiting 2 hours after the answer is asked "
                                            "about again."}]}
    if reject:
        question["options"].append(reject)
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


def ask(records, token, seat, env, offer_reject=False):
    """File the question for the seat's wait, then sign its row. Returns `(lines, notes)`: what to print, and the
    core's own next steps for stderr. Safe to run again: an open question of this wait is not filed twice.

    `offer_reject` adds "Reject it" when the screen shows a dialog one Esc is known to deny; the digest of that dialog
    is stored with the question. It is never offered again for a wait whose key was already sent.

    A row that may not be signed still gets its question, without its screen: the question is what reaches the human.
    A failure after the question is filed carries `lines` and `notes`, so they are printed all the same."""
    _holds(records, token)
    wait = check(records, token, seat)
    if wait is None:
        raise Stop(EXIT_REFUSED, "seat %s does not wait now: nothing to ask" % shown(seat))
    seat_row = _roster_row(records, seat, ("seat",))
    if seat_row is None:
        raise Stop(EXIT_REFUSED, "no live seat row named %s" % shown(seat))
    entry, why = None, None
    try:
        entry = _own_row(records, seat_row, env, paradevws.entries())
    except Stop as exc:
        why = str(exc)
    workspace = entry["id"] if entry else None
    key = wait_key(wait)
    asked = load(records).get(key)
    lines, notes = [], ""
    try:
        if asked and asked.get("question") and _is_open(records, asked["question"]):
            lines.append("already asked: %s" % asked["question"])
        else:
            text = _screen(workspace, wait.get("terminal") or seat_row.get("terminal")) if entry else ""
            screen = promptdialog.read(text)
            sent = asked.get("sent_at") if asked else None
            digest = None
            if offer_reject and not sent and wait["reason"] == PROMPT_REASON:
                digest = promptdialog.reject_digest(text)
            row_name = orcname.bare_name(entry["name"]) if entry else None
            qid, notes = _add(records, token, seat, row_name, wait, promptdialog.context(screen),
                              _reject_option(screen) if digest else None)
            lines.append("asked: %s" % qid)
            record = {"seat": seat, "session": wait["session"], "stamp": wait["statusUpdatedAt"], "question": qid,
                      "asked_at": int(time.time()), "workspace": workspace}
            if digest:
                record["digest"] = digest
            if offer_reject and not digest:
                lines.append("reject not offered: %s" % (
                    "the key was already sent for this wait" if sent else
                    "the wait's reason is not a permission prompt" if wait["reason"] != PROMPT_REASON else
                    "the screen shows no dialog that one Esc is known to deny"))
            def put(asks):
                # read under the lock: a `reject` of this wait may have sent its key since the load above
                earlier = asks.get(key) or {}
                if earlier.get("sent_at"):
                    record["sent_at"] = earlier["sent_at"]
                    record.pop("digest", None)
                asks[key] = record
            _update(records, put)
        if entry is None:
            lines.append("not signed: %s" % why)
        else:
            status, name = _rename_until(workspace, orcname.with_sign)
            lines.append("row gone" if status == "gone" else
                         "%s: %s" % ("signed" if status == "changed" else "unchanged", shown(name)))
    except (Stop, OSError) as exc:
        exc.lines, exc.notes = lines, notes
        raise
    return lines, notes


def clear(records, token, seat, env):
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
        listing = paradevws.entries()
        if not any(entry.get("id") == workspace for entry in listing):
            lines.append("row gone")
            continue
        try:
            _own_row(records, {"workspace": workspace}, env, listing)
        except Stop as exc:
            lines.append("left: %s" % exc)
            continue
        status, name = _rename_until(workspace, orcname.without_sign)
        lines.append("row gone" if status == "gone" else
                     "%s: %s" % ("unsigned" if status == "changed" else "unchanged", shown(name)))
    wait = check(records, token, seat)
    current = wait_key(wait) if wait else None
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
