#!/usr/bin/env python3
"""Print every Python file the repo ships, one path per line, relative to the root: the one owner of that file set.

Usage: tools/pyfiles.py [--root DIR]
Exit: 0 and the list; 1 when git cannot list the tree (never an empty list in its place); 2 on bad use.

The set (a tracked symlink is not in it: it is the file it points to) is every tracked `*.py` under `plugins/` and `tools/`, plus every tracked file under `plugins/*/bin/` whose first
line is a python shebang (the bin scripts have no extension, so a `*.py` glob would skip them). `tools/lint.sh` and
`plugins/orchestrator/tests/test_stdlib_only.py` both read this list; neither holds a second copy of the rule.
"""
import os
import re
import subprocess
import sys

SHEBANG = re.compile(rb"^#!.*python")
BIN = re.compile(r"^plugins/[^/]+/bin/[^/]+$")


def tracked(root):
    p = subprocess.run(["git", "-C", root, "ls-files", "-s", "-z", "--", "plugins", "tools"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("git ls-files failed in %s: %s" % (root, p.stderr.decode("utf-8", "replace").strip()))
    files = []
    for entry in p.stdout.decode("utf-8").split("\0"):
        meta, _tab, rel = entry.partition("\t")
        # a tracked symlink (an `orc-*` alias beside its `orch-*` bin) is the same file as its target, listed once
        if rel and not meta.startswith("120000") and os.path.lexists(os.path.join(root, rel)):
            files.append(rel)  # an entry deleted in the worktree but still in the index has no file to lint
    return sorted(files)


def is_python(root, rel):
    if rel.endswith(".py"):
        return True
    if not BIN.match(rel):
        return False
    try:
        with open(os.path.join(root, rel), "rb") as fh:
            return bool(SHEBANG.match(fh.readline()))
    except OSError:
        return False


def python_files(root):
    return [rel for rel in tracked(root) if is_python(root, rel)]


def main(argv):
    root = "."
    if argv and argv[0] == "--root" and len(argv) == 2:
        root = argv[1]
    elif argv:
        print("usage: pyfiles.py [--root DIR]", file=sys.stderr)
        return 2
    try:
        files = python_files(root)
    except (RuntimeError, OSError) as err:
        print("pyfiles: %s" % err, file=sys.stderr)
        return 1
    for rel in files:
        print(rel)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
