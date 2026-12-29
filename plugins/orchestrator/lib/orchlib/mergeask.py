"""A merge question and the PR it is about: what is read and stored when it is filed, and what its text must hold so
that a later re-pin to a rebased head changes exactly the commit.

A merge question's options hold the hand-off command, pinned to the head by `--match-head-commit` and to the title and
body by their digests. Every path here that is not a full pass writes nothing.
"""
from __future__ import annotations

import hashlib
import re
import subprocess

from . import address, prwatch, repoid, shellsplit

BadInput = address.BadInput

_VALUE = re.compile(r"([^#]+)#([0-9]{1,9})")
_FLAG = "--match-head-commit"
_PINNED = re.compile(_FLAG + r"(?:[ \t]*=[ \t]*|[ \t]+)?[\"']?([^\s\"'`;|&()]*)")
_HEX = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{7,39}(?![0-9A-Fa-f])")
_OTHER_METHODS = ("--merge", "--rebase", "--auto")
_MESSAGE = ("--subject", "--body")
_VALUE_FLAGS = "AbFtR"  # gh pr merge's short flags that take a value: what follows one in a cluster is that value
_FULL = re.compile(r"[0-9a-f]{40}")


class CannotJudge(Exception):
    """The PR could not be read: nothing is known, so nothing is written and a later run may succeed."""


def digest(text):
    """The git blob id of `text` without its final newlines: what `printf %s "$x" | git hash-object --stdin` prints
    for an `x=$(...)` read, as the hand-off command computes it."""
    data = text.rstrip("\n").encode("utf-8", "surrogatepass")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def parse_target(value):
    """(`<owner>/<repo>` in lower case, number) of `<owner>/<repo>#<n>`."""
    found = _VALUE.fullmatch(value or "")
    if not found or not repoid.valid_owner_repo(found.group(1)) or int(found.group(2)) < 1:
        raise BadInput("--merge takes <owner>/<repo>#<number>")
    return found.group(1).lower(), int(found.group(2))


def _newest(label, row):
    if row is None:
        return "newest %s: none" % label
    return "newest %s: %s by %s at %s" % (label, prwatch.clean(row["id"]), prwatch.clean(row["login"] or "-"),
                                          prwatch.clean(row["at"]))


def capture(value, run=subprocess.run, env=None):
    """(the `merge` field to store, one line naming the newest comment and review) of the PR `value` names."""
    repo, number = parse_target(value)
    try:
        core = prwatch.read_core(repo, number, run, env)
        facts = prwatch.merge_facts(repo, number, run, env)
    except prwatch.ChecksRefused:
        raise CannotJudge("this token cannot read check runs, which a re-pin needs: file without --merge")
    except (prwatch.GhFail, prwatch.ParseFail) as exc:
        raise CannotJudge("cannot read %s#%d: %s" % (repo, number, exc.detail))
    if core["head"] != facts["head"]:
        raise CannotJudge("the head of %s#%d moved between two reads: run again" % (repo, number))
    if core["state"] != "OPEN":
        raise BadInput("%s#%d is not open: ask about an open PR" % (repo, number))
    if facts["draft"]:
        raise BadInput("%s#%d is a draft: mark it ready first, or file without --merge" % (repo, number))
    if (core["head_repo"] or "").lower() != repo:
        raise BadInput("the head of %s#%d is in another repository: file without --merge" % (repo, number))
    comment = facts["comment"]
    merge = {"repo": repo, "pr": number, "head": facts["head"], "base": core["base_ref"],
             "title": digest(facts["title"]), "body": digest(facts["body"]),
             "commented": None if comment is None else comment["at"],
             "reviews": sorted([r["id"], r["state"], r["at"]] for r in facts["reviews"])}
    newest = max(facts["reviews"], key=lambda r: (r["at"], r["id"]), default=None)
    return merge, "merge: %s; %s" % (_newest("comment", comment), _newest("review", newest))


def _pieces(line):
    """(start, end) of each command on one line: split at `;`, `|`, `&` and a backtick outside quotes."""
    quote, begin, i = None, 0, 0
    while i < len(line):
        c = line[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if c in "'\"" and quote in (None, c):
            quote = None if quote else c
        elif quote is None and c in ";|&`":
            yield begin, i
            begin = i + 1
        i += 1
    yield begin, len(line)


def _uncommented(piece):
    """`piece` up to the `#` that starts a comment: one that begins a word outside quotes."""
    scan = shellsplit.QuoteScan(piece)
    for i, c in enumerate(piece):
        if c == "#" and (i == 0 or piece[i - 1] in " \t") and scan.at(i) is None:
            return piece[:i]
    return piece


def _other_method(word):
    """Whether this word of a `gh pr merge` asks for anything but a squash done now."""
    if word.split("=", 1)[0] in _OTHER_METHODS:
        return True
    if not re.match(r"-[A-Za-z]", word):
        return False
    for letter in word[1:]:
        if letter in _VALUE_FLAGS:
            return False
        if letter in "mr":
            return True
    return False


def _command_at(text, pos):
    """The words of the command that holds text[pos], comments dropped; None when it cannot be read as one. It is read
    from the first `gh ` on its line (else from the last backtick before it), so prose before it opens no quote."""
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    line, at = text[start:len(text) if end < 0 else end], pos - start
    gh = re.search(r"(?<![\w.-])gh[ \t]+", line[:at])
    skipped = gh.start() if gh else line.rfind("`", 0, at) + 1
    line, at = line[skipped:], at - skipped
    for begin, stop in _pieces(line):
        if begin <= at < stop:
            return shellsplit.tokens(_uncommented(line[begin:stop]))
    return None


def _pins(words, head):
    return any(w == "%s=%s" % (_FLAG, head) or (w == _FLAG and words[i + 1:i + 2] == [head])
               for i, w in enumerate(words))


def refusal(question, context, merge):
    """Why this question cannot be re-pinned (None when it can): one line that names the fix. It reads the parsed
    strings, never a file's bytes."""
    head = merge["head"]
    if question.get("multiSelect") is True:
        return "a pick list cannot be re-pinned: ask one merge decision, or file without --merge"
    descriptions = [o["description"] for o in question["options"]]
    short = [question["question"], question["header"]] + [o["label"] for o in question["options"]]
    every = short + descriptions + ([context] if context else [])
    for text in every:
        for found in _HEX.finditer(text):
            if head.startswith(found.group(0).lower()):
                return "a short form of the head (%s) is in the question: write the full head" % found.group(0)
        if any(m != head for m in re.findall(head, text, re.IGNORECASE)):
            return "the head is in the question in upper case: write it in lower case"
    if any(head in text for text in short):
        return "the full head is in the question text, header or a label: keep it to the option descriptions"
    pinned = unworded = False
    for text in (t.replace("\\\n", " ") for t in every):
        for found in re.finditer(re.escape(_FLAG), text):
            value = _PINNED.match(text, found.start())
            if value is None or value.group(1) != head:
                if value is not None and _FULL.fullmatch(value.group(1)):
                    return ("%s is followed by something other than the full head of the PR as it is now: the head "
                            "moved since that command was written, so read the PR's readiness again before you ask"
                            % _FLAG)
                return "%s is followed by something other than the full head %s: write that" % (_FLAG, head)
            words = _command_at(text, found.start())
            if words is None:
                return "the command with %s cannot be read as one command: put it on a line of its own" % _FLAG
            if any(_other_method(w) for w in words):
                return "a merge command uses --merge, --rebase or --auto: a re-pin covers a plain --squash only"
            given = {w.split("=", 1)[0] for w in words}
            unworded = unworded or ("merge" in words and not given.issuperset(_MESSAGE))
    for text in (d.replace("\\\n", " ") for d in descriptions):
        for found in re.finditer(re.escape(_FLAG), text):
            words = _command_at(text, found.start())
            pinned = pinned or (words is not None and "--squash" in words and _pins(words, head))
    if not pinned:
        return ("no option description holds `%s %s` with --squash in the same command: put the command in the "
                "option (not in a script on disk), or file without --merge" % (_FLAG, head))
    if unworded:
        return ("a merge command lacks --subject and --body: give both, so the squash takes the message the digests "
                "cover and not the repository's setting")
    for name in ("title", "body"):
        if not any(re.search(r"(?<![0-9a-f])%s(?![0-9a-f])" % merge[name], d) for d in descriptions):
            return ("the options do not hold the %s digest %s in full: if yours differs, the %s changed since you "
                    "read it, so read it again before you ask" % (name, merge[name], name))
    return None
