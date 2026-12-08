"""The logic of `orch-own-workspace`: read this session's own workspace after a boot and classify the
predecessor's terminal. The command (`bin/orch-own-workspace`) holds the argument parsing, the usage text and the
exit; `run` takes the parsed options and prints the report, and raises `paradevws.Stop` with the exit code.
"""
import calendar
import json
import math
import os
import re
import sys
import time

import paradevws
import screens
from paradevws import Stop

UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
ME_TERMINAL = re.compile(r"\bterminal\W{0,3}(%s)" % UUID)
RERUN = ("  -> expected right after a re-seat: run this command again in a minute; report it only if it is still "
         "running then")
REPORT_NEXT = "  -> report it to your partner; never close it, never message it"


def json_of(cmd, what):
    proc = paradevws.run(cmd)
    if proc.returncode != 0:
        raise Stop(paradevws.EXIT_FAILED, "%s failed: %s" % (what, proc.stderr.strip() or proc.returncode))
    try:
        return json.loads(proc.stdout)
    except ValueError:
        raise Stop(paradevws.EXIT_FAILED, "%s printed no JSON" % what)


def address_fields(records):
    """The `key: value` lines of ONE `orch-inbox address get`, as a dict (prev_terminal, since and state come from the
    same read)."""
    proc = paradevws.run(["orch-inbox", "address", "get", "--dir", records])
    if proc.returncode != 0:
        raise Stop(paradevws.EXIT_FAILED, "orch-inbox address get failed: %s" % (proc.stderr.strip() or proc.returncode))
    fields = {}
    for line in proc.stdout.splitlines():
        key, sep, value = line.partition(": ")
        if sep and value.strip():
            fields.setdefault(key.strip(), value.strip())
    return fields


def clock_override():
    """$ORCH_OWN_WORKSPACE_NOW, epoch seconds: the clock the hand-over window judges against (a test hook; unset, the
    real clock). A value that is not a number is ignored."""
    try:
        return float(os.environ["ORCH_OWN_WORKSPACE_NOW"])
    except (KeyError, ValueError):
        return None


def since_epoch(fields):
    """(epoch seconds of the address's online stamp, None) or (None, why there is none): the stamp must be there,
    readable, and the address `online`."""
    state = fields.get("state")
    if state == "reseating":
        return None, "the address state is reseating, not online: a reseating stamp is not an online stamp"
    if state != "online":
        return None, "the address state is %s, not online: only an online address carries a hand-over time" % (
            state or "unknown")
    try:
        return calendar.timegm(time.strptime(fields.get("since", ""), "%Y-%m-%dT%H:%M:%SZ")), None
    except ValueError:
        return None, "no hand-over time on the address (since: %r is absent or unreadable)" % fields.get("since")


def handover_state(fields, session_id, now=None):
    """(prev_terminal, None) when the hand-over path's ADDRESS conditions hold on this read, else (None, why not): the
    address is `online`, names this session, carries a `prev_terminal`, and has a readable `handover_since` (the time a
    new token went online over a reseating) under screens.HANDOVER_MAX_AGE old. The age is the hand-over's, never
    `since`'s: the holder's own writes move `since`. A `prev_terminal` with no `handover_since` is an address written
    before that field, so the path does not apply. The screen conditions are `Reader.hand_over`'s."""
    if not session_id:
        return None, "off: this session's id is unknown ($CLAUDE_CODE_SESSION_ID is unset and no --session)"
    state = fields.get("state")
    if state != "online":
        return None, "off: the address state is %s, not online (the successor has not come online)" % (state or "unknown")
    held = fields.get("session")
    if not held:
        return None, "off: the address names no session id, so it cannot be shown to be this session's"
    if held != session_id:
        return None, "off: the address names another session (%s), not this one (%s)" % (held, session_id)
    if not fields.get("prev_terminal"):
        return None, "off: the address names no prev_terminal"
    if not fields.get("handover_since"):
        return None, ("off: the address records no hand-over time (no handover_since: an address written before that "
                      "field, or not a hand-over); only the strict screen path applies")
    try:
        since = calendar.timegm(time.strptime(fields["handover_since"], "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return None, "off: no hand-over time on the address (handover_since: %r is unreadable)" % fields["handover_since"]
    age = (time.time() if now is None else now) - since
    if age >= screens.HANDOVER_MAX_AGE:
        return None, "off: the hand-over was %d minutes ago; the hand-over path holds under %d minutes" % (
            age // 60, screens.HANDOVER_MAX_AGE // 60)
    return fields["prev_terminal"], None


def me_terminal(path):
    """The terminal id on the `- Me:` bullet of `## Roster`: the first UUID directly after the word `terminal`. The
    bullet runs over its indented continuation lines. (id or None, note or None)"""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
    except OSError as exc:
        return None, "note: the continuation is not readable (%s): no Me-line candidate" % exc
    in_roster = False
    bullet = None
    for line in lines:
        if line.startswith("## "):
            in_roster = line.strip() == "## Roster"
            if bullet is not None:
                break
            continue
        if not in_roster:
            continue
        if bullet is None:
            if line.startswith("- Me:"):
                bullet = [line]
            continue
        if line.startswith("  ") and line.strip():
            bullet.append(line)
        else:
            break
    if bullet is None:
        return None, None
    found = ME_TERMINAL.search(" ".join(l.strip() for l in bullet))
    return (found.group(1) if found else None), None


def roster_terminals(records):
    """The predecessor candidates the roster file gives: ([(terminal, label)], note). The `orchestrator` row's terminal,
    then the newest `retired-terminal` row's, which counts with or without an orchestrator terminal. ([], None) when
    the file is absent or has neither row with a terminal; ([], note) when it does not parse (never an exit 1). The
    caller adds the Me line when no orchestrator terminal came back."""
    if not os.path.exists(os.path.join(records, "roster")):
        return [], None
    try:
        proc = paradevws.run(["orch-roster", "--dir", records, "show"])
    except (OSError, Stop):
        return [], "note: orch-roster could not be run: no roster-file candidate"
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout or "").strip().splitlines()
        return [], "note: the roster file is not readable (%s): falling back to the Me line" % (why[-1] if why else proc.returncode)
    orch, retired = None, None
    for line in proc.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        fields = dict(tok.partition("=")[::2] for tok in rest.split() if "=" in tok)
        if kind == "orchestrator" and fields.get("terminal"):
            orch = fields["terminal"]
        elif kind == "retired-terminal" and fields.get("terminal"):
            retired = fields["terminal"]  # the newest one is written last
    out = []
    if orch:
        out.append((orch, "roster orchestrator row"))
    if retired:
        out.append((retired, "roster retired-terminal row"))
    return out, None


def listed_panes(listing):
    """Every pane dict that shows a terminal, in `tabs[]` then `sidebar.tabs[]` order."""
    tabs = list(listing.get("tabs") or []) + list((listing.get("sidebar") or {}).get("tabs") or [])
    return [pane for tab in tabs for pane in tab.get("panes") or [] if pane.get("terminalId")]


def panes_of(listing):
    """Every pane id by the terminal it shows, in `tabs[]` then `sidebar.tabs[]` order."""
    by_terminal = {}
    for pane in listed_panes(listing):
        by_terminal.setdefault(pane["terminalId"], []).append(pane["id"])
    return by_terminal


def agent_states(listing):
    """Every pane's Claude agent state by the terminal the pane shows: terminal id -> one entry per pane, the agent's
    `state` string, or None for a pane with no Claude agent (or no readable state)."""
    by_terminal = {}
    for pane in listed_panes(listing):
        agent = pane.get("agent")
        state = agent.get("state") if isinstance(agent, dict) and agent.get("id") == "claude" else None
        by_terminal.setdefault(pane["terminalId"], []).append(state if isinstance(state, str) else None)
    return by_terminal


def background_panes(listing):
    """Pane ids shown in a main-area tab that is not the active one (`activeTabId` null, absent or naming no main-area
    tab: none is known to be in the background). Sidebar tabs are not judged: the sidebar keeps its own active tab."""
    tabs = listing.get("tabs") or []
    active = listing.get("activeTabId")
    if not active or active not in [tab.get("id") for tab in tabs]:
        return set()
    return set(pane["id"] for tab in tabs if tab.get("id") != active for pane in tab.get("panes") or [])


def tag_set(value):
    if isinstance(value, list):
        return set(str(v).strip() for v in value)
    return set(t.strip() for t in str(value or "").split(",") if t.strip())


class Reader:
    def __init__(self, workspace, own, continuation, since, no_since, now=None, session_id=None, read_gap=3.0):
        self.workspace = workspace
        self.own = own
        self.continuation = continuation
        self.since = since
        self.no_since = no_since
        self.now = now
        self.session_id = session_id
        self.read_gap = read_gap
        self.pane_agents = {}   # terminal id -> the agent state of each pane showing it (`agent_states`)
        self.hand_prev = None   # the address's prev_terminal while the hand-over path holds, else None
        self.hand_off = "the address has not been read"

    def use_address(self, fields):
        """Judge the hand-over path's address conditions on `fields` (one `orch-inbox address get`); re-run it on a
        fresh read after a wait."""
        self.since, self.no_since = since_epoch(fields)
        self.hand_prev, self.hand_off = handover_state(fields, self.session_id, self.now)

    def read_text(self, tid):
        data = json_of(["superset", "terminals", "read", "--workspace", self.workspace, "--local", "--terminal", tid,
                        "--json"], "superset terminals read")
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str):
            raise Stop(paradevws.EXIT_FAILED, "superset terminals read printed no text")
        return text

    def hand_over(self, tid, text):
        """(class, note) for a screen the strict path read `other`: `finished` when the hand-over path closes it,
        `running` when the screen is live or changed between two reads, else `other` with the `hand-over:` note
        saying why not."""
        if self.hand_prev is None:
            return "other", self.hand_off
        if tid != self.hand_prev:
            return "other", "this terminal is not the address's prev_terminal (it came from the roster or the continuation's Me line)"
        lines = screens.lines_of(text)
        if screens.is_running_wide(lines):
            return "running", None
        top, _, why = screens.idle_tail(lines, hint_ok=True)
        if top is not None:
            why = self.hint_reason(lines, top)
            top = top if why is None else None
        if top is None:
            if screens.rules_missing(lines):
                return self.degraded_hand_over(tid, lines)
            return "other", "the screen does not end idle at the input box (%s)" % why
        if self.read_gap > 0:
            time.sleep(self.read_gap)
        try:
            again = screens.lines_of(self.read_text(tid))
        except Stop as exc:  # one failed read must not end the run: it stays `other`, reported, not closed
            return "other", "the second read failed (%s)" % exc
        top2, _, why2 = screens.idle_tail(again, hint_ok=True)
        if top2 is not None:
            why2 = self.hint_reason(again, top2)
            top2 = top2 if why2 is None else None
        if screens.is_running_wide(again):
            return "running", None
        if top2 is None:
            return "other", "the screen does not end idle at the input box on the second read (%s)" % why2
        if [l.rstrip() for l in lines[:screens.last_rule(lines)]] != [l.rstrip() for l in again[:screens.last_rule(again)]]:
            return "running", None  # the text above the input box changed between two reads: something is drawing
        return "finished", None

    def continuation_paths(self):
        """The continuation path as given and, when it differs, its realpath (the screen may show either); [] when
        no --continuation was given."""
        paths = [self.continuation] if self.continuation else []
        if paths and os.path.realpath(paths[0]) != paths[0]:
            paths.append(os.path.realpath(paths[0]))
        return paths

    def hint_reason(self, lines, top):
        """None unless the footer holds the bare `/tasks to see subagents` hint without the turn's done line (the
        continuation path, then the `✻ ... done` line, nothing else above the rule `top`): then why not. The hint
        names nothing running only for a predecessor that handed over, and the done line is what shows that turn."""
        if not screens.hint_in_footer(lines):
            return None
        paths = self.continuation_paths()
        if not paths:
            return "the footer holds the /tasks hint, which needs --continuation to check the done line"
        why = screens.done_line_reason(lines, paths, top)
        return None if why is None else "the footer holds the /tasks hint, and the screen lacks the done line (%s)" % why

    def idle_reason(self, tid, states):
        """None when `states` (the agent state of each pane showing `tid`) says the agent is idle in every pane."""
        if not states:
            return "no pane lists an agent for this terminal, so its state is unknown"
        if any(state != "idle" for state in states):
            return "the pane listing reports the agent %s, not idle" % ", ".join(
                sorted(set(st or "absent (no Claude agent on the pane)" for st in states)))
        return None

    def corroboration_reason(self, tid, lines, k):
        """None when a degraded input box (a bare `❯` row at lines[k], its rules lost from the read) is corroborated,
        else the first thing missing: the predecessor's pane(s) must all report its agent `idle` (on the listing taken
        before the first read; `degraded_hand_over` checks a fresh one after the second), and the screen above the row
        must show the continuation path and the turn's done line with nothing else between it and the row. (The
        footer is `screens.degraded_box`'s.)"""
        why = self.idle_reason(tid, self.pane_agents.get(tid))
        if why:
            return why
        paths = self.continuation_paths()
        if not paths:
            return "no --continuation given: the path line cannot be checked"
        return screens.done_line_reason(lines, paths, k)

    def degraded_hand_over(self, tid, lines):
        """(class, note) for a screen with a `❯` row and no rule at all. The rules are what proves the input box, so
        a bare `❯` row between blank lines stands in for it only with the corroboration `corroboration_reason` names,
        a second read that matches the first (a guard against a half-drawn screen, not against a stale buffer: a stale
        buffer matches itself) and the agent `idle` again on a fresh pane listing taken after that read (the host's
        state, which a stale buffer cannot fake); anything short of that is `other`, with the cause in the note."""
        k, why = screens.degraded_box(lines)
        if k is None:
            return "other", "%s (%s)" % (screens.RULES_MISSING, why)
        why = self.corroboration_reason(tid, lines, k)
        if why:
            return "other", "%s (%s)" % (screens.RULES_MISSING, why)
        if self.read_gap > 0:
            time.sleep(self.read_gap)
        try:
            again = screens.lines_of(self.read_text(tid))
        except Stop as exc:
            return "other", "the second read failed (%s)" % exc
        if screens.is_running_wide(again):
            return "running", None
        k2, why2 = screens.degraded_box(again)
        if k2 is None:
            return "other", "%s (the second read: %s)" % (screens.RULES_MISSING, why2)
        if [l.rstrip() for l in lines[:k]] != [l.rstrip() for l in again[:k2]]:
            return "other", "%s (the two reads differ above the input box: the screen is still changing)" % screens.RULES_MISSING
        try:
            fresh = agent_states(json_of(["superset", "panes", "list", "--workspace", self.workspace, "--json"],
                                         "superset panes list"))
        except Stop as exc:
            return "other", "%s (the pane listing after the second read failed: %s)" % (screens.RULES_MISSING, exc)
        why = self.idle_reason(tid, fresh.get(tid))
        if why:
            return "other", "%s (after the second read: %s)" % (screens.RULES_MISSING, why)
        return "finished", "degraded"

    def sessions(self):
        data = json_of(["superset", "terminals", "list", "--workspace", self.workspace, "--local", "--json"],
                       "superset terminals list")
        return dict((s.get("terminalId"), s) for s in data.get("sessions") or [] if isinstance(s, dict))

    def classify(self, tid, sessions):
        """(class, prompt_row, session); the session carries `_reason` for an `other`."""
        if self.own and tid == self.own:
            return "yours", None, sessions.get(tid)
        session = sessions.get(tid)
        if session is None:
            return "gone", None, None
        if session.get("exited"):
            return "exited", None, session
        text = self.read_text(tid)
        cls, prompt, reason = screens.classify(text, self.continuation, self.since, self.no_since, self.now)
        by, note = ("screen" if cls == "finished" else None), None
        if cls == "other":
            cls, note = self.hand_over(tid, text)
            if cls == "finished":
                by = "hand-over (prev_terminal, address online for this session)"
                if note == "degraded":
                    by += "; input box rules missing from the read, accepted on corroboration"
                prompt = "empty" if screens.is_blank(screens.prompt_text(screens.lines_of(text))) else "has text"
            elif cls == "running":
                reason = None
        return cls, prompt, dict(session, _text=text, _reason=reason if cls == "other" else None, _by=by,
                                 _note=note if cls == "other" else None)


def above_rule(text, count=8):
    """The last lines above the last rule, verbatim (leading whitespace kept), so a report of an `other` screen carries
    a real capture of any notice or wrapped recap the classifier does not know yet."""
    lines = screens.lines_of(text)
    rule = screens.last_rule(lines)
    if rule is None:
        return []
    return [l.rstrip() for l in lines[max(0, rule - count):rule]]


def last_lines(text, count=5):
    kept = [l.strip() for l in screens.lines_of(text) if not screens.is_blank(l)]
    return " | ".join(kept[-count:])


def run(args):
    records = os.path.abspath(args.dir)
    if not os.path.isdir(records):
        raise Stop(paradevws.EXIT_BAD, "--dir is not a directory: %s" % args.dir)
    if args.continuation is not None and not args.continuation:
        raise Stop(paradevws.EXIT_BAD, "--continuation must not be empty (omit the flag on a first boot)")
    ws = paradevws.find(paradevws.entries(), args.workspace)
    wid = ws.get("id")
    own, own_source = None, None
    if args.terminal:
        own, own_source = args.terminal, "--terminal"
    elif os.environ.get("SUPERSET_TERMINAL_ID"):
        own, own_source = os.environ["SUPERSET_TERMINAL_ID"], "$SUPERSET_TERMINAL_ID"
    listing = json_of(["superset", "panes", "list", "--workspace", wid, "--json"], "superset panes list")
    panes = panes_of(listing)
    session_id = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    address = address_fields(records)
    reader = Reader(wid, own, args.continuation, None, None, clock_override(), session_id, args.read_gap)
    reader.use_address(address)
    reader.pane_agents = agent_states(listing)
    sessions = reader.sessions()

    candidates = []  # [id, [sources]]
    prev = address.get("prev_terminal")
    if prev:
        candidates.append([prev, ["address prev_terminal"]])
    from_roster, roster_note = roster_terminals(records)
    notes = [roster_note] if roster_note else []
    extra = list(from_roster)
    has_orch_row = any(label == "roster orchestrator row" for _, label in from_roster)
    if not has_orch_row and args.continuation is not None:  # the Me line is the fallback, and needs a continuation
        me, me_note = me_terminal(args.continuation)
        if me_note:
            notes.append(me_note)
        if me:
            extra = from_roster + [(me, "continuation Me line")]
    for tid, label in extra:
        for cand in candidates:
            if cand[0] == tid:
                cand[1].append(label)
                break
        else:
            candidates.append([tid, [label]])

    if args.continuation is None and (candidates or address.get("handover_since")):
        notes.append("note: no --continuation: the screen path is off; pass it if this session was started from one")

    def evaluate():
        reader.use_address(address_fields(records))  # the address too is read again: a wait can outlast what it said
        try:  # and so can an agent's state; one failed listing leaves no state (the degraded path then reads `other`) rather than ending the wait
            reader.pane_agents = agent_states(json_of(["superset", "panes", "list", "--workspace", wid, "--json"],
                                                      "superset panes list"))
        except Stop:
            reader.pane_agents = {}  # fail closed: no state is not an idle one
        sess = reader.sessions()
        return sess, dict((tid, reader.classify(tid, sess)) for tid, _ in candidates)

    results = dict((tid, reader.classify(tid, sessions)) for tid, _ in candidates)
    waited_for = [tid for tid, _ in candidates]
    if args.wait > 0:
        start = time.monotonic()
        while any(results[t][0] == "running" for t in waited_for):
            left = args.wait - (time.monotonic() - start)
            if left <= 0:
                break
            for t in waited_for:
                if results[t][0] == "running":
                    print("waiting: predecessor %s running, %ds left" % (t, int(math.ceil(left))))
            sys.stdout.flush()
            time.sleep(min(args.wait_interval, max(left, 0)))
            try:
                sessions, results = evaluate()
            except Stop as exc:  # keep the last good read: the lines below are what the reader acts on
                print("waiting: re-read failed (%s); using the last read" % exc)
                break

    print("workspace: %s %s" % (wid, ws.get("name")))
    if own:
        shown = panes.get(own, [])
        print("own terminal: %s (%s) shown in %d pane(s)" % (own, own_source, len(shown)))
        if not shown:
            print("  show it: superset panes new-tab --workspace %s --terminal %s --json, then superset panes focus "
                  "--workspace %s --pane <paneId from its output> --json (check again before running "
                  "it: a pane opened by agents create may not be listed yet)" % (wid, own, wid))
        elif len(shown) > 1:
            print("  note: %d panes show your terminal; closing any one ends your session; leave them" % len(shown))
        elif shown[0] in background_panes(listing):
            print("  focus it: superset panes focus --workspace %s --pane %s --json" % (wid, shown[0]))
    else:
        print("own terminal: unknown")
    if args.domain:
        want_name = "%s-orchestrator" % args.domain
        name = ws.get("name") if isinstance(ws.get("name"), str) else ""
        if name.startswith("? "):
            name = name[2:]
        if name == want_name and args.domain in tag_set(ws.get("tags")):
            print("name/tag: ok")
        else:
            print("name/tag: fix: superset workspaces update %s --local --name %s --tag %s (replaces the tag set), "
                  "then run orch-workspace-mark" % (wid, want_name, args.domain))
    else:
        print("name/tag: not checked")
    if args.session and os.environ.get("CLAUDE_CODE_SESSION_ID") and args.session != os.environ["CLAUDE_CODE_SESSION_ID"]:
        print("session: --session %s is used; $CLAUDE_CODE_SESSION_ID is %s" % (args.session,
                                                                                os.environ["CLAUDE_CODE_SESSION_ID"]))
    for note in notes:
        print(note)

    for tid, srcs in candidates:
        cls, prompt, session = results[tid]
        print("predecessor %s (%s): %s" % (tid, ", ".join(srcs), cls))
        closable = own is not None and cls in ("exited", "finished", "gone")
        shown = panes.get(tid, [])
        if cls == "yours":
            print("  -> your own terminal: leave it, nothing to close")
        elif own is not None and cls == "gone" and not shown:
            print("  -> already gone: nothing to close")
        elif closable:
            if cls == "finished":
                print("  by: %s" % (session or {}).get("_by"))
                print("  prompt row: %s" % ("empty" if prompt == "empty" else
                                            "has text (a suggestion or a draft; the read cannot tell)"))
            if shown:
                print("  close: superset panes close --workspace %s --pane %s --json" % (wid, shown[0]))
                if len(shown) > 1:
                    print("  note: two panes show it; the close ends the terminal, re-run this command for the "
                          "dead pane")
            else:
                print("  close: superset terminals close --workspace %s --local --terminal %s --json" % (wid, tid))
            print("  -> run the close line yourself, then run this command again; the close is done when a run "
                  "prints no close: and no running line")
        else:
            text = (session or {}).get("_text", "")
            title = (session or {}).get("title")
            print("  report: title=%s last lines: %s" % (title, last_lines(text)))
            if cls == "other":
                if (session or {}).get("_reason"):
                    print("  reason: %s" % session["_reason"])
                if (session or {}).get("_note"):
                    print("  hand-over: %s" % session["_note"])
                for line in above_rule(text):
                    print("    |%s" % line)
            if cls == "running" and "address prev_terminal" in srcs:
                print(RERUN)
            else:
                print(REPORT_NEXT)
    known = set(tid for tid, _ in candidates)
    for tid, session in sorted(sessions.items(), key=lambda kv: str(kv[0])):
        if tid in known or (own and tid == own):
            continue
        print("other terminal %s title=%s exited=%s: presumed the owner's; report it, never close it" % (
            tid, session.get("title"), str(bool(session.get("exited"))).lower()))
    dead = set(tid for tid in panes if tid not in sessions or sessions[tid].get("exited"))
    for tid in sorted(dead):
        if tid in known:
            continue
        for pid in panes[tid]:
            print("dead pane %s -> %s: report it" % (pid, tid))
    return 0
