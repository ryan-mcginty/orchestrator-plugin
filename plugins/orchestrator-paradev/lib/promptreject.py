"""`orch-prompt-wait reject`: deny the prompt a seat waits at, by one Esc, on the human's recorded "Reject it".

The only key this module can send is `KEY`, once for a wait. Everything is checked before it and any doubt sends
nothing: the question is the one asked for this very wait, its recorded answer is "Reject it", the session runs in the
seat row's terminal, the dialog on that screen is the one that was asked about, and the wait still stands when the key
goes. A send that fails is not judged. Otherwise the session is read once afterwards, and only an outcome a probe saw
after a denial of that kind of dialog reads as rejected. No second key follows in any case: two Escs on an idle input box
open Claude Code's Rewind dialog.
"""
import json
import time

import paradevws
import promptdialog
import promptwait
import screens
from paradevws import EXIT_FAILED, EXIT_REFUSED, Stop
from shown import shown

KEY = "esc"
SETTLE = 2  # seconds between the key and the one read of what it did
MESSAGE = ("Rejected by the human. Do not get the same effect another way (another tool, a script, a subagent). Go on "
           "with what does not need it, or use a way that does not do what was refused; if there is none, report that. If "
           "the call had already started, check what it did.")
PLAN_SENTENCE = " You are still in plan mode: the rejection does not end it, so stay in it."


def _refuse(why):
    raise Stop(EXIT_REFUSED, "nothing was sent: %s" % why)


def _answered_reject(records, qid):
    """Whether the recorded answer of `qid` is the option "Reject it" itself, not typed text."""
    name = "/%s.json " % qid
    for line in promptwait.question_lines(records):
        if line.startswith("answered ") and name in line:
            path = line[len("answered "):line.index(name) + len(name) - 1]
            try:
                with open(path, encoding="utf-8") as fh:
                    answer = json.load(fh)["answer"]
                return answer["choice"] == promptwait.REJECT and answer.get("other") is False
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                return False
    return False


def _located(session, terminal):
    proc = paradevws.run(["orch-roster", "locate", "--session", session])
    return proc.returncode == 0 and proc.stdout.strip() == "located %s" % terminal


def _same_wait(records, token, seat, key):
    """The seat's wait when it is the one of `key` and still at a permission prompt, else a refusal."""
    wait = promptwait.check(records, token, seat)
    if wait is None or promptwait.wait_key(wait) != key:
        _refuse("the wait that was asked about is over")
    if wait["reason"] != promptwait.PROMPT_REASON:
        _refuse("the session does not wait at a permission prompt")
    return wait


def _claim(records, key, qid):
    """Mark the key as sent, before it goes: a second run for the same wait finds the mark and sends nothing."""
    def change(asks):
        record = asks.get(key)
        if not record or record.get("question") != qid or record.get("sent_at"):
            return False
        record["sent_at"] = int(time.time())
        return True
    return promptwait._update(records, change)


def _status(session):
    """`(word, stamp)` of the session as `orch-roster status` reads it, or None."""
    proc = paradevws.run(["orch-roster", "status", "--session", session])
    lines = proc.stdout.splitlines()
    found = paradevws.STATUS_LINE.fullmatch(lines[0]) if proc.returncode == 0 and len(lines) == 1 else None
    return (found.group(1), int(found.group(2))) if found else None


def _outcome(records, token, seat, wait, workspace, terminal, subagent):
    """`(None, screen lines)` when the session reads as the prompt denied, else `(why not, None)`."""
    status = _status(wait["session"])
    if status is None:
        return "the session's status cannot be read", None
    try:
        lines = screens.lines_of(paradevws.read_text(workspace, terminal))
    except Stop:
        return "the screen cannot be read", None
    word, stamp = status
    if word == "busy":
        # a subagent's parent works on; a main session's denial ends its turn, so there `busy` can be an approved call
        if not subagent:
            return "the session is busy, which can be a call approved in the same moment", None
        return None, lines
    if word in ("idle", "shell"):  # `shell`: at rest beside a running background shell
        if screens.box_end(lines) is None:
            return "the session's status is %s, but its screen shows no input box" % word, None
        return None, lines
    if word != "waiting":
        return "the session's status is %s" % shown(word), None
    if stamp == wait["statusUpdatedAt"]:
        return "the same prompt still waits (its amend field is one possible cause)", None
    new = promptwait.check(records, token, seat)
    if new is None or new["statusUpdatedAt"] == wait["statusUpdatedAt"] or new["reason"] != promptwait.PROMPT_REASON:
        reason = new["reason"] if new else "a reason that cannot be read"
        return "the session now waits for: %s" % shown(reason), None
    return None, lines


def reject(records, token, seat, question, env, sleep=time.sleep):
    """Send the one Esc for the wait `question` was asked about. Prints at once whether the key went; returns the lines
    to print after it, the message for the seat last. Raises `Stop`: exit 3 when nothing was sent, exit 1 when the key
    went and the outcome is not that of a denial."""
    promptwait._holds(records, token)
    wait = promptwait.check(records, token, seat)
    if wait is None:
        _refuse("seat %s does not wait now" % shown(seat))
    key = promptwait.wait_key(wait)
    record = promptwait.load(records).get(key)
    if not record or record.get("seat") != seat or record.get("question") != question:
        _refuse("that question was not asked for the prompt the seat waits at now")
    if record.get("sent_at"):
        _refuse("the key was already sent for this wait; look in the pane")
    if not record.get("digest"):
        _refuse("that question offered no reject")
    if not _answered_reject(records, question):
        _refuse("the recorded answer of that question is not \"%s\"" % promptwait.REJECT)
    seat_row = promptwait._roster_row(records, seat, ("seat",))
    if seat_row is None:
        _refuse("no live seat row named %s" % shown(seat))
    workspace = promptwait._own_row(records, seat_row, env, paradevws.entries())["id"]
    terminal = seat_row.get("terminal")
    if not terminal or not _located(wait["session"], terminal):
        _refuse("the session is not located in the terminal of the seat's row")
    # Read before the screen, so that after the dialog is compared only the wait and the claim stand before the key.
    # It is also the read that judges the key afterwards, and must work first: else the one key is spent blind.
    if _status(wait["session"]) != ("waiting", wait["statusUpdatedAt"]):
        _refuse("`orch-roster status` does not read the session as waiting at that prompt")
    try:
        text = paradevws.read_text(workspace, terminal)
    except Stop as exc:
        _refuse("the screen cannot be read (%s)" % exc)
    if promptdialog.reject_digest(text) != record["digest"]:
        _refuse("the dialog on the screen is not the one that was asked about; `ask` again")
    subagent = promptdialog.read(text).subagent  # of the dialog on the screen before the key
    wait = _same_wait(records, token, seat, key)
    if not _claim(records, key, question):
        _refuse("another run holds this wait's key")
    try:
        proc = paradevws.run(["superset", "terminals", "send", "--workspace", workspace, "--local", "--terminal",
                              terminal, "--keys", KEY, "--json"])
        sent = proc.returncode == 0
    except Stop:
        sent = False
    # flushed at once: a run cut off during the reads below has still said that the key went
    paradevws.out_line("esc sent" if sent else "the send of esc failed; it may have arrived")
    if not sent:
        # not judged: the session can read as after a denial because the person approved in the same moment
        why, screen = "the send of esc failed, so what it did is not judged", None
    else:
        sleep(SETTLE)
        try:
            why, screen = _outcome(records, token, seat, wait, workspace, terminal, subagent)
        except (Stop, OSError) as exc:
            why, screen = str(exc), None
    if why:
        raise Stop(EXIT_FAILED, "look in the pane: %s. No second key is sent." % why)
    plan = PLAN_SENTENCE if screens.footer_mode(screen) == "plan mode" else ""
    return ["rejected", "message for the seat, send it as it is:", MESSAGE + plan]
