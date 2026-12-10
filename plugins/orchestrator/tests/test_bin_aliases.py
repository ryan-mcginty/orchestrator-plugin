"""Every `bin/orch-X` has a `bin/orc-X` alias: a tracked symlink (mode 120000) to the `orch-X` beside it, and nothing else
lives in a `bin/` folder.

`check_aliases` is pure: it reads rows `(mode, path, target)` (the `git ls-files -s` mode and path, and the link's
target or None), so the planted violations below are data rows, not a git index.
"""
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
LINK = "120000"


def check_aliases(rows):
    """One message per problem found in `rows`."""
    problems = []
    by_dir = {}
    for mode, path, target in rows:
        folder, name = os.path.split(path)
        by_dir.setdefault(folder, {})[name] = (mode, target)
    for folder, names in sorted(by_dir.items()):
        for name, (mode, target) in sorted(names.items()):
            where = "%s/%s" % (folder, name)
            if name.startswith("orch-"):
                if "orc-" + name[len("orch-"):] not in names:
                    problems.append("%s has no orc- alias beside it" % where)
            elif name.startswith("orc-"):
                want = "orch-" + name[len("orc-"):]
                if mode != LINK:
                    problems.append("%s is not a symlink (mode %s)" % (where, mode))
                elif target != want:
                    problems.append("%s points to %r, not %r" % (where, target, want))
                elif want not in names:
                    problems.append("%s points to %s, which is not in the folder" % (where, want))
            else:
                problems.append("%s is named neither orch-* nor orc-*" % where)
    return problems


def tracked_rows(repo=REPO):
    out = subprocess.run(["git", "ls-files", "-s", "plugins/*/bin/*"], cwd=repo, stdout=subprocess.PIPE,
                         universal_newlines=True, check=True).stdout
    rows = []
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        mode = meta.split()[0]
        rows.append((mode, path, os.readlink(os.path.join(repo, path)) if mode == LINK else None))
    return rows


class CheckAliasesTests(unittest.TestCase):
    CLEAN = [("100755", "plugins/p/bin/orch-foo", None), (LINK, "plugins/p/bin/orc-foo", "orch-foo")]

    def test_a_clean_pair_has_no_problem(self):
        self.assertEqual(check_aliases(self.CLEAN), [])

    def test_a_missing_alias_is_reported(self):
        self.assertEqual(len(check_aliases(self.CLEAN[:1])), 1)

    def test_a_regular_file_alias_is_reported(self):
        rows = [self.CLEAN[0], ("100755", "plugins/p/bin/orc-foo", None)]
        self.assertEqual(len(check_aliases(rows)), 1)

    def test_a_link_to_the_wrong_target_is_reported(self):
        rows = [self.CLEAN[0], (LINK, "plugins/p/bin/orc-foo", "orch-bar")]
        self.assertEqual(len(check_aliases(rows)), 1)
        rows = [self.CLEAN[0], (LINK, "plugins/p/bin/orc-foo", "../bin/orch-foo")]  # exactly the sibling name
        self.assertEqual(len(check_aliases(rows)), 1)

    def test_an_alias_with_no_main_name_is_reported(self):
        self.assertEqual(len(check_aliases([(LINK, "plugins/p/bin/orc-foo", "orch-foo")])), 1)

    def test_a_stray_bin_file_is_reported(self):
        rows = self.CLEAN + [("100755", "plugins/p/bin/foo", None)]
        self.assertEqual(len(check_aliases(rows)), 1)

    def test_each_folder_is_checked_on_its_own(self):
        rows = self.CLEAN + [("100755", "plugins/q/bin/orch-foo", None)]  # q has the main name but no alias
        self.assertEqual(len(check_aliases(rows)), 1)


class TrackedTreeTests(unittest.TestCase):
    def test_every_tracked_bin_has_its_alias(self):
        self.assertEqual(check_aliases(tracked_rows()), [])

    def test_the_tracked_set_is_not_empty(self):  # control: the check above reads real rows
        rows = tracked_rows()
        mains = [r for r in rows if os.path.basename(r[1]).startswith("orch-")]
        links = [r for r in rows if r[0] == LINK]
        self.assertTrue(mains)
        self.assertEqual(len(links), len(mains))


class AliasRunTests(unittest.TestCase):
    """An alias runs and says what the main name says (`prog=` stays `orch-*`)."""

    def run_bin(self, plugin, name, *argv):
        path = os.path.join(REPO, "plugins", plugin, "bin", name)
        return subprocess.run([path] + list(argv), capture_output=True, text=True, cwd=REPO)

    def test_orc_prereqs_help_matches_orch_prereqs(self):
        a, b = self.run_bin("orchestrator", "orc-prereqs", "--help"), self.run_bin("orchestrator", "orch-prereqs", "--help")
        self.assertEqual((a.returncode, a.stdout, a.stderr), (b.returncode, b.stdout, b.stderr))
        self.assertIn("orch-prereqs", a.stdout + a.stderr)

    def test_orc_questions_count_matches_orch_questions_count(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.run_bin("orchestrator", "orc-questions", "count", "--dir", d)
            b = self.run_bin("orchestrator", "orch-questions", "count", "--dir", d)
        self.assertEqual((a.returncode, a.stdout, a.stderr), (b.returncode, b.stdout, b.stderr))


if __name__ == "__main__":
    unittest.main()
