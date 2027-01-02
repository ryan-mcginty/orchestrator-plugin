"""The row formats `orch-inbox list`, `orch-questions list` and `orch-boot` share, so a row is written in one place,
the one standalone `->` line `orch-boot` prints for the workspace backend's own-workspace step, and `orch-boot`'s
other lines (`previous:`, the records folder's mode)."""
import calendar
import datetime
import os
import re
import shlex

from orchlib import config, pluginskills, pointer, private, questioncount, questions

# The backend adapter skill whose § Boot holds the own-workspace step. `orch-prereqs` names the same plugin; it tests
# the plugin only, and this lookup needs the skill too.
BACKEND_SKILL = ("orchestrator-paradev", "paradev-adapter")
BACKEND_STEP = ("-> run the workspace backend's own-workspace step now, before any dispatch: paradev-adapter § Boot: "
                "your own workspace")
BACKEND_STEP_UNKNOWN = ("-> the plugin lookup is unreadable: if a workspace backend preset is installed, run its "
                        "own-workspace boot step now (its adapter skill's § Boot), before any dispatch")


def backend_step_line(env):
    """The standalone `->` line for the backend's own-workspace step, or None. Named when the adapter skill is installed
    at user scope; None when the install list reads and the skill is not in it (a `--plugin-dir` or a project-scope
    install reads absent); the generic line when the list cannot be read or the lookup raises."""
    try:
        if not pluginskills.installs_readable(env):
            return BACKEND_STEP_UNKNOWN
        return BACKEND_STEP if BACKEND_SKILL in pluginskills.installed_skills(env) else None
    except Exception:  # a lookup that cannot answer must not stop a boot after `online`
        return BACKEND_STEP_UNKNOWN


STALE_NAME = ("-> the name may be the pre-clear one (ListAgents can lag a /clear): re-read ListAgents' first line at "
              "your next boundary and, if it changed, run `orch-inbox address rename --token <token> --name <name> "
              "--ref <ref> --session %s`")


def stale_name_line(before, name, ref, session):
    """The `->` line telling a new holder that the name it booted with may be the pre-clear one, or None. It applies
    when the previous holder is online under the same name and ref but another session id: a cleared session whose
    ListAgents still showed the old name looks exactly so."""
    if not (before and session and before.get("session") and before["session"] != session):
        return None
    if before.get("state") != "online" or before["name"] != name or (before.get("ref") or None) != (ref or None):
        return None
    return STALE_NAME % session


# Fixed text: the session acts on this line, so the other folders' names stay on the rows above it.
OTHER_FOLDER = ("WARNING another records folder names this session (the other-folder rows above): at most one "
                "folder drives the ? mark, the footer's here-part and the form (the one whose address was set last; "
                "a tie, or a missing since, drives none); tell your partner, and run one session per records folder or close the effort "
                "that is over")

# The refusal's fixed lines, one per state, under their own lead, never `refused:`, which is the moved-epoch line's
# word. The session acts on them, so they hold no name or path another effort chose: the data rows above them do.
ONE_EFFORT = {
    "online": ("one session, one effort: this session already runs the effort in the other-folder row(s) above with "
               "state=online; nothing was written. Start this effort in a session of its own. If the other one is over, "
               "close it out first, on your partner's word (orchestrator skill, references/effort-lifecycle.md; boot it again in this session "
               "if its token is gone). Never go online by hand over this. Tell your partner"),
    "reseating": ("one session, one effort: this session handed over the effort in the other-folder row(s) above with "
                  "state=reseating and that hand-over is still in flight; nothing was written. Act on nothing there "
                  "and tell your partner"),
}


def other_folder_row(name, state, open_count):
    """Another effort's folder as a data row, its name quoted: what a fixed line points at."""
    return "other-folder: %s state=%s open=%d" % (pointer.quoted(name), state, open_count)


def stem(name):
    """A session name without its last `-<hex>` suffix."""
    return re.sub(r"-[0-9a-fA-F]+$", "", name or "")


def previous_lines(before, name, ref=None, session=None):
    """`orch-boot`'s `previous:` line for the address it replaced, and the warnings under it."""
    if before is None:
        return ["previous: none (no address file)"]
    who = before["name"] + (" [%s]" % before["ref"] if before.get("ref") else "")
    line = "previous: %s%s state=%s since=%s" % (
        who, " session=%s" % before["session"] if before.get("session") else "", before["state"] or "unknown",
        before.get("since") or "?")
    out = [line]
    if before["state"] == "online":
        out.append("WARNING the address was online: if this is not a restart or a cleared session of that "
                   "orchestrator, tell your partner now, two orchestrators may be acting")
        if stem(before["name"]) != stem(name):
            out.append("WARNING the previous holder's name has a different stem (%s vs %s): this may be the wrong "
                       "records folder; tell your partner before acting" % (stem(before["name"]), stem(name)))
    hint = stale_name_line(before, name, ref, session)
    if hint:
        out.append(hint)
    return out


def tighten_lines(records, env):
    """Make the records folder owner-only, and the records root when the folder sits directly in it; one line per
    folder whose mode changed, or that could not be checked. A root that looks shared on purpose (`private.looks_shared`)
    keeps its mode, since a group or a sync job may read it: one line says so and names the command for the partner,
    never for the booting session, which acts on what a boot prints. The records folder itself is always tightened. Only a folder under the records root is touched: one
    elsewhere may be shared or synced on purpose. A root that is `/`, `$HOME`, the config dir or a folder above one is no
    root here (`config.allow_roots`): any project may lie below it, so nothing is touched, and one line says so when
    other users can enter the folder. Files a session writes with its own tools take the umask's mode (0644); a 0700
    folder keeps them from other users without rewriting each one."""
    root = questioncount.records_root(env)
    real = os.path.realpath(records)
    if root is None or real == root or not config.resolved_inside(real, root):
        return []
    if not config.allow_roots((root,), env):
        try:
            if not private.open_to_others(os.stat(real)):
                return []
        except OSError as exc:
            return ["-> could not read the mode of %s: %s" % (real, exc.strerror or exc.__class__.__name__)]
        return ["-> %s keeps its mode, which lets other users in: the records root (%s) is too broad for orch-boot to "
                "change folders below it; tell your partner, who can run chmod 700 on that folder" % (real, root)]
    folders = [real] + ([root] if os.path.dirname(real) == root else [])
    out = []
    for folder in folders:
        try:
            changed = private.tighten_own_dir(folder, keep_shared=folder == root)
            if changed == private.KEPT:
                out.append("-> %s keeps its mode, which lets other users in: it looks shared on purpose (setgid or "
                           "group-writable). Leave it as it is and tell your partner, who can run chmod 700 %s if it is "
                           "not shared" % (folder, shlex.quote(folder)))
            elif changed:
                out.append("records: %s made owner-only (0700)" % folder)
        except OSError as exc:
            out.append("-> could not make %s owner-only: %s" % (folder, exc.strerror or exc.__class__.__name__))
    return out


def _same_folder(a, b):
    """True when `a` and `b` are the one directory (a symlink or a case-variant spelling of it included)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def other_folders(records, session, env):
    """The records folders under the records root, other than `records`, whose address names `session`, as
    `questioncount.Domain`s. Every readable folder naming the session matches, whatever its state, as in `_pick_here`;
    a closed address keeps no session id, so it never does. `records` itself (by identity, so a re-boot after `/clear`
    or `--resume` never matches) is skipped. Empty with no session or no records root. An unreadable folder (address
    or `questions/open`) is skipped on purpose, as `_pick_here`'s callers skip it: it never drives a mark either."""
    if not isinstance(session, str) or not session:
        return []
    root = questioncount.records_root(env)
    if root is None:
        return []
    found = []
    # a symlink alias sorts after the real folder, so a line names the folder a partner can close
    for domain in sorted(questioncount.scan(root), key=lambda d: (os.path.islink(d.path), d.name)):
        if domain.unreadable or domain.session != session or _same_folder(domain.path, records):
            continue
        if any(_same_folder(domain.path, other.path) for other in found):  # two names for one folder: say it once
            continue
        found.append(domain)
    return found


def refusal_lines(records, before, session, reopen, env):
    """`orch-boot`'s refusal: a row per other effort that is `online` or `reseating` in `session`, then one fixed line
    per state among them; empty when the boot may go on. A folder whose address already names `session` is never
    refused, so a session that holds two can boot either again and close one. A closed folder booted without `reopen`
    is left to say that it is closed."""
    if before is not None and (before.get("session") == session or (before["state"] == "closed" and not reopen)):
        return []
    found = [d for d in other_folders(records, session, env) if d.state in ONE_EFFORT]
    states = {d.state for d in found}
    rows = [other_folder_row(d.name, d.state, len(d.open_names)) for d in found]
    return rows + [line for state, line in ONE_EFFORT.items() if state in states]


def other_folder_lines(records, session, env):
    """One `other-folder:` row per folder of `other_folders`, then one fixed `WARNING` line: only one folder drives the
    question mark, the footer's here-part and the form (`questioncount._pick_here`), so a second folder naming the same
    session is silently ignored."""
    lines = [other_folder_row(d.name, d.state or "unknown", len(d.open_names))
             for d in other_folders(records, session, env)]
    return lines + [OTHER_FOLDER] if lines else []


def inbox_row(kind, path, epoch):
    """One `orch-inbox list` row."""
    return "%s %s epoch=%d" % (kind, path, epoch) if epoch is not None else "%s %s" % (kind, path)


def _age(row, now):
    created = row.get("created")
    try:
        stamp = calendar.timegm(datetime.datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").timetuple())
    except (TypeError, ValueError):
        return "?"
    return questioncount.format_age(now - stamp)


def _header(row):
    return (row.get("question") or {}).get("header", "?")


def question_rows(records, now):
    """The `orch-questions list` rows in print order: (kind, [lines], folder). `kind` is `orphan-withdrawn`,
    `answered`, `open` or `unreadable` (a file this tool cannot read, in any folder); `folder` is the folder the row
    was read from, which an `unreadable` row's totals count under. An open row's second line is its context, when it
    has one."""
    out = []
    for row in questions.list_orphaned(records):
        if row.get("unreadable"):
            out.append(("unreadable", ["unreadable %s" % row["path"]], "orphan-withdrawn"))
            continue
        withdrawn = row.get("withdrawn") or {}
        out.append(("orphan-withdrawn", ["orphan-withdrawn %s %s %s" % (
            row["path"], _header(row), withdrawn.get("reason", "?"))], "orphan-withdrawn"))
    for row in questions.list_answered(records):
        if row.get("unreadable"):
            out.append(("unreadable", ["unreadable %s" % row["path"]], "answered"))
            continue
        answer = row.get("answer") or {}
        # A pick list answered with no pick may carry typed text only: show it, or a request to clarify reads as none.
        notes = " + %s" % answer["notes"] if answer.get("choices") == [] and answer.get("notes") else ""
        out.append(("answered", ["answered %s %s %s%s" % (row["path"], _header(row), answer.get("choice", "?"), notes)],
                    "answered"))
    for row in questions.list_open(records):
        if row.get("unreadable"):
            out.append(("unreadable", ["unreadable %s" % row["path"]], "open"))
            continue
        lines = ["open %s %s %s%s" % (row["path"], _header(row), _age(row, now),
                                      " blocking" if row.get("blocking") else "")]
        if row.get("context"):
            lines.append("  context: %s" % row["context"])
        out.append(("open", lines, "open"))
    return out
