"""Tests for `canonical`, the one rule that maps an `orc-*` command name to its `orch-*` main name. The core and the
Nx plugin each keep a copy (plugins install apart); both are held to the same rows.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-nx", "lib"))

from orchlib import aliases
import aliasname


class CanonicalTests(unittest.TestCase):
    ROWS = (("orc-inbox", "orch-inbox"), ("/p/bin/orc-lane", "/p/bin/orch-lane"), ("orch-inbox", "orch-inbox"),
            ("orchestrator", "orchestrator"), ("xorc-a", "xorc-a"), ("/p/orc-x/orch-y", "/p/orc-x/orch-y"),
            ("orc", "orc"), ("", ""), ("git", "git"), ("orc-nx-lane", "orch-nx-lane"))

    def test_both_copies_map_the_rows(self):
        for module in (aliases, aliasname):
            for word, want in self.ROWS:
                self.assertEqual(module.canonical(word), want, (module.__name__, word))

    def test_the_two_copies_have_the_same_body(self):
        with open(aliases.__file__) as a, open(aliasname.__file__) as b:
            body = lambda fh: fh.read().split("def canonical", 1)[1]
            self.assertEqual(body(a), body(b))


if __name__ == "__main__":
    unittest.main()
