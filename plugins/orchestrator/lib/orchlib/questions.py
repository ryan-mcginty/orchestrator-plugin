"""Questions for the partner, on disk: the orchestrator records one and ends its turn; the partner answers it
through `/orch-questions`; the orchestrator acts on the answer.

Layout under the records dir (one file per question, JSON, named `q-<stamp>-<pid>-<nonce>.json`):

    questions/.tmp/          staging; a crashed write leaves its file here, never in a state folder
    questions/open/          asked, not answered
    questions/answered/      answered, not acted on (the boot lists these like `reconcile` items)
    questions/acted/         acted on (or an orphan withdrawal the holder has acknowledged)
    questions/withdrawn/     no longer needed; `orphan: true` when the partner withdrew it for a dead orchestrator

Every write holds the records lock and checks the fencing token like `inbox.claim` does, except an orphan withdrawal.
One move is always: under the lock, repair, stage the rewritten JSON in `.tmp/`, publish it into the target folder,
unlink the source. A crash between the last two leaves the id in two folders; the repair (later state wins) runs
first in every mover and in `list`, so the next `list` clears it. The footer's count takes no lock and never repairs.
"""
from __future__ import annotations

import datetime
import json
import os
import time

from orchlib import address, inbox
from orchlib import questioncount
from orchlib.questioncount import FOLDERS, ID_RE, MODE_FILE, MODES, format_age, questions_dir

BadInput = address.BadInput
Refused = address.Refused

FOOTER_STAMP = "footer-seen"
FOOTER_WINDOW_SECONDS = 6 * 3600
HEADER_MAX = 12
# A folder's ids are removed when the same id is in one of these later folders.
_LATER = {"open": ("answered", "acted", "withdrawn"), "answered": ("acted",), "withdrawn": ("acted",)}

# Seam the tests replace: runs after the target is published and before the source is unlinked.
_after_publish = lambda: None  # noqa: E731


def _dir(records, folder):
    return os.path.join(questions_dir(records), folder)


def _tmp(records):
    return _dir(records, ".tmp")


def _now(now):
    return time.time() if now is None else now


def _iso(ts):
    return datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def _name(qid):
    """The file name for an id given as a bare id, a name, or a path."""
    base = os.path.basename(str(qid).rstrip("/"))
    if not base.endswith(".json"):
        base += ".json"
    if not ID_RE.match(base):
        raise BadInput("not a question id: %r" % qid)
    return base


def validate(question):
    """Raise BadInput unless `question` is a form question the question tool accepts (and one `answer` can record).
    `multiSelect: true` is a pick list: independent picks answering one decision. Its labels hold no comma, so the
    tool's joined answer splits back into labels without ambiguity."""
    if not isinstance(question, dict):
        raise BadInput("the question must be a JSON object")
    text, header, options = question.get("question"), question.get("header"), question.get("options")
    if not isinstance(text, str) or not text.strip().endswith("?"):
        raise BadInput("`question` must be text ending with a question mark")
    if not isinstance(header, str) or not header.strip() or len(header) > HEADER_MAX:
        raise BadInput("`header` must be 1-%d characters" % HEADER_MAX)
    if not isinstance(options, list) or not 2 <= len(options) <= 4:
        raise BadInput("`options` must hold 2-4 options")
    labels = []
    for option in options:
        if (not isinstance(option, dict) or not isinstance(option.get("label"), str) or not option["label"].strip()
                or not isinstance(option.get("description"), str) or not option["description"].strip()):
            raise BadInput("each option needs a non-empty `label` and `description`")
        labels.append(option["label"])
    if len(set(labels)) != len(labels):
        raise BadInput("option labels must be unique")
    multi = question.get("multiSelect", False)
    if not isinstance(multi, bool):
        raise BadInput("`multiSelect` must be a boolean")
    if multi and any("," in label or label != label.strip() for label in labels):
        raise BadInput("`multiSelect: true` needs option labels without a comma or edge spaces (the answer is split on "
                       "commas and stripped)")


def _dump(data):
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise BadInput("cannot read %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise BadInput("not a question file: %s" % path)
    return data


def _names(records, folder):
    try:
        return sorted(n for n in os.listdir(_dir(records, folder)) if ID_RE.match(n))
    except FileNotFoundError:
        return []


def repair(records):
    """Under the lock: remove an id from an earlier folder when a later folder holds it (a mover crashed between its
    publish and its unlink). Returns the removed paths."""
    removed = []
    for folder, later in _LATER.items():
        for name in _names(records, folder):
            if any(os.path.exists(os.path.join(_dir(records, other), name)) for other in later):
                path = os.path.join(_dir(records, folder), name)
                try:
                    os.unlink(path)
                    removed.append(path)
                except OSError:
                    pass
    return removed


def _holder(records, token):
    addr = address.read(records)
    address.require_holder(addr, token)
    return addr


def add(records, token, question, blocking=False, context=None, now=None):
    """Record one question; return the published path. The holder only (`require_holder`, under the lock)."""
    validate(question)
    if context is not None and (not isinstance(context, str) or not context.strip()):
        raise BadInput("--context must be non-empty text")
    ts = _now(now)
    with address.locked(records):
        _holder(records, token)
        body = {"blocking": bool(blocking), "context": context, "created": _iso(ts), "notified_at": None,
                "question": question}
        return _publish_new(records, body)


def _publish_new(records, body):
    """Publish `body` into open/ under a fresh name, with its `id` inside equal to that name. `publish_data` stages
    the bytes before it picks a name, so the name is chosen here and a taken one restarts the staging."""
    for _ in range(inbox.PUBLISH_ATTEMPTS):
        name = inbox.fresh_name("q", "json")
        data = dict(body, id=name[:-len(".json")])
        try:
            return inbox.publish_data(_tmp(records), _dir(records, "open"), _dump(data), lambda n=name: n, "q",
                                      attempts=1)
        except FileExistsError:
            continue
    raise BadInput("could not find a free question name after %d tries" % inbox.PUBLISH_ATTEMPTS)


def _find(records, name, folders):
    for folder in folders:
        path = os.path.join(_dir(records, folder), name)
        if os.path.isfile(path):
            return folder, path
    return None, None


def _move(records, name, src_folder, dst_folder, mutate):
    """The one mover. Callers hold the lock and have repaired."""
    src = os.path.join(_dir(records, src_folder), name)
    data = _read_json(src)
    mutate(data)
    try:
        path = inbox.publish_data(_tmp(records), _dir(records, dst_folder), _dump(data), lambda: name, "move",
                                  attempts=1)
    except FileExistsError:
        raise Refused("%s already exists in %s/: not overwriting it" % (name, dst_folder))
    _after_publish()
    os.unlink(src)
    return path


def _row(path):
    data = _read_json(path)
    data["path"] = os.path.abspath(path)
    return data


def _list(records, folder):
    rows = []
    for name in _names(records, folder):
        try:
            rows.append(_row(os.path.join(_dir(records, folder), name)))
        except BadInput as exc:
            rows.append({"id": name[:-len(".json")], "path": os.path.join(_dir(records, folder), name),
                         "unreadable": str(exc)})
    rows.sort(key=lambda r: (str(r.get("created") or ""), r["id"]))
    return rows


def list_open(records):
    """Open questions, oldest first. Repairs first (so it takes the lock exclusively)."""
    with address.locked(records):
        repair(records)
        return _list(records, "open")


def list_answered(records):
    with address.locked(records):
        repair(records)
        return _list(records, "answered")


def list_orphaned(records):
    """Questions the partner withdrew for a dead orchestrator, not yet acknowledged by a holder."""
    with address.locked(records):
        repair(records)
        return [r for r in _list(records, "withdrawn") if (r.get("withdrawn") or {}).get("orphan")]


def answer(records, qid, token, choice, notes=None, other=False, now=None):
    """Record the answer. `choice` is a label (or free text with `other`); for a pick list (`multiSelect: true`) a
    non-empty list of distinct labels, each validated, never with `other` (typed text goes in `notes`). The stored
    `choice` stays a string (a pick list: the labels joined with ", " in option order) and `choices` is added only
    for a pick list, so every reader of `choice` keeps working."""
    name = _name(qid)
    picks = [choice] if isinstance(choice, str) else choice
    if (not isinstance(picks, list) or not picks
            or not all(isinstance(c, str) and c.strip() for c in picks)):
        raise BadInput("--choice must be non-empty")
    ts = _now(now)
    with address.locked(records):
        addr = _holder(records, token)
        repair(records)
        folder, path = _find(records, name, ("open",))
        if folder is None:
            where, _ = _find(records, name, ("answered", "acted", "withdrawn"))
            raise Refused("%s is not open%s" % (name, " (it is %s)" % where if where else ""))
        try:
            question = _read_json(path)["question"]
            labels = [o["label"] for o in question["options"]]
        except (KeyError, TypeError):
            raise BadInput("%s is not a question file (no question options)" % name)
        multi = question.get("multiSelect") is True
        if len(picks) > 1 and not multi:
            raise BadInput("more than one --choice is for a pick list (`multiSelect: true`); this question takes one")
        if multi and other:
            raise BadInput("--other is not for a pick list: pass the picked labels as --choice and typed text as --notes")
        if len(set(picks)) != len(picks):
            raise BadInput("--choice labels must be distinct")
        if not other and any(c not in labels for c in picks):
            raise BadInput("--choice must be one of %s, or pass --other for free text" % labels)
        ordered = [l for l in labels if l in picks] if multi else picks

        def mutate(data):
            data["answer"] = {"choice": ", ".join(ordered) if multi else picks[0], "notes": notes, "at": _iso(ts),
                              "epoch": addr["epoch"], "session_name": addr["name"], "other": bool(other)}
            if multi:
                data["answer"]["choices"] = ordered

        return _move(records, name, "open", "answered", mutate)


def acted(records, qid, token, now=None):
    name = _name(qid)
    ts = _now(now)
    with address.locked(records):
        _holder(records, token)
        repair(records)
        folder, path = _find(records, name, ("answered", "withdrawn"))
        if folder == "withdrawn" and not (_read_json(path).get("withdrawn") or {}).get("orphan"):
            folder = None  # a withdrawal the holder made itself has nothing to acknowledge
        if folder is None:
            raise Refused("%s is not an answered question or an orphan withdrawal" % name)

        def mutate(data):
            data["acted_at"] = _iso(ts)

        return _move(records, name, folder, "acted", mutate)


def withdraw(records, qid, reason, token=None, orphan=False, now=None):
    """Withdraw an open question. The holder passes its token; `orphan=True` needs none (the partner's word, in
    `reason`) and is allowed on any domain, online included."""
    name = _name(qid)
    if not isinstance(reason, str) or not reason.strip():
        raise BadInput("--reason must say why (and, for an orphan withdrawal, whose word it is)")
    if not orphan and token is None:
        raise BadInput("withdraw needs --token (or --orphan on the partner's word)")
    ts = _now(now)
    with address.locked(records):
        if not orphan:
            _holder(records, token)
        repair(records)
        folder, _ = _find(records, name, ("open",))
        if folder is None:
            where, _ = _find(records, name, ("answered", "acted", "withdrawn"))
            raise Refused("%s is not open%s" % (name, " (it is %s: act on it, don't withdraw it)" % where
                                                 if where == "answered" else " (it is %s)" % where if where else ""))

        def mutate(data):
            data["withdrawn"] = {"reason": reason, "at": _iso(ts), "orphan": bool(orphan)}

        return _move(records, name, "open", "withdrawn", mutate)


def mark_notified(records, qid, token, now=None):
    """Mark first, push second: a second call is `Refused`, and the caller then skips the push."""
    name = _name(qid)
    ts = _now(now)
    with address.locked(records):
        _holder(records, token)
        repair(records)
        folder, path = _find(records, name, ("open",))
        if folder is None:
            raise Refused("%s is not open" % name, cause="not-open")
        data = _read_json(path)
        if data.get("notified_at"):
            raise Refused("%s was already notified at %s" % (name, data["notified_at"]), cause="already-notified")
        data["notified_at"] = _iso(ts)
        staged = os.path.join(_tmp(records), "notified.%d.%s" % (os.getpid(), name))
        os.makedirs(_tmp(records), exist_ok=True)
        try:
            with open(staged, "wb") as fh:
                fh.write(_dump(data))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(staged, path)
        except BaseException:
            try:
                os.unlink(staged)
            except OSError:
                pass
            raise


def footer_state(records, now=None):
    """(seen, age): whether the footer stamped `<records>/footer-seen` within 6 hours, and the stamp's age in seconds
    (None when there is no stamp)."""
    try:
        age = max(_now(now) - os.path.getmtime(os.path.join(records, FOOTER_STAMP)), 0)
    except OSError:
        return False, None
    return age <= FOOTER_WINDOW_SECONDS, age


def how(records, blocking, live_seats, now=None, env=None):
    """Three lines. Line 1: `form` (the partner is at the pane), `disk` (record it and end the turn) or
    `disk+notify` (disk, plus one notification: the question blocks, or the footer is not showing). Line 2: the
    footer's state with its age. Line 3: the partner's mode and where it came from (`ask_mode`), with a note when it
    changes the answer: the watch gap in `form` mode with seats running, or the footer missing in `footer` mode with
    no seat. By the mode: `auto` and `?` ask by form with no seat running, else by disk; `footer` asks by disk, by
    form only when no seat runs and the footer is not showing; `form` always asks by form."""
    if not isinstance(live_seats, int) or live_seats < 0:
        raise BadInput("--live-seats must be a number, zero or more: every roster seat not retired")
    seen, age = footer_state(records, now)
    mode, source = questioncount.ask_mode(os.environ if env is None else env, records)
    note = ""
    if mode == "form":
        first = "form"
        if live_seats > 0:
            note = " (watch gap: seats are running)"
    elif live_seats == 0 and (mode != "footer" or not seen):
        first = "form"
        if mode == "footer":
            note = " (footer not showing: form)"
    else:
        first = "disk+notify" if blocking or not seen else "disk"
    if seen:
        second = "footer: seen %s ago" % format_age(age)
    elif age is None:
        second = "footer: not seen (no stamp yet)"
    else:
        second = "footer: not seen (last %s ago)" % format_age(age)
    return [first, second, "mode: %s (%s)%s" % (mode, source, note)]


def how_notes(lines):
    """The notes `how`'s three lines carry, as (kind, `->` line) pairs: `watch-gap`, `footer-form` (footer mode, no
    seat, no footer), `mode-unknown`, `footer-not-seen`. `how()` stays three lines; the CLI and `orch-boot` print
    these beside them."""
    _first, second, third = lines
    notes = []
    if third.endswith("(watch gap: seats are running)"):
        notes.append(("watch-gap", "-> watch gap: your partner chose `form` with seats running, so nothing watches "
                                   "the seats while a form is open; say so once per session, then put up the form"))
    if third.endswith("(footer not showing: form)"):
        notes.append(("footer-form", "-> in `footer` mode with no seat running and no footer showing, the question "
                                     "goes by form"))
    if third.startswith("mode: ? "):
        notes.append(("mode-unknown", "-> the mode is unreadable %s, so it behaves as `auto`: tell your partner once "
                                      "per session which source it is; `/orch-ask auto` clears a file (a directory "
                                      "named `ask-mode` is removed by hand), re-running setup clears the policy line"
                      % third[len("mode: ? "):]))  # `?` never carries a note, so the rest is `(<source>)`
    if second.startswith("footer: not seen"):
        notes.append(("footer-not-seen", "-> the footer is not showing: tell your partner once per session, in its "
                                         "own short message (or the form's prose mirror when one is up), never inside "
                                         "a longer report, and give them `orch-questions snippet` fitted to their "
                                         "status-line script (`--payload-var <the variable it reads stdin into>`, "
                                         "`--leading-newline` when its own output ends without a newline); never "
                                         "write their script or settings"))
    return notes


def how_steps(records, lines, blocking):
    """The `->` lines `orch-questions how` prints after its three lines: the step for the way it chose, then one per
    note. Only what comes before `add`: `add` prints everything after it."""
    if lines[0] == "form":
        way = ("-> put up the form (the question tool), one question per item, with a one-line prose mirror of each "
               "in the same reply")
    else:
        way = ("-> write the question file (the form's own shape; one question per file), then run orch-questions add "
               "--dir %s --token <yours> --file <question.json>%s --context \"<what each answer unblocks>\" and do "
               "what `add` prints" % (records, " --blocking" if blocking else ""))
    return [way] + [text for _kind, text in how_notes(lines)]


def add_steps(records, path, blocking, now=None):
    """What `orch-questions add` prints on success, after the path: the mirror, the mark step, the notify step when
    `how` would say `disk+notify` (it blocks, or the footer is not seen: the same predicate), and end the turn."""
    seen, _age = footer_state(records, now)
    qid = os.path.basename(path)[:-len(".json")]
    steps = ["-> mirror the question as one prose line in your reply: a form or a footer can be missed, the "
             "scrollback line is what is recovered",
             MARK_STEP]
    if blocking or not seen:
        steps.append("-> notify: run orch-questions notified %s --dir %s --token <yours> first, then send one "
                     "notification (load the deferred PushNotification; \"not sent\" is an expected outcome); on exit "
                     "3, do what `notified` prints" % (qid, records))
    steps.append("-> end the turn; never sit waiting for the answer: the footer shows the count in every pane that "
                 "runs the snippet, and your partner answers with /orch-questions")
    return steps


MARK_STEP = ("-> run your backend preset's mark step, if it has one (not after `acted`: it does not change the open "
             "count); a failed mark is reported once and never blocks: the question on disk is the record")

# What `notified` prints on exit 3, per refusal cause (`address.Refused.cause`).
_NOTIFIED_STOP = ("-> stop: you don't hold the address online (a successor holds it, it is reseating, or you never "
                  "went online): send no notification, act on nothing and tell your partner")
NOTIFIED_NEXT = {
    "no-address": _NOTIFIED_STOP,
    "not-holder": _NOTIFIED_STOP,
    "not-online": _NOTIFIED_STOP,
    "closed": "-> stop: this effort is closed, so no session holds its address: send no notification, act on nothing "
              "and tell your partner; reopening is their call",
    "not-open": "-> skip the push: the question is no longer open (answered or withdrawn)",
    "already-notified": "-> skip the push: the question is already marked as notified (the mark is written before the "
                        "push, so delivery is unconfirmed); tell your partner if you doubt it arrived",
}


def _mode_holder(records, token):
    """The address, when `token` holds it and it is online. A refusal says who does hold it (and its state), so the
    partner knows which pane the switch belongs in; no address file is its own refusal."""
    addr = address.read(records)  # a corrupt address is BadInput (exit 2)
    try:
        address.require_holder(addr, token)
    except Refused as exc:
        if addr is None:
            raise Refused("no address file in %s: the orchestrator must set itself online first" % records)
        raise Refused("%s; the address is held by session %s (%s)" % (exc, addr["name"], addr["state"] or "no state"),
                      cause=exc.cause)
    return addr


def _write_mode(records, mode):
    path = os.path.join(records, MODE_FILE)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(mode + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def set_mode(records, token, mode):
    """Write `<records>/ask-mode`; return the mode. The holder only, under the lock; the file lands by temp + replace."""
    if mode not in MODES:
        raise BadInput("the mode must be one of %s, found %r" % (", ".join(MODES), mode))
    with address.locked(records):
        _mode_holder(records, token)
        _write_mode(records, mode)
    return mode


def toggle_mode(records, token, env=None):
    """`auto` goes to `footer`; `footer`, `form` and `?` go to `auto`, judged on the resolved mode (file, policy or
    default). The read and the write share one lock, so two toggles never read the same value. Returns the new mode."""
    with address.locked(records):
        _mode_holder(records, token)
        current, _ = questioncount.ask_mode(os.environ if env is None else env, records)
        new = "footer" if current == "auto" else "auto"
        _write_mode(records, new)
    return new
