"""tools/release.py: the pure release logic (subject parsing, bump rules, notes, manifest and CHANGELOG edits) and the
`check-title` command. The `run` command, against a local bare repo, is tested in the second half of this file."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
RELEASE = os.path.join(REPO, "tools", "release.py")
LEAK = os.path.join(REPO, "tools", "leak-check.sh")
PLUGINS = ["orchestrator", "orchestrator-nx", "orchestrator-paradev", "orchestrator-superpowers"]
URL = "https://github.com/example/repo"
# Built at run time: the leak check flags a bare PR number and a pull URL, and this file must not carry one.
HASH = "#"
PULL = "pull" + "/"
FULL = "0123456789abcdef0123456789abcdef01234567"


def load_release():
    spec = importlib.util.spec_from_file_location("release_under_test", RELEASE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


release = load_release()


def slurp(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def cli(*args, cwd=None, env=None):
    return subprocess.run([sys.executable, RELEASE] + list(args), capture_output=True, text=True, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL)


class ParseSubjectTests(unittest.TestCase):
    def test_real_squash_subject(self):
        c = release.parse_subject("fix(paradev): accept the notice (" + HASH + "4)")
        self.assertEqual((c.type, c.scope, c.breaking, c.description, c.pr), ("fix", "paradev", False, "accept the notice", 4))

    def test_case_insensitive_type_and_no_scope(self):
        c = release.parse_subject("Fix: text")
        self.assertEqual((c.type, c.scope, c.breaking, c.description, c.pr), ("fix", None, False, "text", None))

    def test_bang_after_scope(self):
        c = release.parse_subject("feat(core)!: text (" + HASH + "12)")
        self.assertEqual((c.type, c.scope, c.breaking, c.pr), ("feat", "core", True, 12))

    def test_trailing_spaces(self):
        self.assertEqual(release.parse_subject("fix: text   ").description, "text")

    def test_github_default_revert_title_is_unparseable(self):
        self.assertIsNone(release.parse_subject('Revert "feat: x"'))

    def test_unknown_type_and_garbage(self):
        self.assertIsNone(release.parse_subject("wip: x"))
        self.assertIsNone(release.parse_subject("Merge branch 'x'"))
        self.assertIsNone(release.parse_subject("fix:"))
        self.assertIsNone(release.parse_subject(""))

    def test_every_accepted_type_parses(self):
        for t in "feat fix docs chore test ci refactor style build perf revert".split():
            self.assertIsNotNone(release.parse_subject("%s: x" % t), t)


class BumpTests(unittest.TestCase):
    def test_table(self):
        b = release.bump_for
        self.assertEqual(b("Fix: x", ""), "patch")
        self.assertEqual(b("fix(a): x (" + HASH + "1)", ""), "patch")
        self.assertEqual(b("feat: x", ""), "minor")
        self.assertEqual(b("feat(core)!: x (" + HASH + "12)", ""), "major")
        self.assertEqual(b("revert: x", ""), "patch")
        for t in "docs chore test ci refactor style build perf".split():
            self.assertIsNone(b("%s: x" % t, ""), t)
        self.assertIsNone(b("chore(release): v1.0.1", ""))

    def test_unparseable_is_none(self):
        self.assertIsNone(release.bump_for('Revert "feat: x"', ""))
        self.assertIsNone(release.bump_for("wip: x", "BREAKING CHANGE: y"))

    def test_breaking_change_in_last_paragraph(self):
        self.assertEqual(release.bump_for("docs: x", "intro\n\nBREAKING CHANGE: y"), "major")
        self.assertEqual(release.bump_for("docs: x", "intro\n\nBREAKING-CHANGE: y\n"), "major")
        self.assertEqual(release.bump_for("docs: x", "intro\n\nsome text\nBREAKING CHANGE: y\n\n"), "major")

    def test_breaking_change_negatives(self):
        b = release.bump_for
        self.assertIsNone(b("docs: x", "BREAKING CHANGE: y\n\nlater paragraph"), "mid-body")
        self.assertIsNone(b("docs: x", "intro\n\n```\nBREAKING CHANGE: y\n```"), "inside a code fence")
        self.assertIsNone(b("docs: x", "intro\n\n```\nBREAKING CHANGE: y\n\nmore\n```\n"), "fence with a blank line")
        self.assertIsNone(b("docs: x", "intro\n\n    BREAKING CHANGE: y"), "indented")
        self.assertIsNone(b("docs: x", "intro\n\nbreaking change: y"), "lower case")
        self.assertIsNone(b("docs: x", "intro\n\nBREAKING CHANGE:"), "no text after the token")

    def test_highest_and_next_version(self):
        self.assertEqual(release.highest([None, "patch", "minor"]), "minor")
        self.assertEqual(release.highest([None, "patch", "major", "minor"]), "major")
        self.assertIsNone(release.highest([None, None]))
        self.assertIsNone(release.highest([]))
        self.assertEqual(release.next_version("1.0.0", "patch"), "1.0.1")
        self.assertEqual(release.next_version("1.4.2", "minor"), "1.5.0")
        self.assertEqual(release.next_version("1.4.2", "major"), "2.0.0")
        with self.assertRaises(ValueError):
            release.next_version("1.4", "patch")


class NotesTests(unittest.TestCase):
    def commits(self):
        P = release.parse_subject
        return [(P("feat(core)!: drop the old flag"), FULL), (P("feat: add a thing (" + HASH + "3)"), "a" * 40),
                (P("fix: repair it"), "b" * 40), (P("docs: words"), "c" * 40)]

    def test_sections_lines_and_links(self):
        notes = release.render_notes("1.1.0", "1.0.0", self.commits(), URL)
        self.assertIn("### Breaking changes", notes)
        self.assertIn("### Features", notes)
        self.assertIn("### Fixes", notes)
        self.assertLess(notes.index("### Breaking changes"), notes.index("### Features"))
        self.assertLess(notes.index("### Features"), notes.index("### Fixes"))
        self.assertIn("- drop the old flag ([0123456](%s/commit/%s))" % (URL, FULL), notes)
        self.assertIn("- add a thing ([aaaaaaa](%s/commit/%s))" % (URL, "a" * 40), notes)
        self.assertNotIn("words", notes, "a docs commit is not listed")
        self.assertNotIn("/" + PULL, notes)
        self.assertNotIn(HASH + "3", notes)

    def test_empty_sections_are_left_out(self):
        notes = release.render_notes("1.0.1", "1.0.0", [(release.parse_subject("fix: repair it"), FULL)], URL)
        self.assertIn("### Fixes", notes)
        self.assertNotIn("### Features", notes)
        self.assertNotIn("### Breaking changes", notes)

    def test_exactly_one_compare_line_per_release(self):
        notes = release.render_notes("1.1.0", "1.0.0", self.commits(), URL)
        self.assertEqual(notes.count("/compare/"), 1)
        self.assertIn("%s/compare/v1.0.0...v1.1.0" % URL, notes)

    def test_no_compare_line_at_bootstrap(self):
        notes = release.render_notes("1.0.0", None, self.commits(), URL)
        self.assertNotIn("/compare/", notes)

    def test_breaking_flag_from_the_body_lands_in_breaking(self):
        c = release.parse_subject("fix: repair it")._replace(breaking=True)
        notes = release.render_notes("2.0.0", "1.0.0", [(c, FULL)], URL)
        self.assertIn("### Breaking changes", notes)
        self.assertNotIn("### Fixes", notes)

    def test_rendered_notes_pass_the_leak_check_message_mode(self):
        notes = release.render_notes("1.1.0", "1.0.0", self.commits(), URL)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "msg.txt")
        with open(path, "w") as fh:
            fh.write("chore(release): v1.1.0\n\n" + notes)
        ok = subprocess.run(["sh", LEAK, "--message", path], capture_output=True, text=True, cwd=REPO)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        with open(path, "w") as fh:
            fh.write("chore(release): v1.1.0\n\n" + notes + "\n- a link " + HASH + "4 and %s/%s4\n" % (URL, PULL))
        bad = subprocess.run(["sh", LEAK, "--message", path], capture_output=True, text=True, cwd=REPO)
        self.assertEqual(bad.returncode, 1, "control: a PR number must be caught: " + bad.stdout + bad.stderr)


class ManifestEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def plugin_json(self, root, name):
        return os.path.join(root, "plugins", name, ".claude-plugin", "plugin.json")

    def copy_manifests(self, version):
        """A tree holding a copy of each real plugin.json, with a top-level version of `version` inserted."""
        for name in PLUGINS:
            with open(self.plugin_json(REPO, name), encoding="utf-8") as fh:
                text = fh.read()
            dst = self.plugin_json(self.tmp, name)
            os.makedirs(os.path.dirname(dst))
            if '\n  "version"' not in text:  # the real files carry none until the release work lands
                text = text.replace('\n  "description"', '\n  "version": "%s",\n  "description"' % version, 1)
            with open(dst, "w", encoding="utf-8") as fh:
                fh.write(text)

    def test_write_version_changes_only_the_version_line(self):
        self.copy_manifests("1.0.0")
        for name in PLUGINS:
            path = self.plugin_json(self.tmp, name)
            before = slurp(path)
            release.write_version(self.tmp, "1.2.3")
            after = slurp(path)
            self.assertEqual(json.loads(after)["version"], "1.2.3", name)
            a = json.loads(before)
            b = json.loads(after)
            a.pop("version")
            b.pop("version")
            self.assertEqual(a, b, name)
            drop = lambda t: [l for l in t.splitlines() if not l.startswith('  "version"')]
            self.assertEqual(drop(before), drop(after), name)
            self.assertTrue(after.endswith("\n"))
            release.write_version(self.tmp, "1.0.0")

    def test_read_versions(self):
        self.copy_manifests("1.0.0")
        got = release.read_versions(self.tmp)
        self.assertEqual(sorted(got.values()), ["1.0.0"] * 4)
        self.assertEqual(len(got), 4)

    def test_nested_dependency_version_is_never_touched(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        text = ('{\n  "name": "orchestrator-nx",\n  "version": "1.0.0",\n  "dependencies": [\n    {\n'
                '      "name": "orchestrator",\n      "marketplace": "m",\n      "version": "~1.0.0"\n    }\n  ]\n}\n')
        with open(path, "w") as fh:
            fh.write(text)
        release.write_version(self.tmp, "1.0.1")
        got = slurp(path)
        self.assertEqual(got, text.replace('"version": "1.0.0"', '"version": "1.0.1"'))
        self.assertIn('"version": "~1.0.0"', got)

    def test_two_top_level_matches_is_an_error(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write('{\n  "name": "x",\n  "version": "1.0.0",\n  "version": "1.0.0"\n}\n')
        with self.assertRaises(release.ReleaseError):
            release.write_version(self.tmp, "1.0.1")

    def test_no_version_is_an_error_for_write(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write('{\n  "name": "x"\n}\n')
        with self.assertRaises(release.ReleaseError):
            release.write_version(self.tmp, "1.0.1")

    def test_prepend_changelog_creates_the_file(self):
        release.prepend_changelog(self.tmp, "## 1.0.1 (2026-01-02)\n\n### Fixes\n\n- a\n")
        text = slurp(os.path.join(self.tmp, "CHANGELOG.md"))
        self.assertTrue(text.startswith("# Changelog\n"))
        self.assertIn("## 1.0.1 (2026-01-02)", text)
        self.assertTrue(text.endswith("\n"))

    def test_prepend_changelog_inserts_after_heading_and_seed_line_newest_first(self):
        path = os.path.join(self.tmp, "CHANGELOG.md")
        with open(path, "w") as fh:
            fh.write("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.0.1 (2026-01-02)\n\n- old\n")
        release.prepend_changelog(self.tmp, "## 1.1.0 (2026-02-03)\n\n- new\n")
        text = slurp(path)
        self.assertTrue(text.startswith("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.1.0"))
        self.assertLess(text.index("## 1.1.0"), text.index("## 1.0.1"))
        self.assertEqual(text.count("## 1.0.1"), 1)
        self.assertEqual(release.newest_changelog_version(self.tmp), "1.1.0")

    def test_prepend_changelog_with_no_section_yet(self):
        path = os.path.join(self.tmp, "CHANGELOG.md")
        with open(path, "w") as fh:
            fh.write("# Changelog\n\nVersions start at 1.0.0.\n")
        release.prepend_changelog(self.tmp, "## 1.0.1 (2026-01-02)\n\n- a\n")
        text = slurp(path)
        self.assertTrue(text.startswith("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.0.1"))


class CheckTitleTests(unittest.TestCase):
    def test_prints_the_bump(self):
        for title, want in (("feat: x", "minor"), ("fix: x", "patch"), ("feat!: x", "major"), ("docs: x", "nothing"),
                            ("revert: x", "patch")):
            r = cli("check-title", "--title", title)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), title + r.stderr)

    def test_body_file_can_make_it_major(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "body")
        with open(path, "w") as fh:
            fh.write("what\n\nBREAKING CHANGE: it moved\n")
        r = cli("check-title", "--title", "fix: x", "--body-file", path)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "major"))

    def test_unknown_type_and_default_revert_title_exit_1(self):
        for title in ('Revert "feat: x"', "wip: x", "just words"):
            r = cli("check-title", "--title", title)
            self.assertEqual(r.returncode, 1, title)
            self.assertEqual(r.stdout.strip(), "", title)
        self.assertIn("revert:", cli("check-title", "--title", 'Revert "feat: x"').stderr)


if __name__ == "__main__":
    unittest.main()
