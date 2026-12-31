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
# The seat mark, as the character itself or as any escape of its code point (U+1F4AC).
SEAT_MARK_LITERAL = re.compile("\U0001F4AC|" + r"\\U0001F4AC|\\N\{SPEECH BALLOON\}|\\xf0\\x9f\\x92\\xac|0x1F4AC|128172",
                               re.IGNORECASE)
# The waiting sign's code point, as the character or an escape of it.
SIGN_LITERAL = re.compile("\u26a0|" + r"\\u26A0|\\N\{WARNING SIGN\}|\\xe2\\x9a\\xa0|0x26A0|\b9888\b",
                          re.IGNORECASE)


def scan(root, pattern=LEGACY_LITERAL):
    """The files under `root` (lib, bin, hooks) other than `orcname.py` that spell `pattern` (the legacy name as
    code, or the seat mark). Sources only: a compiled `orcname` in `__pycache__` holds the glyph by design."""
    hits = []
    for sub in ("lib", "bin", "hooks"):
        for dirpath, dirs, files in os.walk(os.path.join(root, sub)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in sorted(files):
                if fn == "orcname.py":
                    continue
                path = os.path.join(dirpath, fn)
                with open(path, encoding="utf-8", errors="replace") as fh:
                    if pattern.search(fh.read()):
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

    def test_the_seat_mark_is_not_dropped(self):
        self.assertEqual(orcname.SEAT_MARK, "\U0001F4AC ")
        self.assertNotEqual(orcname.SEAT_MARK, orcname.MARK)
        for name in (orcname.SEAT_MARK + "[orc] dom", orcname.SEAT_MARK + "? [orc] dom",
                     "? " + orcname.SEAT_MARK + "[orc] dom"):
            self.assertIsNone(orcname.parse(name), name)  # a seat mark on an orchestrator row is a name fault
        # The legacy form takes any remainder, so the mark stays in it and the domain no longer matches.
        self.assertEqual(orcname.parse(orcname.SEAT_MARK + "dom-orchestrator"), (orcname.SEAT_MARK + "dom", "legacy"))

    def test_names_round_trip(self):
        self.assertEqual(orcname.workspace_name("a-b"), "[orc] a-b")
        self.assertEqual(orcname.legacy_name("a-b"), "a-b-orchestrator")
        self.assertEqual(orcname.parse(orcname.workspace_name("a-b")), ("a-b", "label"))
        self.assertEqual(orcname.parse(orcname.legacy_name("a-b")), ("a-b", "legacy"))


class SignTests(unittest.TestCase):
    def test_both_forms_of_the_sign_are_dropped_after_the_question_mark(self):
        for sign in orcname.SIGNS:
            self.assertEqual(orcname.parse(sign + "[orc] dom"), ("dom", "label"), sign)
            self.assertEqual(orcname.parse("? " + sign + "[orc] dom"), ("dom", "label"), sign)
            self.assertEqual(orcname.parse("? " + sign + "dom-orchestrator"), ("dom", "legacy"), sign)
        self.assertIsNone(orcname.parse(orcname.SIGN + orcname.SIGN + "[orc] dom"))  # one only
        self.assertIsNone(orcname.parse(orcname.SIGN + "slice"))

    def test_the_sign_goes_directly_before_the_bare_name(self):
        for name, signed in (("slice", orcname.SIGN + "slice"),
                             (orcname.SEAT_MARK + "slice", orcname.SEAT_MARK + orcname.SIGN + "slice"),
                             ("? [orc] dom", "? " + orcname.SIGN + "[orc] dom")):
            self.assertEqual(orcname.with_sign(name), signed)
            self.assertEqual(orcname.with_sign(signed), signed)
            self.assertEqual(orcname.without_sign(signed), name)

    def test_every_byte_form_and_place_is_stripped(self):
        for old, new in zip(orcname.SIGNS, reversed(orcname.SIGNS)):
            self.assertEqual(orcname.without_sign(old + orcname.MARK + orcname.SEAT_MARK + new + "slice"),
                             "? " + orcname.SEAT_MARK + "slice")
            self.assertTrue(orcname.has_sign(orcname.SEAT_MARK + old + "slice"))
        self.assertFalse(orcname.has_sign("slice " + orcname.SIGN))  # only the front is a mark

    def test_the_sign_is_spelled_in_orcname_only(self):
        self.assertEqual(scan(PARADEV, SIGN_LITERAL), [])

    def test_the_sign_scan_fails_on_a_planted_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "lib"))
            for body in ('x = "\u26a0 "\n', "x = '\\u26a0'\n", "x = b'\\xe2\\x9a\\xa0 '\n", "x = chr(9888)\n",
                         "x = chr(0x26A0)\n", "x = '\\N{WARNING SIGN}'\n"):
                with open(os.path.join(tmp, "lib", "planted.py"), "w", encoding="utf-8") as fh:
                    fh.write(body)
                self.assertEqual(len(scan(tmp, SIGN_LITERAL)), 1, ascii(body))

    def test_orcname_itself_is_seen_by_the_sign_pattern(self):  # control
        with open(os.path.join(PARADEV, "lib", "orcname.py"), encoding="utf-8") as fh:
            self.assertIsNotNone(SIGN_LITERAL.search(fh.read()))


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


class OneSeatMarkTests(unittest.TestCase):
    def test_the_seat_mark_is_spelled_only_in_orcname(self):
        self.assertEqual(scan(PARADEV, SEAT_MARK_LITERAL), [])

    def test_orcname_itself_is_seen_by_the_pattern(self):  # control: the pattern finds the one real spelling
        with open(os.path.join(PARADEV, "lib", "orcname.py"), encoding="utf-8") as fh:
            self.assertIsNotNone(SEAT_MARK_LITERAL.search(fh.read()))

    def test_the_scan_fails_on_a_planted_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "hooks"))
            for body in ('M = "\\U0001F4AC "\n', 'M = "\U0001F4AC "\n', 'M = "\\N{SPEECH BALLOON} "\n',
                         "M = chr(0x1F4AC)\n", "M = b'\\xf0\\x9f\\x92\\xac '\n"):
                with open(os.path.join(tmp, "hooks", "planted.py"), "w", encoding="utf-8") as fh:
                    fh.write(body)
                self.assertEqual(len(scan(tmp, SEAT_MARK_LITERAL)), 1, body)


if __name__ == "__main__":
    unittest.main()
