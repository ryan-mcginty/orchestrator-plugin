"""Every `bin/orch-X` has a `bin/orc-X` alias: a tracked symlink (mode 120000) to the `orch-X` beside it, and nothing else
lives in a `bin/` folder.

`check_aliases` is pure: it reads rows `(mode, path, target)` (the `git ls-files -s` mode and path, and the link's
target or None), so the planted violations below are data rows, not a git index.
"""
import os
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
    import subprocess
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


if __name__ == "__main__":
    unittest.main()
