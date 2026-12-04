"""Tests for the scope file (orchlib.scope). Every test works in a temp dir."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import scope  # noqa: E402

GOOD = (
    "# what this effort covers\n"
    "repo: acme/widgets\n"
    "repo: https://example.test/acme/gadgets.git\n"
    "now: release checks\n"
    "wants: findings about the release tooling\n"
    "keywords: widgets, release\n"
    "updated: 2026-12-03\n"
)


class ScopeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def put(self, text):
        with open(os.path.join(self.tmp, scope.SCOPE_FILE), "w", encoding="utf-8") as fh:
            fh.write(text)

    def make(self, **kw):
        s = scope.Scope()
        s.repos = kw.get("repos", [])
        s.now = kw.get("now", "")
        s.wants = kw.get("wants", "")
        s.keywords = kw.get("keywords", [])
        return s


class Read(ScopeCase):
    def test_reads_all_keys(self):
        self.put(GOOD)
        s = scope.read(self.tmp)
        self.assertEqual(s.repos, ["acme/widgets", "https://example.test/acme/gadgets.git"])
        self.assertEqual(s.now, "release checks")
        self.assertEqual(s.wants, "findings about the release tooling")
        self.assertEqual(s.keywords, ["widgets", "release"])
        self.assertEqual(s.updated, "2026-12-03")
        self.assertEqual(s.warnings, [])
        self.assertIsNotNone(s.mtime)

    def test_keywords_split(self):
        self.put("repo: none\nnow: x\nwants: y\nkeywords: a, b\n")
        self.assertEqual(scope.read(self.tmp).keywords, ["a", "b"])

    def test_absent_is_none(self):
        self.assertIsNone(scope.read(self.tmp))

    def test_missing_required_raises(self):
        self.put("repo: a/b\nnow: x\n")
        with self.assertRaises(scope.ScopeError) as cm:
            scope.read(self.tmp)
        self.assertIn("wants", str(cm.exception))

    def test_unknown_key_warns(self):
        self.put(GOOD + "owner: x\n")
        s = scope.read(self.tmp)
        self.assertEqual(len(s.warnings), 1)
        self.assertIn("owner", s.warnings[0])
        self.assertEqual(s.now, "release checks")

    def test_duplicate_single_key_raises(self):
        self.put(GOOD + "now: again\n")
        with self.assertRaises(scope.ScopeError) as cm:
            scope.read(self.tmp)
        self.assertIn("now", str(cm.exception))

    def test_repo_none_allowed(self):
        self.put("repo: none\nnow: x\nwants: y\n")
        s = scope.read(self.tmp)
        self.assertEqual(s.repos, [])

    def test_no_colon_line_raises_naming_the_line(self):
        self.put("repo: a/b\nthis is prose\nnow: x\nwants: y\n")
        with self.assertRaises(scope.ScopeError) as cm:
            scope.read(self.tmp)
        self.assertIn("line 2", str(cm.exception))

    def test_directory_not_utf8_and_oversize_raise_scopeerror(self):
        os.mkdir(os.path.join(self.tmp, scope.SCOPE_FILE))
        with self.assertRaises(scope.ScopeError):
            scope.read(self.tmp)
        os.rmdir(os.path.join(self.tmp, scope.SCOPE_FILE))
        with open(os.path.join(self.tmp, scope.SCOPE_FILE), "wb") as fh:
            fh.write(b"repo: \xff\xfe\n")
        with self.assertRaises(scope.ScopeError):
            scope.read(self.tmp)
        self.put("repo: none\nnow: x\nwants: y\n# " + "z" * scope.MAX_BYTES + "\n")
        with self.assertRaises(scope.ScopeError) as cm:
            scope.read(self.tmp)
        self.assertIn("larger", str(cm.exception))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_is_scopeerror_not_a_hang(self):
        os.mkfifo(os.path.join(self.tmp, scope.SCOPE_FILE))
        with self.assertRaises(scope.ScopeError):
            scope.read(self.tmp)

    def test_template_parses(self):
        text = scope.template("dom")
        self.assertIn("updated:", text)
        self.put(text)
        s = scope.read(self.tmp)
        self.assertIsNotNone(s)

    def test_unfilled_template_warns_and_counts_for_nothing(self):
        self.put(scope.template("dom"))
        s = scope.read(self.tmp)
        self.assertEqual(len(s.warnings), 5, s.warnings)
        self.assertIn("placeholder", s.warnings[0])
        self.assertEqual((s.repos, s.now, s.wants, s.keywords), ([], "", "", []))
        self.assertEqual(scope.score(s, "none repo findings working name"), (0, []))


class Score(ScopeCase):
    def test_spec_example(self):
        s = self.make(keywords=["paradev"], now="release checks")
        self.assertEqual(scope.score(s, "Paradev release xy"), (3, ["paradev", "release"]))

    def test_exact_repo_four(self):
        s = self.make(repos=["acme/widgets"])
        self.assertEqual(scope.score(s, "acme/widgets")[0], 4)
        self.assertEqual(scope.score(s, "widgets")[0], 4)

    def test_remote_url_last_segment(self):
        s = self.make(repos=["https://example.test/acme/gadgets.git"])
        self.assertEqual(scope.score(s, "gadgets")[0], 4)

    def test_keyword_two_even_when_three_chars(self):
        s = self.make(keywords=["nix"])
        self.assertEqual(scope.score(s, "NIX")[0], 2)

    def test_whole_token_four_plus_chars_one(self):
        s = self.make(now="release checks", wants="tooling findings")
        self.assertEqual(scope.score(s, "tooling")[0], 1)
        self.assertEqual(scope.score(s, "check")[0], 0)  # a substring of a token, not a token

    def test_substring_of_repo_one(self):
        s = self.make(repos=["acme/widgets"])
        self.assertEqual(scope.score(s, "widg")[0], 1)
        self.assertEqual(scope.score(s, "wid")[0], 0)  # under 4 characters

    def test_punctuation_attached_to_a_word_is_dropped(self):
        s = self.make(now="notify broke", keywords=["widgets"])
        self.assertEqual(scope.score(s, "(notify) broke. widgets,")[0], 1 + 1 + 2)

    def test_short_words_and_stopwords_score_zero(self):
        s = self.make(now="the theme for the release", wants="for the team")
        self.assertEqual(scope.score(s, "the for and")[0], 0)

    def test_highest_row_wins_per_word_and_words_deduplicate(self):
        s = self.make(repos=["acme/widgets"], keywords=["widgets"], now="widgets")
        self.assertEqual(scope.score(s, "widgets, Widgets widgets"), (4, ["widgets"]))


if __name__ == "__main__":
    unittest.main()
