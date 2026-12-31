"""Reading a permission dialog off a terminal screen, and what of it a question may quote.

A dialog is read only when it is all there: a `─` rule, the title row under it, two `╌` rows and a `Do you want to
...?` row. Anything else (a form, a dialog taller than the screen, one of another shape) is not read, and nothing of it
is quoted. A `Bash command` quotes the rows between the `╌` rows; any other dialog quotes the rows under its title up
to the first `╌` (its path), since what stands between is file content. Text that may hold a credential is not quoted.
The quote is what was drawn, never the exact command: a `⏎` at a row break may be a wrap.
"""
import re

from shown import shown

QUOTE_MAX = 500
UNREAD = "a dialog that could not be read whole; look in the pane"
CREDENTIAL_NOTE = "it may hold a credential; look in the pane"
HINT = "ctrl+x r to report unwanted prompt"
TOP_RULE = re.compile("^\u2500{10,}\\s*$")
DASH_RULE = re.compile("^\u254c{10,}\\s*$")
QUESTION = re.compile(r"^\s*Do you want to .*\?\s*$")
N_OF_M = re.compile(r"\s*\b(\d+ of \d+)$")
CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f]")
# A list: it can miss a form nobody named.
CREDENTIAL = re.compile(
    r"(?i:token|secret|pass|pwd=|api[ _-]?key|authorization|bearer|credential|cookie|x-auth"
    r"|(?<![\w-])-u ?[^\s:]+:\S)"
    r"|gh[a-z]_|github_pat_|sk-|xox|AKIA|-----BEGIN|://[^/\s:@]+:[^/\s@]+@")
# `-p<password>` is a password only to these clients; elsewhere it is an ordinary flag (`mkdir -p`, `find -print`).
DB_CLIENT = re.compile(r"(?i)\b(?:mysql|mariadb|mongo)")
ATTACHED_P = re.compile(r"(?<![\w-])-p\S")


class Dialog(object):
    def __init__(self, title, of, rows, command):
        self.title, self.of, self.rows, self.command = title, of, rows, command


def _last(lines, pattern, before):
    for i in range(before - 1, -1, -1):
        if pattern.match(lines[i]):
            return i
    return None


def _strip_gutter(row):
    if row == " \u2502":
        return ""
    if row.startswith(" \u2502 "):
        return row[3:]
    return row[1:] if row.startswith(" ") else row


def holds_credential(text):
    return bool(CREDENTIAL.search(text) or (DB_CLIENT.search(text) and ATTACHED_P.search(text)))


def read(text):
    """The `Dialog` on the screen `text`, or None when it cannot be read whole."""
    lines = [line.rstrip() for line in text.split("\n")]
    question = _last(lines, QUESTION, len(lines))
    if question is None:
        return None
    rule = _last(lines, TOP_RULE, question)
    if rule is None:
        return None
    dashes = [i for i in range(rule + 1, question) if DASH_RULE.match(lines[i])]
    if len(dashes) != 2 or dashes[0] < rule + 2:
        return None
    title = " ".join(lines[rule + 1].split()).replace(HINT, "").strip()
    of = None
    found = N_OF_M.search(title)
    if found:
        of, title = found.group(1), title[:found.start()].strip()
    if not title:
        return None
    command = title == "Bash command" or title.startswith("Bash command \u00b7 from ")
    if command:
        rows = [_strip_gutter(row) for row in lines[dashes[0] + 1:dashes[1]]]
    else:
        rows = [row.strip() for row in lines[rule + 2:dashes[0]] if row.strip()]
    return Dialog(title, of, [CONTROL.sub("", row) for row in rows], command)


def context(dialog):
    """The question's context. It starts with fixed words, so it can never start with `!`, which `/orch-questions`
    would print as a command for the human to type: that would approve the prompt by another road."""
    if dialog is None:
        return "at a prompt: " + UNREAD
    title = "`%s`" % shown(dialog.title)
    if holds_credential("".join(dialog.rows)):
        return "at a prompt: %s; %s" % (title, CREDENTIAL_NOTE)
    text = " \u23ce ".join(dialog.rows)
    cut = ""
    if len(text) > QUOTE_MAX:
        cut, text = " [cut, %d more]" % (len(text) - QUOTE_MAX), text[:QUOTE_MAX]
    out = "at a prompt: %s: `%s`%s (as drawn; \u23ce can be a wrap)" % (title, shown(text), cut)
    if dialog.of:
        out += " (read as %s when asked)" % dialog.of
    return out
