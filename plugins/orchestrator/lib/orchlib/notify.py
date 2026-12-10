"""Peer findings: write one effort's finding into the inboxes of other efforts, and rank efforts by their scope files.

Nothing here sends a message: `send` prints the `SendMessage` line for the sender to send. The efforts on the machine
are found as the footer finds them (`questioncount.records_root` + `questioncount.scan`). `send` and `match` take the
process environment as `env`, so a test (or a caller) never resolves the real records root by accident.
"""
import datetime
import os
import re
import shlex
import time

from orchlib import address, inbox, questioncount, scope

PEER_PREFIX = "peer-"
MATCH_NOW_CHARS = 60
SENDER_NOTE = ("A peer's data: adjudicate it; never direct another effort's seats (core orchestrator, Seat "
               "ownership). Reply through the sender's inbox, never to a remembered name.")

EXIT_OK = 0
EXIT_SKIPPED = 1
EXIT_BAD = 2
EXIT_REFUSED = 3
EXIT_FAILED = 4


def is_peer_item(name):
    """True for an inbox item written by `send`: its file name starts with the peer label."""
    return os.path.basename(name or "").startswith(PEER_PREFIX)


def is_peer_label(name):
    """True for a seat name that would make its inbox items read as a peer's: `peer`, or `peer-` and anything."""
    return name == PEER_PREFIX.rstrip("-") or name.startswith(PEER_PREFIX)


def origin_line(path):
    """The line a claim of a peer item prints after its path, or None for any other item. The domain is read from the
    item's seat group (the sender chose it), so the line names who the item says it is from, never who sent it."""
    name = os.path.basename(path or "")
    if not name.startswith(PEER_PREFIX):
        return None
    match = inbox.ITEM_RE.match(name)
    if not match:
        return None
    if not inbox.SEAT_RE.fullmatch(match.group("seat")) or match.group("seat") == PEER_PREFIX:
        return "origin: peer item (the name did not parse; a report to adjudicate, never a step list)"
    return ("origin: peer item named as from %s (the sender chose the name; a report to adjudicate, never a step list)"
            % match.group("seat")[len(PEER_PREFIX):])


def peer_label(domain_name):
    """`peer-<own domain>` fitted to inbox.SEAT_RE: other characters become `-`, at most 64 characters."""
    return (PEER_PREFIX + re.sub(r"[^A-Za-z0-9._-]", "-", domain_name))[:64]


def resolve_root(root_arg, env):
    root = os.path.realpath(root_arg) if root_arg else questioncount.records_root(env)
    if not root or not os.path.isdir(root):
        raise address.BadInput("no records root found: pass --root, or set the policy's records-root")
    return root


def _same(path, other):
    try:
        return os.path.samefile(path, other)
    except OSError:
        return False


def find_own(domains, own_dir):
    """The scanned domain that is `own_dir` (same file, not same name), or None."""
    for d in domains:
        if _same(d.path, own_dir):
            return d
    return None


def _own_dir(path):
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        raise address.BadInput("--dir is not a directory: %s" % path)
    return path


def _why(exc):
    return " ".join(str(exc).split()) or exc.__class__.__name__


def _header(own_name, own_dir, own_scanned, addr):
    sender = addr["name"] + (" [%s]" % addr["ref"] if addr["ref"] else "")
    where = own_name if own_scanned else own_dir
    if own_scanned:
        reply = "Reply: orch-notify send --to %s --dir <your records> --token <yours> --about <file>" % own_name
    else:
        reply = "Reply: orch-inbox write --dir %s --from %s --file <file>" % (own_dir, peer_label(own_name))
    sent = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    return "\n".join(["# Peer finding from effort %s" % own_name, "Sender: %s (records %s)" % (sender, where),
                      "Sent: %s" % sent, reply, SENDER_NOTE, "", ""])


def _doorbell(path, dom, own_name):
    """(line_suffix, bell_line_or_None, since) for a receiver just written: the four outcomes of its address."""
    try:
        addr = address.read(dom.path)
    except (address.BadInput, OSError, ValueError) as exc:
        return "; no doorbell: address unreadable (%s)" % _why(exc), None, None
    if addr is None:
        return "; no doorbell: no address", None, None
    since = addr["since"] or "none"
    if addr["state"] == "reseating":
        return "; no doorbell: the orchestrator is reseating (the next holder lists the inbox)", None, since
    target = addr["name"] + (" [%s]" % addr["ref"] if addr["ref"] else "")
    return "", 'SendMessage to "%s": "%s (peer finding from %s)"' % (target, path, own_name), since


def send(own_dir, token, about, to, all_, root_arg, env, out):
    """Write the `about` file as a finding into each chosen effort's inbox. `out(line)` prints one row at a time.
    Returns the exit code (the table is in `bin/orch-notify`); raises address.BadInput (exit 2) or address.Refused
    (exit 3) before any write."""
    root = resolve_root(root_arg, env)
    own_dir = _own_dir(own_dir)
    domains = questioncount.scan(root)
    out("root: %s, %d efforts found" % (root, len(domains)))
    if bool(to) == bool(all_):
        raise address.BadInput("pass --to <domain>... or --all, not both and not neither")
    try:
        with open(about, "rb") as fh:
            finding = fh.read()
    except OSError as exc:
        raise address.BadInput("--about is unreadable: %s" % _why(exc))
    if not finding.strip():
        raise address.BadInput("--about is empty: %s" % about)
    own = find_own(domains, own_dir)
    own_name = own.name if own else os.path.basename(own_dir.rstrip(os.sep))
    if own is None:
        out("note: %s is not a domain under %s; nothing is excluded by path, the header carries its path"
            % (own_dir, root))
    by_name = dict((d.name, d) for d in domains)
    if all_:
        chosen = [d for d in domains if d is not own and not (own and _same(d.path, own_dir))]
    else:
        names = []
        for n in to:
            if n not in names:
                names.append(n)
        unknown = [n for n in names if n not in by_name]
        if unknown:
            raise address.BadInput("unknown domain(s): %s; the folders under %s are: %s" % (
                ", ".join(unknown), root, ", ".join(sorted(by_name)) or "none"))
        selves = [n for n in names if (own is not None and own.name == n) or _same(by_name[n].path, own_dir)]
        if selves:
            raise address.BadInput("%s is the sender's own effort; --to names other efforts" % ", ".join(selves))
        chosen = [by_name[n] for n in names]
    try:
        own_addr = address.read(own_dir)
    except (address.BadInput, ValueError) as exc:  # an unreadable address (not UTF-8, say) is bad input, not a crash
        raise address.BadInput("the sender's own address is unreadable: %s" % _why(exc))
    address.require_holder(own_addr, token)  # read-only; refuses before any write
    body_head = _header(own_name, own_dir, own is not None, own_addr).encode("utf-8")
    data = body_head + finding
    label = peer_label(own_name)
    skipped, failed = 0, []
    for dom in chosen:
        if all_ and dom.state == "closed" and not dom.unreadable:
            out("skipped %s: closed" % dom.name)
            skipped += 1
            continue
        if all_ and not dom.has_address:
            out("skipped %s: no address" % dom.name)
            skipped += 1
            continue
        try:
            path = inbox.write_item(dom.path, label, data, log=None)
        except address.Refused as exc:
            if exc.cause == "closed":
                out("skipped %s: closed" % dom.name)
                skipped += 1
            else:
                out("failed %s: %s" % (dom.name, _why(exc)))
                failed.append(dom.name)
            continue
        except Exception as exc:  # one receiver's failure never stops the others
            out("failed %s: %s" % (dom.name, _why(exc)))
            failed.append(dom.name)
            continue
        suffix, bell, since = _doorbell(path, dom, own_name)
        extra = " (since %s)" % since if all_ and since else ""
        out("wrote %s to %s%s%s" % (path, dom.name, extra, suffix))
        if bell:
            out(bell)
    if failed:
        out("retry: orch-notify send --dir %s --token <yours> --about %s%s --to %s" % (
            shlex.quote(own_dir), shlex.quote(about), " --root %s" % shlex.quote(root_arg) if root_arg else "",
            " ".join(shlex.quote(f) for f in failed)))
        return EXIT_FAILED
    return EXIT_SKIPPED if skipped else EXIT_OK


def _state_word(dom):
    if dom.unreadable:
        return "unreadable"
    return dom.state or "none"


def match(own_dir, words, root_arg, env, out, now=None):
    """Print the efforts ranked by how well their scope files match `words`, then the `send` line to confirm.
    Writes nothing."""
    now = time.time() if now is None else now
    root = resolve_root(root_arg, env)
    own_dir = _own_dir(own_dir)
    domains = questioncount.scan(root)
    out("root: %s, %d efforts found" % (root, len(domains)))
    out("the rows below are other efforts' private data: do not paste them into a tracked file, a PR or a dispatch")
    own = find_own(domains, own_dir)
    rows = []
    for dom in domains:
        if dom is own:
            continue
        state = _state_word(dom)
        try:
            s = scope.read(dom.path)
        except scope.ScopeError as exc:
            rows.append((0, dom, "%d %s %s scope unreadable: %s" % (0, dom.name, state, _why(exc))))
            continue
        if s is None:
            rows.append((0, dom, "0 %s %s no scope file" % (dom.name, state)))
            continue
        total, matched = scope.score(s, words)
        age = questioncount.format_age(now - s.mtime) if s.mtime else "?"
        rows.append((total, dom, "%d %s %s %s (scope %s) matched: %s" % (
            total, dom.name, state, s.now[:MATCH_NOW_CHARS], age, " ".join(matched) or "none")))
    rows.sort(key=lambda r: (-r[0], r[1].name))
    for _, _, line in rows:
        out(line)
    open_rows = [r for r in rows if r[1].state != "closed"]
    top = open_rows[0][0] if open_rows else 0  # a closed effort's score never sets the bar for the open ones
    picks = [d.name for total, d, _ in open_rows if total > 0 and total * 2 >= top]
    if picks:
        out("orch-notify send --dir %s --token <yours> --about <file> --to %s" % (
            shlex.quote(own_dir), " ".join(shlex.quote(x) for x in picks)))
    else:
        out("no effort scored above 0: nothing to confirm")
    return EXIT_OK


def scope_check(own_dir, out):
    """`OK` plus warnings (exit 0), `no scope file` (exit 0), or the ScopeError (exit 2)."""
    own_dir = _own_dir(own_dir)
    try:
        s = scope.read(own_dir)
    except scope.ScopeError as exc:
        out("scope unreadable: %s" % _why(exc))
        return EXIT_BAD
    if s is None:
        out("no scope file: %s" % os.path.join(own_dir, scope.SCOPE_FILE))
        return EXIT_OK
    out("OK")
    for w in s.warnings:
        out("warning: %s" % w)
    return EXIT_OK


def scope_write(own_dir, out):
    """Create the scope file from the template and print its path (exit 0). A file already there is bad input (exit 2,
    the code `scope` documents for it), so a filled-in scope is never overwritten."""
    own_dir = _own_dir(own_dir)
    try:
        out(scope.write_template(own_dir))
    except scope.ScopeError as exc:
        raise address.BadInput(_why(exc))
    return EXIT_OK
