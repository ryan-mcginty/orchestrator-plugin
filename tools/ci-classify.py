#!/usr/bin/env python3
"""Decide whether a pull request changes only Markdown files that no macOS or acceptance job needs to see.

usage: ci-classify.py RAW_DIFF_FILE BASE_REF DEFAULT_BRANCH EVENT_NAME

RAW_DIFF_FILE holds `git diff --raw -z --no-renames HEAD^1 HEAD` of the tested merge commit. Stdout is exactly one line,
`true` or `false`; the reason and the changed paths (repr-escaped, so a path cannot forge a line) go to stderr. This
script never writes a CI output file: the workflow step maps the word to its own literal output. `true` needs all of:
  - the event is `pull_request` and its base branch is the default branch;
  - the change list is not empty;
  - every path ends in lowercase `.md` and either has no slash or starts with `docs/` (an allow-list: a new location
    takes the full path until it is added here);
  - both sides of every entry are a plain file (mode 100644) or absent (000000): no symlink, gitlink or exec bit.
Anything else, and any input it cannot parse, is `false`. Bad arguments are one line on stderr and exit 2.
Python 3.9, standard library only.
"""
import re
import sys

PLAIN_MODES = ("100644", "000000")
META = re.compile(r"^:(\d{6}) (\d{6}) [0-9a-f]+ [0-9a-f]+ ([A-Z])$")


def parse_raw(data):
    """[(old mode, new mode, status, path)] from `git diff --raw -z --no-renames` bytes; ValueError when malformed."""
    tokens = data.decode("utf-8", "surrogateescape").split("\0")
    # git ends every record with a NUL: a list that does not was cut short
    if tokens.pop() != "":
        raise ValueError("the list is not NUL-terminated")
    # records alternate meta, path; a path may itself start with ":", so the parse is by position
    if len(tokens) % 2:
        raise ValueError("an entry without a path")
    entries = []
    for i in range(0, len(tokens), 2):
        m = META.match(tokens[i])
        if not m or not tokens[i + 1]:
            raise ValueError("unreadable entry %r" % tokens[i])
        entries.append((m.group(1), m.group(2), m.group(3), tokens[i + 1]))
    return entries


def path_qualifies(path):
    return path.endswith(".md") and ("/" not in path or path.startswith("docs/"))


def classify(data, base_ref, default_branch, event):
    """(verdict, reason, paths)"""
    if event != "pull_request":
        return False, "event is %r, not a pull request" % event, []
    if not default_branch or base_ref != default_branch:
        return False, "base %r is not the default branch %r" % (base_ref, default_branch), []
    try:
        entries = parse_raw(data)
    except ValueError as exc:
        return False, "cannot read the change list: %s" % exc, []
    paths = [e[3] for e in entries]
    if not entries:
        return False, "the change list is empty", paths
    for old, new, _status, path in entries:
        if old not in PLAIN_MODES or new not in PLAIN_MODES:
            return False, "%r is not a plain file (modes %s -> %s)" % (path, old, new), paths
        if not path_qualifies(path):
            return False, "%r is not a top-level or docs/ Markdown file" % path, paths
    return True, "every changed path is a top-level or docs/ Markdown file", paths


def main(argv):
    if len(argv) != 4:
        sys.stderr.write("usage: ci-classify.py RAW_DIFF_FILE BASE_REF DEFAULT_BRANCH EVENT_NAME\n")
        return 2
    try:
        with open(argv[0], "rb") as fh:
            data = fh.read()
    except OSError as exc:
        sys.stderr.write("ci-classify.py: cannot read %s: %s\n" % (argv[0], exc.strerror))
        return 2
    verdict, reason, paths = classify(data, argv[1], argv[2], argv[3])
    sys.stderr.write("ci-classify: %s: %s\n" % ("true" if verdict else "false", reason))
    for path in paths:
        sys.stderr.write("ci-classify:   %r\n" % path)
    sys.stdout.write("true\n" if verdict else "false\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
