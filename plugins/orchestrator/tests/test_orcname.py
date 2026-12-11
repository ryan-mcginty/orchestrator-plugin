"""Tests for `orcname` (the orchestrator-paradev plugin's one rule for the orchestrator workspace's name).

The planted-violation pair at the bottom guards the rule itself: a name check written outside `orcname.py` fails the
scan, and a planted file proves the scan can fail.
"""
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PARADEV = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev")
sys.path.insert(0, os.path.join(PARADEV, "lib"))

import orcname

# The legacy suffix spelled as a string literal's end or as a format string: the two ways code builds or tests it.
LEGACY_LITERAL = re.compile(r'''-orchestrator["']|["']%s-orchestrator|["']\[orc\] ''')


def scan(root):
    """The files under `root` (lib, bin, hooks) other than `orcname.py` that spell the legacy name as code."""
    hits = []
    for sub in ("lib", "bin", "hooks"):
        for dirpath, _dirs, files in os.walk(os.path.join(root, sub)):
            for fn in sorted(files):
                if fn == "orcname.py":
                    continue
                path = os.path.join(dirpath, fn)
                with open(path, encoding="utf-8", errors="replace") as fh:
                    if LEGACY_LITERAL.search(fh.read()):
                        hits.append(path)
    return hits


class ParseTests(unittest.TestCase):
    def test_label_and_legacy_forms(self):
        self.assertEqual(orcname.parse("[orc] dom"), ("dom", "label"))
        self.assertEqual(orcname.parse("? [orc] dom"), ("dom", "label"))
        self.assertEqual(orcname.parse("dom-orchestrator"), ("dom", "legacy"))
        self.assertEqual(orcname.parse("? dom-orchestrator"), ("dom", "legacy"))

    def test_the_remainder_is_raw_with_no_kebab_rule(self):
        self.assertEqual(orcname.parse("[orc] my_effort"), ("my_effort", "label"))
        self.assertEqual(orcname.parse("v2.0-orchestrator"), ("v2.0", "legacy"))
        self.assertEqual(orcname.parse("[orc] a b"), ("a b", "label"))

    def test_anything_else_is_none(self):
        for name in ("dom-orc", "[orc]", "[orc] ", "[orc]  dom", "[orc] dom ", "-orchestrator", "? ", "[ORC] dom",
                     "dom-seat", "", "? ? [orc] dom", " [orc] dom", "dom -orchestrator"):
            self.assertIsNone(orcname.parse(name), name)

    def test_names_round_trip(self):
        self.assertEqual(orcname.workspace_name("a-b"), "[orc] a-b")
        self.assertEqual(orcname.legacy_name("a-b"), "a-b-orchestrator")
        self.assertEqual(orcname.parse(orcname.workspace_name("a-b")), ("a-b", "label"))
        self.assertEqual(orcname.parse(orcname.legacy_name("a-b")), ("a-b", "legacy"))


class NoSecondRuleTests(unittest.TestCase):
    def test_no_name_check_outside_orcname(self):
        self.assertEqual(scan(PARADEV), [])

    def test_the_scan_fails_on_a_planted_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "lib"))
            for body in ('x = "%s-orchestrator" % t\n', 'if name.endswith("-orchestrator"):\n    pass\n',
                         "msg = '<tag>-orchestrator'\n", "msg = '[orc] <tag>'\n"):
                with open(os.path.join(tmp, "lib", "planted.py"), "w") as fh:
                    fh.write(body)
                self.assertEqual(len(scan(tmp)), 1, body)


if __name__ == "__main__":
    unittest.main()
