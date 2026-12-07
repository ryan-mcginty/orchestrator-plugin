"""Prose-ask detector: does a turn's final message ask the partner for something that no open question names?

The core skill says every such ask is a question on disk. This module finds the sentences that look like one, drops
those an open question already names, and reports which of six gates fire. The detector and `gates` are pure
functions; the log and the hook's flow (`decide`) are below them and take every path and environment as arguments.

The patterns and exclusions are the ones measured on a replay of real turns; a narrower or wider pattern changes the
measured rates, so change them together with a new measurement.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import time

from orchlib import sessionstate

YOU = r"(?:your|you)"
# "core": waiting on the partner, needs their approval, "tell me", direct questions to them.
CORE = {
    "waiting_on_you": r"\b(?:waiting|waits?)\s+(?:for|on)\s+" + YOU + r"\b|^\W*(?:still\s+)?waiting on you\W*:",
    "needs_your": r"\b(?:only\s+)?needs?\s+your\s+(?:ok|okay|approval|go|go-ahead|decision|answer|ruling|word|sign-?off|call|pick|review|merge)\b",
    "tell_me": r"\b(?:let me know|tell me (?:which|whether|if|when|what|how)|say the word)\b",
    "direct_question": r"\b(?:should I|shall I|do you want|would you like|want me to|which (?:one|option) do you|what should I|is it ok(?:ay)? (?:to|if))\b[^?\n]{0,200}\?",
    "once_you": r"\bonce you (?:approve|confirm|decide|say so|give the go|merge|restart|reply|answer)\b",
}
# "wide": shapes the core misses (awaiting, please <verb>, blocked on you, ready for your <noun>, a to-do for them).
WIDE = {
    "awaiting_your": r"\bawait(?:s|ing)?\s+" + YOU + r"\b",
    "please_verb": r"\bplease\s+(?:approve|confirm|merge|review|restart|run|check|decide|answer|pick|choose|reply|look|test|try|reload|type|paste|open)\b",
    "blocked_on_you": r"\bblock(?:ed|s|ing)?\s+on\s+" + YOU + r"\b",
    "ready_for_your": r"\bready for your\s+(?:review|approval|ok|go|merge|look|eyes|call|decision|sign-?off|pass|test)\b",
    "your_call": r"\byour (?:call|pick|choice|decision)\s*[:?]|^\W*your (?:call|pick)\b",
    "could_you": r"\b(?:could|can|would|will) you\b[^?\n]{0,200}\?",
    "you_need_to": r"\byou(?:'ll)? (?:need|have|want) to\s+(?:approve|confirm|merge|review|restart|run|check|decide|answer|pick|choose|reply|look|test|reload|type|paste|open|log|sign|install|set|re-?auth|click|grant|update)\b",
}
# "anyq": any unit that ends in a question mark (a brainstorm's clarifying question has no marker words).
ANYQ = {"any_question": r"\?\W*$"}
FAMILIES = {"core": CORE, "wide": WIDE, "anyq": ANYQ}
RX = {(fam, k): re.compile(v, re.I | re.M) for fam, d in FAMILIES.items() for k, v in d.items()}
BASE = ("core", "wide")
WITH_ANYQ = ("core", "wide", "anyq")

NEG = re.compile(r"\b(?:nothing|no|not|none|never|without|neither|nor)\b|n't\b", re.I)
PAST_GOV = re.compile(r"\b(?:was|were|had been|wasn't|weren't)\s+(?:still\s+|also\s+)?$", re.I)  # right before the match
PAST_CL = re.compile(r"\b(?:earlier|already answered|you answered|you said|you gave|you chose|you picked|answered)\b", re.I)
COND_CL = re.compile(r"\b(?:if|when|after|once)\b.*\bI(?:'ll| will)\b", re.I)
CLAUSE_SPLIT = re.compile(r";|:\s|, but\b|\band\b|\s[—–-]{1,2}\s", re.I)
FENCE = re.compile(r"```.*?```", re.S)
QUOTE_LINE = re.compile(r"^\s*>.*$", re.M)
CODE = re.compile(r"`[^`\n]+`")
SENT_END = re.compile(r"(?<=[.!?])[\"')\]*]*\s+(?=[\"'(\[*#`]*[A-Z0-9])|\n")
LABEL = re.compile(r":\**\s*$")
LISTITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
STOP = {"the", "and", "for", "you", "your", "that", "this", "with", "are", "was", "were", "has", "have", "had", "but",
        "not", "its", "it's", "from", "into", "onto", "then", "than", "them", "they", "their", "there", "here", "what",
        "which", "when", "will", "would", "should", "could", "can", "one", "two", "all", "any", "now", "still", "just",
        "also", "out", "off", "our", "his", "her", "him", "she", "who", "how", "why", "yes", "too", "via", "per", "each",
        "only", "about", "after", "before", "over", "under", "again", "more", "most", "some", "such", "own", "same",
        "being", "been", "does", "did", "doing", "let", "know", "tell", "want", "need", "needs", "waiting", "wait",
        "please", "question", "questions", "open", "ask", "asks", "asked"}
NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
COUNT_RX = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b[^.\n]{0,40}?\bquestions?\b", re.I)
MAX_HEADER = 60


def words(text):
    return {w for w in re.findall(r"[a-z][a-z0-9'_-]{2,}", text.lower()) if w not in STOP}


def _str(value):
    return value if isinstance(value, str) else ""


def open_questions(rows):
    """The open-question facts the excusal needs, from `questions._list` rows: id, header and a bag of the content
    words of the header, text, options and context. Rows that are unreadable or not objects are skipped."""
    out = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("unreadable") or not isinstance(row.get("question"), dict):
            continue
        q = row["question"]
        opts = " ".join("%s %s" % (_str(o.get("label")), _str(o.get("description")))
                        for o in q.get("options") or [] if isinstance(o, dict))
        header = _str(q.get("header"))
        out.append({"id": _str(row.get("id")), "header": header,
                    "bag": words(" ".join([header, _str(q.get("question")), opts, _str(row.get("context"))]))})
    return out


def units(text):
    """Split a final message into sentence units: fences and quote lines out; inline code protected from the
    splitter (the sentence splitter needs whitespace after the full stop, so versions, file names and question ids,
    which have none, never split); a label line (ends in ':') plus the list items under it is one unit."""
    body = QUOTE_LINE.sub(" ", FENCE.sub(" ", text))
    store = []

    def protect(m):
        store.append(m.group(0))
        return "\x00%d\x01" % (len(store) - 1)

    body = CODE.sub(protect, body)
    lines = body.split("\n")
    merged, i = [], 0
    while i < len(lines):
        ln = lines[i]
        if LABEL.search(ln.strip()) and ln.strip():
            j = i + 1
            group = [ln]
            while j < len(lines) and (LISTITEM.match(lines[j]) or (not lines[j].strip() and j + 1 < len(lines)
                                                                     and LISTITEM.match(lines[j + 1]) and j == i + 1)):
                group.append(lines[j])
                j += 1
            if len(group) > 1:
                merged.append(("L", " ".join(g.strip() for g in group)))
                i = j
                continue
        merged.append(("S", ln))
        i += 1
    out = []
    for kind, chunk in merged:
        pieces = [chunk] if kind == "L" else SENT_END.split(chunk)
        for p in pieces:
            p = re.sub(r"\x00(\d+)\x01", lambda m: store[int(m.group(1))], p).strip()
            if p:
                out.append(p)
    return out


def _clause_of(unit, pos):
    start = 0
    for m in CLAUSE_SPLIT.finditer(unit):
        if m.end() <= pos:
            start = m.end()
        elif m.start() > pos:
            return start, m.start()
    return start, len(unit)


def detect(text, fams=BASE):
    """[("family:pattern", unit)] for every unit with a match that its own clause does not exclude."""
    out = []
    for u in units(text):
        for (fam, k), rx in RX.items():
            if fam not in fams:
                continue
            hit = rx.search(u)
            if not hit:
                continue
            cs, ce = _clause_of(u, hit.start())
            pre, clause = u[cs:hit.start()], u[cs:ce]
            if NEG.search(pre) or PAST_GOV.search(pre) or PAST_CL.search(clause) or COND_CL.search(clause):
                continue
            out.append(("%s:%s" % (fam, k), u))
            break
    return out


def excused(unit, opened):
    """Why an open question already names this unit (`id`, `header`, `overlap`, `generic-cmd`, `generic-count`), or
    None. The header matches case-insensitively on word boundaries; the overlap is >= half of the unit's content words
    (needs >= 3) found in one open question; the generic forms need `/orch-questions` or a count equal to the open
    count. The plain words `question(s)` excuse nothing."""
    low = unit.lower()
    for q in opened:
        if q["id"] and q["id"] in unit:
            return "id"
        h = q["header"].strip().lower()
        if len(h) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(h) + r"(?![a-z0-9])", low):
            return "header"
    uw = words(unit)
    if len(uw) >= 3:
        for q in opened:
            if len(uw & q["bag"]) / float(len(uw)) >= 0.5:
                return "overlap"
    if opened and "/orch-questions" in low:
        return "generic-cmd"
    for m in COUNT_RX.finditer(low):
        n = m.group(1)
        n = int(n) if n.isdigit() else NUMW.get(n)
        if opened and n == len(opened):
            return "generic-count"
    return None


def gates(text, opened, filed):
    """The six gates over `text`, with `opened` from `open_questions` and `filed` (a question was filed this turn:
    True, False, or None when unknown, which makes B2 and B2q None). A: an ask and nothing open. B: an ask no open
    question names. B2: B and nothing filed this turn. The q forms add the any-question family."""
    out = {}
    for suffix, fams in (("", BASE), ("q", WITH_ANYQ)):
        asks = detect(text, fams)
        unexcused = [a for a in asks if not excused(a[1], opened)]
        b = bool(unexcused)
        out["A" + suffix] = bool(asks) and not opened
        out["B" + suffix] = b
        out["B2" + suffix] = None if filed is None else (b and not filed)
    return out


# --- the fire log and the hook's flow -------------------------------------------------------------------------------

LOG_DIR = "prose-ask"
LOG_NAME = "fires.jsonl"
LOCK_NAME = "fires.lock"
KEEP_SECONDS = 14 * 24 * 3600
MAX_UNIT = 200
MAX_OPEN_LISTED = 4
MAX_TEXT = 20000  # characters of the message's tail the detector reads: bounds the patterns' cost
GATE_ORDER = ("A", "B", "B2", "Aq", "Bq", "B2q")
LINE_KEYS = ("t", "session", "gates", "family", "unit", "open", "n_open")


def _cut(text, limit):
    return sessionstate.sanitise(re.sub(r"\s+", " ", text).strip(), limit)


def fire_line(text, opened, filed, now, session):
    """The log line for this final message, or None when no gate fires. Keys are exactly `LINE_KEYS`: `t`, `session`,
    `gates` (all six gates, each true, false or null when unknowable), `family` and `unit` of one unit (the first
    unexcused ask unit, else the first), `open` (up to four open headers, each cut to 60 characters) and `n_open`.
    Text is cut after control and escape characters are removed. Nothing else of the message is kept."""
    fired = gates(text, opened, filed)
    if not any(fired[g] for g in GATE_ORDER):
        return None
    asks = detect(text, WITH_ANYQ)
    pick = next((a for a in asks if not excused(a[1], opened)), asks[0] if asks else None)
    return {"t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "session": session,
            "gates": {g: fired[g] for g in GATE_ORDER}, "family": pick[0].split(":")[0] if pick else None,
            "unit": _cut(pick[1], MAX_UNIT) if pick else "",
            "open": [_cut(q["header"], MAX_HEADER) for q in opened[:MAX_OPEN_LISTED]], "n_open": len(opened)}


@contextlib.contextmanager
def _locked(directory):
    """Yield True holding an exclusive lock on the log's sibling lock file, or False when it stays held (the caller
    skips its write: a dropped log line is cheaper than a stalled turn end)."""
    fd = os.open(os.path.join(directory, LOCK_NAME), os.O_CREAT | os.O_RDWR | sessionstate.NOFOLLOW, 0o600)
    try:
        held = False
        for _ in range(sessionstate.LOCK_TRIES):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                time.sleep(sessionstate.LOCK_WAIT)
        yield held
    finally:
        os.close(fd)


def _stamp(row):
    try:
        stamp = json.loads(row).get("t")
    except (ValueError, AttributeError):
        return None
    return stamp if isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp) else None


def _due(path, now):
    """Whether the log's first line (the oldest: lines are appended in time order) is past the 14 days or unreadable."""
    try:
        with open(path, encoding="utf-8") as fh:
            first = fh.readline()
    except OSError:
        return False
    stamp = _stamp(first)
    return stamp is None or stamp < time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - KEEP_SECONDS))


def _prune_locked(path, now):
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - KEEP_SECONDS))
    try:
        with open(path, encoding="utf-8") as fh:
            rows = fh.readlines()
    except OSError:
        return
    kept = [r for r in rows if (_stamp(r) or "") >= cutoff and _stamp(r)]  # a line with no valid `t` is dropped
    if len(kept) == len(rows):
        return
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        os.unlink(tmp)
    except OSError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | sessionstate.NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.writelines(kept)
    os.replace(tmp, path)


def prune_log(data_dir, now):
    """Drop log lines older than 14 days. Costs one file open and one line read when nothing is due."""
    directory = os.path.join(data_dir, LOG_DIR)
    path = os.path.join(directory, LOG_NAME)
    if not _due(path, now) or not sessionstate.safe_dir(directory):
        return
    with _locked(directory) as held:
        if held:
            _prune_locked(path, now)


def log_fire(data_dir, line, now):
    """Append `line` to the fire log: the directory 0700 (a symlink or another user's directory is refused), the file
    0600 on every write, the append one `write` under the lock. The prune is `prune_log`'s, run before this."""
    directory = os.path.join(data_dir, LOG_DIR)
    if not sessionstate.safe_dir(directory):
        return
    path = os.path.join(directory, LOG_NAME)
    with _locked(directory) as held:
        if not held:
            return
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | sessionstate.NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))
        finally:
            os.close(fd)


def decide(env, payload, now, data_dir, manifest_path):
    """Log a fire for this Stop payload when it is the orchestrator pane's and a gate fires; return the line written,
    else None. Reads in the cheapest-first order and stops at the first "no": the payload, the option, the pane
    (`questioncount.here_records`), the prune, the detector, then the open questions. Writes only the log.

    "Filed this turn" is a question file stamped at or after the turn's start (`prompt_at`); it is unknown (B2 and B2q
    are null) with no readable `prompt_at`, and on a second Stop of one turn (`stop_hook_active`), where another Stop
    hook's timing can move `prompt_at`."""
    from orchlib import config, questioncount, questions

    if not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop" or payload.get("agent_id"):
        return None
    session, text = payload.get("session_id"), payload.get("last_assistant_message")
    if not isinstance(session, str) or not isinstance(text, str) or not text.strip():
        return None
    if not config.prose_ask_enabled(env, manifest_path):
        return None
    records = questioncount.here_records(env, session)
    if records is None:
        return None
    prune_log(data_dir, now)
    text = text[-MAX_TEXT:]
    if not detect(text, WITH_ANYQ):
        return None
    opened = open_questions(questions.read_open(records))
    began = sessionstate.prompt_at(data_dir, session)
    filed = None if began is None or payload.get("stop_hook_active") is True else questioncount.filed_since(records, began)
    line = fire_line(text, opened, filed, now, session)
    if line is None:
        return None
    log_fire(data_dir, line, now)
    return line
