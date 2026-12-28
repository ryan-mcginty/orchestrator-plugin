"""tools/release.py: the pure release logic (subject parsing, bump rules, notes, manifest and CHANGELOG edits) and the
`check-title` command. The second half runs a release as CI does, against a local bare repo: `release.py prepare` (the
`plan` job), then tools/release_push.py `check`, `commit` and `push` (the `release` job)."""
import base64
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gitfix import GitCase, git

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
RELEASE = os.path.join(REPO, "tools", "release.py")
PUSH = os.path.join(REPO, "tools", "release_push.py")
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
push = sys.modules["release_push"]  # release.py imports it; one module object, so a patch here reaches both


def slurp(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def cli(*args, cwd=None, env=None):
    return subprocess.run([sys.executable, RELEASE] + list(args), capture_output=True, text=True, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL)


def push_cli(*args, cwd=None, env=None):
    """tools/release_push.py as the `release` job starts it."""
    return subprocess.run([sys.executable, "-I", PUSH] + list(args), capture_output=True, text=True, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL)


def outputs(path):
    """{key: value} of a step-output file; {} when the step wrote none."""
    if not os.path.exists(path):
        return {}
    return dict(line.split("=", 1) for line in slurp(path).splitlines())


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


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

    def test_breaking_change_before_trailer_paragraphs(self):
        b = release.bump_for
        trailer = "Co-authored-by: A Person"
        self.assertEqual(b("docs: x", "intro\n\nBREAKING CHANGE: y\n\n" + trailer), "major")
        self.assertEqual(b("docs: x", "intro\n\nBREAKING CHANGE: y\n\n" + trailer + "\n\n" + trailer), "major")
        self.assertIsNone(b("docs: x", "BREAKING CHANGE: y\n\nprose\n\n" + trailer), "prose paragraph stops the walk")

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

    def notes_for(self, subject):
        return release.render_notes("1.0.1", "1.0.0", [(release.parse_subject(subject), FULL)], URL)

    def test_rendering_markup_in_a_subject_is_shown_as_code(self):
        # a subject already on main (edited in the merge dialog) cannot be rewritten: the notes show it as text
        for sub, shown in (("fix: see [docs](https://x.example) now", "`see [docs](https://x.example) now`"),
                           ("fix: <img src=x> gone", "`<img src=x> gone`"),
                           ("fix: bare https://x.example/a", "`bare https://x.example/a`"),
                           ("fix: see _www.x.example_", "`see _www.x.example_`")):
            line = [l for l in self.notes_for(sub).splitlines() if l.startswith("- ")][0]
            self.assertTrue(line.startswith("- " + shown + " ("), line)

    def test_markup_already_inside_a_code_span_is_left_alone(self):
        line = [l for l in self.notes_for("fix: quote `<id>` in the hint").splitlines() if l.startswith("- ")][0]
        self.assertTrue(line.startswith("- quote `<id>` in the hint ("), line)

    def test_a_subject_with_backticks_and_markup_gets_a_longer_fence(self):
        self.assertEqual(release.as_inline_code("a `b` [c](d)"), "``a `b` [c](d)``")
        self.assertEqual(release.as_inline_code("`a"), "`` `a ``")

    def test_a_mention_is_wrapped_in_inline_code(self):
        notes = self.notes_for("fix: thanks @some-user for the report")
        self.assertIn("- thanks `@some-user` for the report (", notes)

    def test_a_team_mention_is_wrapped_whole(self):
        notes = self.notes_for("fix: ask @some-org/some-team, then (@other) again")
        self.assertIn("`@some-org/some-team`, then (`@other`) again", notes)

    def test_an_email_address_is_not_altered(self):
        mail = "user" + "@" + "example.com"  # built at run time: the leak check flags an email literal in a tracked file
        notes = self.notes_for("fix: mail %s about it" % mail)
        self.assertIn("- mail %s about it (" % mail, notes)
        self.assertNotIn("`", notes)

    def test_a_mention_inside_inline_code_is_not_wrapped_twice(self):
        notes = self.notes_for("fix: keep `@already` and ``@also`` as they are")
        self.assertIn("- keep `@already` and ``@also`` as they are (", notes)

    def test_a_mention_beside_inline_code_is_still_wrapped(self):
        notes = self.notes_for("fix: `x` by @someone and `@kept`")
        self.assertIn("- `x` by `@someone` and `@kept` (", notes)

    def test_defuse_edge_cases(self):
        d = release.defuse_mentions
        # a mention next to a code span: the wrapper must not fuse with the span's backticks
        self.assertEqual(d("`x`@a"), "`x` `@a`")
        self.assertEqual(d("@a`b`"), "`@a` `b`")
        # a backslash before the @ stays inside the wrapper
        self.assertEqual(d("\\@x"), "`\\@x`")
        # a stray backtick is escaped so it cannot pair with a wrapper; the mention is still wrapped
        self.assertEqual(d("use ` and @user ok"), "use \\` and `@user` ok")
        self.assertEqual(d("`@user"), "\\` `@user`")
        # a closing run of another length does not close a span
        self.assertEqual(d("`a`` @user"), "\\`a\\`\\` `@user`")
        # a mention after punctuation or a slash is still a mention
        for text, want in (("thanks.@user", "thanks.`@user`"), ("x-@user", "x-`@user`"),
                           ("(a/@user)", "(a/`@user`)"), ("_@user", "_`@user`")):
            self.assertEqual(d(text), want)
        # a backslash is a Markdown escape: an escaped backtick is a literal one, never a span delimiter
        self.assertEqual(d("a\\`@u"), "a\\` `@u`")
        self.assertEqual(d("\\\\@u"), "\\\\`@u`")
        self.assertEqual(d("\\`@u\\`"), "\\` `@u`\\`")
        # handles with an underscore or a hyphen are wrapped whole
        self.assertEqual(d("@a_b and @c-d"), "`@a_b` and `@c-d`")
        # more than one line
        self.assertEqual(d("one @a\ntwo `@b`\nthree @c"), "one `@a`\ntwo `@b`\nthree `@c`")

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
        """A tree holding a copy of each real plugin.json whose top-level version is `version`, whatever the real
        files carry: an existing top-level line is replaced, otherwise one is inserted."""
        top = re.compile(r'^(  "version"\s*:\s*)"[^"\n]*"(,?)$', re.M)
        for name in PLUGINS:
            with open(self.plugin_json(REPO, name), encoding="utf-8") as fh:
                text = fh.read()
            dst = self.plugin_json(self.tmp, name)
            os.makedirs(os.path.dirname(dst))
            if top.search(text):
                text = top.sub(lambda m: '%s"%s"%s' % (m.group(1), version, m.group(2)), text, count=1)
            else:
                text = text.replace('\n  "description"', '\n  "version": "%s",\n  "description"' % version, 1)
            with open(dst, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.assertEqual(json.loads(text)["version"], version, name)

    def test_write_version_changes_only_the_version_line(self):
        self.copy_manifests("1.0.0")
        for name in PLUGINS:
            path = self.plugin_json(self.tmp, name)
            before = slurp(path)
            push.write_version(self.tmp, "1.2.3")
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
            push.write_version(self.tmp, "1.0.0")

    def test_read_versions(self):
        self.copy_manifests("1.0.0")
        got = push.read_versions(self.tmp)
        self.assertEqual(sorted(got.values()), ["1.0.0"] * 4)
        self.assertEqual(len(got), 4)

    def test_nested_dependency_version_is_never_touched(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        text = ('{\n  "name": "orchestrator-nx",\n  "version": "1.0.0",\n  "dependencies": [\n    {\n'
                '      "name": "orchestrator",\n      "marketplace": "m",\n      "version": "~1.0.0"\n    }\n  ]\n}\n')
        with open(path, "w") as fh:
            fh.write(text)
        push.write_version(self.tmp, "1.0.1")
        got = slurp(path)
        self.assertEqual(got, text.replace('"version": "1.0.0"', '"version": "1.0.1"'))
        self.assertIn('"version": "~1.0.0"', got)

    def test_two_top_level_matches_is_an_error(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write('{\n  "name": "x",\n  "version": "1.0.0",\n  "version": "1.0.0"\n}\n')
        with self.assertRaises(push.ReleaseError):
            push.write_version(self.tmp, "1.0.1")

    def test_no_version_is_an_error_for_write(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write('{\n  "name": "x"\n}\n')
        with self.assertRaises(push.ReleaseError):
            push.write_version(self.tmp, "1.0.1")

    def test_prepend_changelog_creates_the_file(self):
        push.prepend_changelog(self.tmp, "## 1.0.1 (2026-01-02)\n\n### Fixes\n\n- a\n")
        text = slurp(os.path.join(self.tmp, "CHANGELOG.md"))
        self.assertTrue(text.startswith("# Changelog\n"))
        self.assertIn("## 1.0.1 (2026-01-02)", text)
        self.assertTrue(text.endswith("\n"))

    def test_prepend_changelog_inserts_after_heading_and_seed_line_newest_first(self):
        path = os.path.join(self.tmp, "CHANGELOG.md")
        with open(path, "w") as fh:
            fh.write("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.0.1 (2026-01-02)\n\n- old\n")
        push.prepend_changelog(self.tmp, "## 1.1.0 (2026-02-03)\n\n- new\n")
        text = slurp(path)
        self.assertTrue(text.startswith("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.1.0"))
        self.assertLess(text.index("## 1.1.0"), text.index("## 1.0.1"))
        self.assertEqual(text.count("## 1.0.1"), 1)
        self.assertEqual(release.newest_changelog_version(self.tmp), "1.1.0")

    def test_prepend_changelog_with_no_section_yet(self):
        path = os.path.join(self.tmp, "CHANGELOG.md")
        with open(path, "w") as fh:
            fh.write("# Changelog\n\nVersions start at 1.0.0.\n")
        push.prepend_changelog(self.tmp, "## 1.0.1 (2026-01-02)\n\n- a\n")
        text = slurp(path)
        self.assertTrue(text.startswith("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.0.1"))


class CheckTitleTests(unittest.TestCase):
    def test_prints_the_bump(self):
        for title, want in (("feat: x", "minor"), ("fix: x", "patch"), ("feat!: x", "major"), ("docs: x", "nothing"),
                            ("revert: x", "patch")):
            r = cli("check-title", "--title", title)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), title + r.stderr)

    def test_a_title_with_a_shell_character_is_refused(self):
        # one case per refused character: a backtick, $, a double quote, a backslash, a newline, a tab, DEL
        for title in ("fix: x `id`", "fix: x $(id)", 'fix: x "a"', "fix: x \\n", "fix: x\nfeat: y", "fix:\tx",
                      "fix: x\x7f", "fix: x\x85y", "fix: x\u2028feat: y"):
            r = cli("check-title", "--title", title)
            self.assertEqual(r.returncode, 1, repr(title))
            self.assertEqual(r.stdout.strip(), "", repr(title))
            self.assertIn("retitle", r.stderr, repr(title))
            with self.assertRaises(release.ReleaseError, msg=repr(title)):
                release.check_title(title, "")

    def test_a_title_with_rendering_markup_is_refused(self):
        # a link, an image, an HTML tag, an autolink, a bare URL, www
        for title in ("fix: see [docs](x)", "fix: ![i](x)", "fix: <img src=x>", "fix: <https://x.example>",
                      "fix: visit https://x.example", "fix: visit www.x.example", "fix: a </b>",
                      "fix: see _www.x.example_"):
            r = cli("check-title", "--title", title)
            self.assertEqual((r.returncode, r.stdout.strip()), (1, ""), repr(title))
            self.assertIn("markup", r.stderr, repr(title))
            with self.assertRaises(release.ReleaseError, msg=repr(title)):
                release.check_title(title, "")

    def test_plain_brackets_and_comparisons_stay_allowed(self):
        for title in ("fix: handle [x] and x < 3", "fix: a -> b", "fix: keep the [scope] in x <= 3", "fix: accept ssh:// remotes"):
            r = cli("check-title", "--title", title)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "patch"), title + r.stderr)

    def test_the_audits_title_is_refused(self):
        r = cli("check-title", "--title", "fix: x $(touch /nonexistent/pwn) `id`")
        self.assertEqual((r.returncode, r.stdout.strip()), (1, ""))

    def test_parentheses_and_single_quotes_stay_allowed(self):
        r = cli("check-title", "--title", "fix: handle the (scope) and 'quotes'")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "patch"), r.stderr)

    def test_body_file_can_make_it_major(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "body")
        with open(path, "w") as fh:
            fh.write("what\n\nBREAKING CHANGE: it moved\n")
        r = cli("check-title", "--title", "fix: x", "--body-file", path)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "major"))

    def test_a_crlf_body_is_read_like_an_lf_body(self):
        """GitHub's web editor submits a PR body with CRLF line ends; pr-meta writes it to a file for check-title."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        cases = (("what\n\nBREAKING CHANGE: it moved\n", "major"),
                 ("what\n\nBREAKING CHANGE: it moved\n\nCo-authored-by: A B <a" + "@" + "b.example>\n", "major"),
                 ("```\nBREAKING CHANGE: in a fence\n```\n", "nothing"),
                 ("BREAKING CHANGE: it moved\n\nand then more text\n", "nothing"),
                 ("no marker\n", "nothing"))
        for body, want in cases:
            lf, crlf = os.path.join(tmp, "lf"), os.path.join(tmp, "crlf")
            with open(lf, "wb") as fh:
                fh.write(body.encode())
            with open(crlf, "wb") as fh:
                fh.write(body.replace("\n", "\r\n").encode())
            for path in (lf, crlf):
                r = cli("check-title", "--title", "docs: x", "--body-file", path)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, want), "%r via %s" % (body, os.path.basename(path)))
        # and the function itself, for a caller that hands it the raw text (the CLI's text-mode read already folds CRLF)
        for body, want in cases:
            self.assertEqual(release.bump_for("docs: x", body.replace("\n", "\r\n")), release.bump_for("docs: x", body),
                             repr(body))
            self.assertEqual(release.bump_for("docs: x", body.replace("\n", "\r\n")) or "nothing", want, repr(body))

    def test_the_leak_check_reads_a_crlf_message_like_an_lf_one(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        planted = "see " + "/Users/" + "somebody" + "/file"
        for body, want in (("a clean body\n", 0), ("a line\n\n%s\n" % planted, 1)):
            for name, text in (("lf", body), ("crlf", body.replace("\n", "\r\n"))):  # the title stays LF: pr-meta adds it
                path = os.path.join(tmp, name)
                with open(path, "wb") as fh:
                    fh.write(("docs: title\n\n%s" % text).encode())
                r = subprocess.run(["sh", LEAK, "--message", path], cwd=REPO, capture_output=True, text=True,
                                   stdin=subprocess.DEVNULL, env={k: v for k, v in os.environ.items()
                                                                 if k != "LEAK_PATTERNS_PRIVATE"})
                self.assertEqual(r.returncode, want, "%s %r: %s" % (name, body, r.stdout + r.stderr))

    def test_a_release_commit_title_is_refused(self):
        for title in ("chore(release): v1.2.3", "chore(Release): v1.2.3"):
            r = cli("check-title", "--title", title)
            self.assertEqual(r.returncode, 1, title)
            self.assertIn("release", r.stderr)
        self.assertEqual(cli("check-title", "--title", "chore(deps): x").returncode, 0)

    def test_unknown_type_and_default_revert_title_exit_1(self):
        for title in ('Revert "feat: x"', "wip: x", "just words"):
            r = cli("check-title", "--title", title)
            self.assertEqual(r.returncode, 1, title)
            self.assertEqual(r.stdout.strip(), "", title)
        self.assertIn("revert:", cli("check-title", "--title", 'Revert "feat: x"').stderr)


BOT_NAME = "release-test[bot]"
BOT_EMAIL = "7+release-test[bot]@users.noreply." + "github.com"
TOKEN = "app-token-for-tests"


class RunCase(GitCase):
    """A release against a local bare repo standing in for the remote, from a clone of it."""

    def setUp(self):
        GitCase.setUp(self)
        self.remote = os.path.join(self.tmp, "remote.git")
        os.makedirs(self.remote)
        git(self.remote, "init", "-q", "--bare", "-b", "main")
        self.work = os.path.join(self.tmp, "work")
        git(self.tmp, "clone", "-q", self.remote, self.work)
        git(self.work, "checkout", "-q", "-b", "main")
        tools = os.path.join(self.work, "tools")
        os.makedirs(tools)
        for name in ("leak-check.sh", "leak-patterns.txt", "leak-allowlist.txt", "leak-history-accepted.txt"):
            shutil.copy(os.path.join(REPO, "tools", name), tools)
        for name in PLUGINS:
            self.write(self.work, "plugins/%s/.claude-plugin/plugin.json" % name,
                       '{\n  "name": "%s",\n  "version": "1.0.0",\n  "description": "d"\n}\n' % name)
        self.commit("chore: seed")
        self.env = {k: v for k, v in os.environ.items() if k != "RELEASE_DRY_RUN"}

    def commit(self, subject, body="", files=None, push=True):
        for rel, text in (files or {}).items():
            self.write(self.work, rel, text)
        if not files:
            self.counter = getattr(self, "counter", 0) + 1
            n = self.counter
            self.write(self.work, "f%d.txt" % n, "x%d\n" % n)
        git(self.work, "add", "-A")
        msg = subject + ("\n\n" + body if body else "")
        git(self.work, "commit", "-q", "-m", msg)
        if push:
            git(self.work, "push", "-q", "origin", "HEAD:refs/heads/main")
        return git(self.work, "rev-parse", "HEAD").stdout.strip()

    def tag_released(self, version="1.0.0"):
        git(self.work, "tag", "-a", "v" + version, "-m", "v" + version)
        git(self.work, "push", "-q", "origin", "refs/tags/v" + version)

    def head(self):
        return git(self.work, "rev-parse", "HEAD").stdout.strip()

    def remote_main(self):
        return git(self.remote, "rev-parse", "refs/heads/main").stdout.strip()

    def remote_tags(self):
        return sorted(git(self.remote, "tag", "--list").stdout.split())

    def prepare(self, sha=None, env=None):
        """`release.py prepare`, the `plan` job. Returns (result, its step outputs)."""
        self.runs = getattr(self, "runs", 0) + 1
        out = os.path.join(self.tmp, "plan-output-%d" % self.runs)
        r = cli("prepare", "--remote", self.remote, "--sha", sha or self.head(), "--date", "2026-01-02", "--repo-url", URL,
                cwd=self.work, env=dict(self.env, GITHUB_OUTPUT=out, **(env or {})))
        return r, outputs(out)

    def job_env(self, planned, **over):
        """The environment the workflow gives the steps that read the `plan` job's outputs."""
        env = dict(self.env, RELEASE_BUMP=planned.get("bump", ""), RELEASE_VERSION=planned.get("version", ""),
                   RELEASE_NOTES=planned.get("notes", ""))
        env.update(over)
        return env

    def check(self, planned, sha=None, **over):
        """`release_push.py check`. Returns (result, its `state` output or None)."""
        self.runs = getattr(self, "runs", 0) + 1
        out = os.path.join(self.tmp, "check-output-%d" % self.runs)
        r = push_cli("check", "--remote", self.remote, "--sha", sha or self.head(), cwd=self.work,
                     env=self.job_env(planned, GITHUB_OUTPUT=out, **over))
        return r, outputs(out).get("state")

    def commit_release(self, planned, sha=None, **over):
        return push_cli("commit", "--sha", sha or self.head(), "--date", "2026-01-02", "--bot-name", BOT_NAME,
                        "--bot-email", BOT_EMAIL, cwd=self.work, env=self.job_env(planned, **over))

    def push_args(self, sha, remote=None):
        return ["push", "--remote", remote or self.remote, "--sha", sha, "--server-url", "https://github.com"]

    def push_release(self, sha, **over):
        return push_cli(*self.push_args(sha), cwd=self.work, env=dict(self.env, APP_TOKEN=TOKEN, **over))

    def release_job(self, planned, sha=None, env=None):
        """The `release` job's steps, each under the condition the workflow gives it. One result for the job: the first
        non-zero exit ends it."""
        sha = sha or self.head()
        r, state = self.check(planned, sha, **(env or {}))
        done = [r]
        if r.returncode == 0 and state == "ready":
            done.append(self.commit_release(planned, sha))
            if done[-1].returncode == 0:
                done.append(self.push_release(sha, **(env or {})))
        return types.SimpleNamespace(returncode=done[-1].returncode, stdout="".join(d.stdout for d in done),
                                     stderr="".join(d.stderr for d in done), state=state)

    def run_release(self, sha=None, env=None):
        """Both jobs. `release` runs only when `plan` succeeded and found a bump."""
        sha = sha or self.head()
        r, self.planned = self.prepare(sha)
        if r.returncode != 0 or not self.planned.get("bump"):
            return r
        job = self.release_job(self.planned, sha, env)
        job.stdout, job.stderr = r.stdout + job.stdout, r.stderr + job.stderr
        return job

    def push_with(self, remote_main, sha, planned=None):
        """`release_push.py push` in this process with `remote_main` replaced: (exit code, stdout, stderr)."""
        self.assertEqual(self.commit_release(planned or self.prepare(sha)[1], sha).returncode, 0)
        with mock.patch.object(push, "remote_main", remote_main), mock.patch("sys.stdout", io.StringIO()) as so, \
                mock.patch("sys.stderr", io.StringIO()) as se, mock.patch.dict(os.environ, {"APP_TOKEN": TOKEN}):
            os.environ.pop("GITHUB_ACTIONS", None)
            code = push.main(self.push_args(sha) + ["--root", self.work])
        return code, so.getvalue(), se.getvalue()

    def notes(self):
        return base64.b64decode(self.planned["notes"]).decode("utf-8")

    def manifest_versions(self, ref="HEAD"):
        out = set()
        for name in PLUGINS:
            blob = git(self.work, "show", "%s:plugins/%s/.claude-plugin/plugin.json" % (ref, name)).stdout
            out.add(json.loads(blob)["version"])
        return out


class NoTagTests(RunCase):
    def test_a_remote_with_no_tag_is_a_named_error(self):
        # the first tag was made long ago; a remote without one is a broken remote, never a first release
        r, planned = self.prepare()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("no v<x.y.z> tag", r.stderr)
        self.assertEqual(planned, {})

    def test_a_tag_that_is_not_semver_is_an_error(self):
        git(self.work, "tag", "-a", "vnext", "-m", "x")
        git(self.work, "push", "-q", "origin", "refs/tags/vnext")
        r = self.run_release()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["vnext"])


class BumpRunTests(RunCase):
    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")

    def assert_released(self, version, prev_head):
        r_head = self.remote_main()
        self.assertNotEqual(r_head, prev_head)
        self.assertEqual(git(self.remote, "rev-parse", "v%s^{commit}" % version).stdout.strip(), r_head)
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s", r_head).stdout.strip(), "chore(release): v" + version)
        self.assertEqual(git(self.remote, "rev-parse", r_head + "^").stdout.strip(), prev_head, "one release commit on top")
        self.assertEqual(git(self.remote, "log", "-1", "--format=%an|%ae|%cn|%ce", r_head).stdout.strip(),
                         "|".join([BOT_NAME, BOT_EMAIL] * 2))
        git(self.work, "pull", "-q", "origin", "main")
        self.assertEqual(self.manifest_versions(), {version})
        self.assertEqual(release.newest_changelog_version(self.work), version)

    def test_the_release_commit_tag_and_changelog_text(self):
        """The exact text a release writes; a reader's tooling and the re-run repair both parse it."""
        sha = self.commit("fix(core): repair it")
        self.assertEqual(self.run_release().returncode, 0)
        notes = "### Fixes\n\n- repair it ([%s](%s/commit/%s))\n\nFull changelog: %s/compare/v1.0.0...v1.0.1\n" % (
            sha[:7], URL, sha, URL)
        show = lambda *a: git(self.remote, *a).stdout
        self.assertEqual(show("log", "-1", "--format=%B", "main").strip("\n"), "chore(release): v1.0.1\n\n" + notes.strip("\n"))
        self.assertEqual(show("for-each-ref", "--format=%(contents)", "refs/tags/v1.0.1").strip("\n"), "v1.0.1")
        self.assertEqual(show("cat-file", "-t", "v1.0.1").strip(), "tag", "annotated")
        self.assertEqual(show("show", "main:CHANGELOG.md"),
                         "# Changelog\n\n%s\n\n## 1.0.1 (2026-01-02)\n\n%s" % (push.SEED, notes))
        self.assertEqual(sorted(show("diff", "--name-only", "main^", "main").split()),
                         sorted(["CHANGELOG.md"] + ["plugins/%s/.claude-plugin/plugin.json" % n for n in PLUGINS]))

    def test_patch(self):
        sha = self.commit("fix(core): repair it (" + HASH + "5)")
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_released("1.0.1", sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])
        body = git(self.remote, "log", "-1", "--format=%b", self.remote_main()).stdout
        self.assertIn("### Fixes", body)
        self.assertIn("- repair it", body)
        self.assertIn("/compare/v1.0.0...v1.0.1", body)

    def test_minor(self):
        sha = self.commit("feat: add a thing")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("1.1.0", sha)

    def test_major_from_the_bang_and_from_the_body(self):
        sha = self.commit("feat(core)!: drop a flag")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("2.0.0", sha)

    def test_major_from_a_body_token(self):
        sha = self.commit("fix: change it", body="why\n\nBREAKING CHANGE: the output moved")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("2.0.0", sha)

    def test_no_bump_pushes_nothing(self):
        sha = self.commit("docs: words")
        self.commit("chore: tidy")
        sha = self.head()
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_one_run_covers_every_commit_since_the_tag(self):
        self.commit("fix: first repair")
        self.commit("feat: a feature")
        sha = self.commit("fix: second repair")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("1.1.0", sha)
        body = git(self.remote, "log", "-1", "--format=%b", self.remote_main()).stdout
        for line in ("first repair", "a feature", "second repair"):
            self.assertIn(line, body)

    def test_stale_tip_releases_nothing(self):
        stale = self.commit("fix: repair it")
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "clone", "-q", self.remote, other)
        self.write(other, "g.txt", "g\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "fix: a newer merge")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/main")
        newer = self.remote_main()
        r = self.run_release(sha=stale)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing to release here", r.stdout, "the stale guard, not the refused push, stopped it")
        self.assertEqual(self.remote_main(), newer)
        self.assertEqual(self.remote_tags(), ["v1.0.0"], "an untested sha is never tagged")
        # the same holds when main moves between the plan and the approval: `check` is what sees it
        r, state = self.check({"bump": "patch", "version": "1.0.1", "notes": b64("### Fixes\n\n- a\n")}, sha=stale)
        self.assertEqual((r.returncode, state), (0, "stale"), r.stdout + r.stderr)
        self.assertIn("nothing to release here", r.stdout)
        # the later run releases both
        git(self.work, "pull", "-q", "origin", "main")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("1.0.1", newer)

    def test_a_mention_is_defused_in_the_changelog_and_the_notes_file(self):
        self.commit("fix: thanks @some-user")
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("- thanks `@some-user` (", self.notes())
        git(self.work, "pull", "-q", "origin", "main")
        self.assertIn("- thanks `@some-user` (", slurp(os.path.join(self.work, "CHANGELOG.md")))

    def test_second_run_on_one_sha_is_a_no_op(self):
        sha = self.commit("fix: repair it")
        self.assertEqual(self.run_release(sha=sha).returncode, 0)
        after = self.remote_main()
        r = self.run_release(sha=sha)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), after)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])

    def test_run_over_the_release_commit_plans_no_bump(self):
        self.commit("fix: repair it")
        self.assertEqual(self.run_release().returncode, 0)
        git(self.work, "pull", "-q", "origin", "main")
        tip = self.head()
        r = self.run_release(sha=tip)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), tip)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])

    def test_a_re_run_of_the_release_job_after_its_push_is_stale_and_changes_nothing(self):
        # GitHub gives a re-run job the outputs `plan` wrote the first time
        sha = self.commit("fix: repair it")
        self.assertEqual(self.run_release().returncode, 0)
        after = (self.remote_main(), self.remote_tags())
        git(self.work, "reset", "-q", "--hard", sha)
        r = self.release_job(self.planned, sha)
        self.assertEqual((r.returncode, r.state), (0, "stale"), r.stdout + r.stderr)
        self.assertEqual((self.remote_main(), self.remote_tags()), after)

    def test_a_re_run_after_a_refused_push_releases(self):
        sha = self.commit("fix: repair it")
        hook = os.path.join(self.remote, "hooks", "update")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        self.assertEqual(self.run_release().returncode, 1)
        os.unlink(hook)
        r = self.release_job(self.planned, sha)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_released("1.0.1", sha)

    def test_a_remote_that_cannot_be_read_is_an_error_not_a_stale_main(self):
        planned = {"bump": "patch", "version": "1.0.1", "notes": b64("- a\n")}
        sha = self.commit("fix: repair it")
        self.remote = os.path.join(self.tmp, "gone.git")
        r, state = self.check(planned, sha=sha)
        self.assertEqual((r.returncode, state), (1, None), r.stdout + r.stderr)
        r = self.push_release(sha)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.prepare(sha)[0].returncode, 1)

    def test_a_rejected_push_leaves_no_tag_behind(self):
        sha = self.commit("fix: repair it")
        # an `update` hook judges each ref alone (pre-receive would refuse the whole push, atomic or not): it refuses
        # only the branch, so the tag would be accepted unless the push is atomic
        hook = os.path.join(self.remote, "hooks", "update")
        with open(hook, "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = refs/heads/main ] && { echo rejected by the test hook >&2; exit 1; }\nexit 0\n')
        os.chmod(hook, 0o755)
        r = self.run_release()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0"], "the atomic push took the tag with the branch")
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(git(self.work, "tag", "--list").stdout.split(), ["v1.0.0"], "no local tag left to be pushed later")
        self.assertEqual(self.head(), sha)

    def test_a_refused_push_with_main_moved_exits_0_and_leaves_no_tag(self):
        sha = self.commit("fix: repair it")
        hook = os.path.join(self.remote, "hooks", "update")
        with open(hook, "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = refs/heads/main ] && { echo rejected by the test hook >&2; exit 1; }\nexit 0\n')
        os.chmod(hook, 0o755)
        moved = "9" * 40
        calls = []

        def remote_main(remote, root):
            # the tip check sees the tested sha; main moves before the push is refused and looked at again
            calls.append(1)
            return sha if len(calls) == 1 else moved

        code, out, _err = self.push_with(remote_main, sha)
        self.assertEqual(len(calls), 2, "one tip check, then one look after the refused push")
        self.assertEqual(code, 0, "a push refused because main moved is the newer run's to release")
        self.assertIn("main has moved to " + moved[:7], out)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])
        self.assertEqual(git(self.work, "tag", "--list").stdout.split(), ["v1.0.0"], "no local tag left to be pushed later")
        self.assertEqual(self.head(), sha, "the local release commit is rolled back")

    def test_unparsed_subject_in_the_range_exits_non_zero(self):
        sha = self.commit('Revert "feat: x"')
        r = self.run_release()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_range_holding_a_release_commit_exits_non_zero(self):
        self.commit("chore(release): v1.0.1")
        sha = self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("chore(release)", r.stderr)
        self.assertEqual(self.remote_main(), sha)

    def test_manifest_version_that_differs_from_the_last_tag_exits_non_zero(self):
        for name in PLUGINS:
            self.write(self.work, "plugins/%s/.claude-plugin/plugin.json" % name,
                       '{\n  "name": "%s",\n  "version": "1.0.5"\n}\n' % name)
        sha = self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("1.0.5", r.stderr)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_manifests_that_disagree_exit_2_naming_the_files(self):
        self.write(self.work, "plugins/orchestrator-nx/.claude-plugin/plugin.json",
                   '{\n  "name": "orchestrator-nx",\n  "version": "1.0.1"\n}\n')
        sha = self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("orchestrator-nx", r.stderr)
        self.assertEqual(self.remote_main(), sha)

    def test_a_manifest_without_a_version_exits_2(self):
        self.write(self.work, "plugins/orchestrator-nx/.claude-plugin/plugin.json", '{\n  "name": "orchestrator-nx"\n}\n')
        self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("orchestrator-nx", r.stderr)

    def test_a_leak_check_hit_before_the_push_exits_non_zero_and_pushes_nothing(self):
        sha = self.commit("fix: mention " + "/Users/" + "someone/notes")
        r = self.run_release()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("leak", r.stderr.lower())
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_dry_run_from_the_environment_pushes_nothing_and_leaves_no_tag(self):
        sha = self.commit("fix: repair it")
        r = self.run_release(env={"RELEASE_DRY_RUN": "true"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("dry run", r.stdout)
        self.assertIn("1.0.1", r.stdout)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])
        self.assertEqual(git(self.work, "tag", "--list").stdout.split(), ["v1.0.0"], "no local tag either")
        self.assertEqual(self.head(), sha)
        self.assertEqual(git(self.work, "status", "--porcelain").stdout, "")
        # control: any other value is a real run
        r = self.run_release(env={"RELEASE_DRY_RUN": "false"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])

    def test_a_dry_run_says_what_it_did_not_ask(self):
        # `git push --dry-run` sends no update, so the remote never applies its rulesets to one
        self.commit("fix: repair it")
        self.assertIn("rulesets were not asked", self.run_release(env={"RELEASE_DRY_RUN": "true"}).stdout)

    def test_a_dry_run_talks_to_the_remote_so_a_refusal_shows(self):
        # planted: a stable off to the side, which the remote's own answer to a dry-run push refuses
        self.commit("fix: repair it")
        r, planned = self.prepare()
        self.assertEqual(r.returncode, 0, r.stderr)
        sha = self.head()
        side = git(self.work, "commit-tree", "-m", "side", "HEAD^{tree}").stdout.strip()
        git(self.work, "push", "-q", "origin", side + ":refs/heads/stable")
        r = self.release_job(planned, sha, env={"RELEASE_DRY_RUN": "true"})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("stable", r.stderr)


class DryRunSwitchTests(RunCase):
    """RELEASE_DRY_RUN is empty, `false` or `true`; anything else stops the job, never a real release by mistake."""

    BAD = ("True", "true ", "1")

    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")
        self.sha = self.commit("fix: repair it")
        self.planned = self.prepare()[1]

    def assert_refused(self, r):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
        for word in ("RELEASE_DRY_RUN", "empty", "`false`", "`true`"):
            self.assertIn(word, r.stderr)

    def test_check_refuses_any_other_value(self):
        for value in self.BAD:
            r, state = self.check(self.planned, RELEASE_DRY_RUN=value)
            self.assert_refused(r)
            self.assertIsNone(state, value)

    def test_check_refuses_it_even_when_main_has_moved(self):
        self.commit("chore: moved")
        r, state = self.check(self.planned, self.sha, RELEASE_DRY_RUN="True")
        self.assert_refused(r)
        self.assertIsNone(state)
        self.assertEqual(self.check(self.planned, self.sha)[1], "stale")  # the control: the same run, the variable unset

    def test_push_refuses_any_other_value_before_any_push(self):
        self.assertEqual(self.commit_release(self.planned, self.sha).returncode, 0)
        for value in self.BAD:
            self.assert_refused(self.push_release(self.sha, RELEASE_DRY_RUN=value))
            self.assertEqual((self.remote_main(), self.remote_tags()), (self.sha, ["v1.0.0"]), value)

    def test_check_takes_the_three_values_and_unset_and_says_which(self):
        for over, said in (({}, "off"), ({"RELEASE_DRY_RUN": ""}, "off"), ({"RELEASE_DRY_RUN": "false"}, "off"),
                           ({"RELEASE_DRY_RUN": "true"}, "on")):
            r, state = self.check(self.planned, **over)
            self.assertEqual((r.returncode, state), (0, "ready"), r.stdout + r.stderr)
            self.assertIn("dry run: %s\n" % said, r.stdout, over)


class CheckInputTests(RunCase):
    """`release_push.py check` trusts nothing the `plan` job hands over: that job ran the merged code."""

    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")
        self.sha = self.commit("fix: repair it")
        self.good = {"bump": "patch", "version": "1.0.1", "notes": b64("### Fixes\n\n- a\tb\n")}

    def refused(self, fragment, **over):
        planned = dict(self.good, **over)
        r, state = self.check(planned)
        self.assertEqual((r.returncode, state), (1, None), "%r: %s%s" % (over, r.stdout, r.stderr))
        self.assertIn(fragment, r.stderr)
        self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
        # `commit` refuses the same input by itself, before it writes anything
        c = self.commit_release(planned, self.sha)
        self.assertEqual(c.returncode, 1, c.stdout + c.stderr)
        self.assertEqual((self.head(), git(self.work, "status", "--porcelain").stdout), (self.sha, ""))
        return r

    def test_good_inputs_are_ready(self):
        r, state = self.check(self.good)
        self.assertEqual((r.returncode, state), (0, "ready"), r.stdout + r.stderr)

    def test_a_version_that_is_not_the_next_one(self):
        for version in ("1.0.2", "2.0.0", "1.0.0", "1.1.0"):
            self.refused("not the patch release", version=version)

    def test_a_version_that_is_not_x_y_z(self):
        for version in ("", "1.0.1\n", "1.0.1\n::stop-commands::x", "v1.0.1", "1.0", "1.0.1 ", "\u0661.0.1"):
            r = self.refused("not a x.y.z version", version=version)
            self.assertNotIn("stop-commands", r.stdout + r.stderr, "an unvalidated version is never printed")

    def test_a_bump_that_is_no_level(self):
        for bump in ("", "initial", "huge", "::error::x"):
            r = self.refused("bump", bump=bump)
            self.assertNotIn("::", r.stdout + r.stderr)

    def test_notes_that_are_empty_or_missing(self):
        for text in ("", " \n\n"):
            self.refused("notes are empty", notes=b64(text))

    def test_notes_that_are_not_base64_of_utf_8(self):
        self.refused("not base64", notes="%%%")
        self.refused("not base64", notes=base64.b64encode(b"\xff\xfe").decode("ascii"))

    def test_notes_that_hold_a_version_heading(self):
        self.refused("heading", notes=b64("- a\n## 9.9.9 (2026-01-01)\n\n- b\n"))

    def test_notes_past_the_size_cap(self):
        limit = push.NOTES_LIMIT
        self.assertEqual(self.check(dict(self.good, notes=b64("a" * limit)))[1], "ready")
        self.refused("limit", notes=b64("a" * (limit + 1)))

    def test_notes_with_a_control_character(self):
        for char in ("\r", "\x00", "\x1b", "\x7f", "\x85", "\x0b"):
            self.refused("control character", notes=b64("- a%sb\n" % char))

    def test_the_notes_are_never_printed(self):
        planned = dict(self.good, notes=b64("- a\n::add-path::/tmp/evil\n##[error]x\n"))
        r, state = self.check(planned)
        self.assertEqual(state, "ready", r.stderr)
        c = self.commit_release(planned, self.sha)
        p = self.push_release(self.sha)
        self.assertEqual((c.returncode, p.returncode), (0, 0), c.stderr + p.stderr)
        for text in (r.stdout, r.stderr, c.stdout, c.stderr, p.stdout, p.stderr):
            self.assertNotIn("add-path", text)
            self.assertNotIn("##[", text)

    def test_an_error_never_starts_a_workflow_command(self):
        # planted: a manifest version is text from the merged range, and the disagreement error quotes it
        self.write(self.work, "plugins/orchestrator-nx/.claude-plugin/plugin.json",
                   '{\n  "name": "x",\n  "version": "1\\n::add-path::/tmp/evil\\n##[error]x"\n}\n')
        sha = self.commit("fix: plant")
        r, state = self.check(self.good, sha=sha)
        self.assertEqual((r.returncode, state), (2, None), r.stdout + r.stderr)
        self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
        self.assertTrue(r.stderr.startswith("release_push.py: "))
        self.assertNotIn("##[", r.stderr)

    def test_a_manifest_that_carries_no_x_y_z_version_is_one_line_not_a_traceback(self):
        for body in ('{\n  "version": "##[error]x"\n}\n', "{ not json\n", "[]\n", "null\n", '"##[error]x"\n'):
            sha = self.commit("fix: plant", files={"plugins/%s/.claude-plugin/plugin.json" % n: body for n in PLUGINS})
            r, state = self.check(self.good, sha=sha)
            self.assertEqual((r.returncode, state), (2, None), r.stdout + r.stderr)
            self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
            self.assertNotIn("##[", r.stderr)

    def test_a_newest_tag_that_is_not_the_manifests_version(self):
        self.tag_released("1.0.5")
        r, state = self.check(self.good)
        self.assertEqual((r.returncode, state), (1, None), r.stdout + r.stderr)
        self.assertIn("newest tag", r.stderr)

    def test_a_checkout_at_another_commit(self):
        git(self.work, "checkout", "-q", "HEAD^")
        r, state = self.check(self.good, sha=self.sha)
        self.assertEqual((r.returncode, state), (1, None), r.stdout + r.stderr)
        self.assertIn("the checkout is at", r.stderr)

    def test_push_refuses_a_head_that_is_not_one_release_commit_on_the_tested_sha(self):
        self.assertEqual(self.commit_release(self.good, self.sha).returncode, 0)
        self.commit("chore: one more", push=False)
        r = self.push_release(self.sha)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not the release commit", r.stderr)
        self.assertEqual((self.remote_main(), self.remote_tags()), (self.sha, ["v1.0.0"]))


class TokenTests(RunCase):
    """The App token reaches one process: the `git push` that `release_push.py push` starts."""

    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")

    def test_only_the_push_child_gets_the_token_and_only_in_its_environment(self):
        sha = self.commit("fix: repair it")
        bindir = os.path.join(self.tmp, "bin")
        log = os.path.join(self.tmp, "git.log")
        os.makedirs(bindir)
        real = shutil.which("git")
        fake = os.path.join(bindir, "git")
        with open(fake, "w") as fh:
            fh.write('#!/bin/sh\n{ echo "ARGV $*"; env; echo END; } >> "%s"\nexec "%s" "$@"\n' % (log, real))
        os.chmod(fake, 0o755)
        self.env["PATH"] = bindir + os.pathsep + self.env["PATH"]
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])
        header = b64("x-access-token:" + TOKEN)
        calls = [c for c in slurp(log).split("END\n") if c.strip()]
        # git's own children (a hook, receive-pack) run through the same PATH; the calls the scripts make carry -C
        own = [c for c in calls if re.match(r"ARGV (-c \S+ )*-C ", c)]
        pushes = [c for c in own if " push " in c.splitlines()[0]]
        self.assertEqual(len(pushes), 1, "one push in the whole release")
        self.assertIn(header, pushes[0])
        self.assertGreater(len(own), 10, "the log caught the other calls too")
        for c in own:
            self.assertNotIn(TOKEN, c, "the raw token is in no child")
            self.assertNotIn(header, c.splitlines()[0], "no argument list holds the header")
            if c is not pushes[0]:
                self.assertNotIn(header, c)
        for folder, _dirs, files in os.walk(self.work):
            for name in files:
                with open(os.path.join(folder, name), "rb") as fh:
                    data = fh.read()
                self.assertFalse(TOKEN.encode() in data or header.encode() in data, os.path.join(folder, name))
        self.assertNotIn(TOKEN, r.stdout + r.stderr)
        self.assertEqual(sha, git(self.remote, "rev-parse", "main^").stdout.strip())

    def test_a_push_without_the_token_is_a_named_error(self):
        sha = self.commit("fix: repair it")
        _r, planned = self.prepare()
        self.assertEqual(self.commit_release(planned, sha).returncode, 0)
        r = push_cli(*self.push_args(sha), cwd=self.work, env=self.env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("APP_TOKEN", r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_the_header_is_masked_in_a_workflow_log(self):
        sha = self.commit("fix: repair it")
        _r, planned = self.prepare()
        self.assertEqual(self.commit_release(planned, sha).returncode, 0)
        r = self.push_release(sha, GITHUB_ACTIONS="true")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "::add-mask::" + b64("x-access-token:" + TOKEN))

    def test_a_push_over_http_sends_the_header_to_the_named_server_only(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(403)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        base = "http://127.0.0.1:%d" % server.server_port
        env = push.auth_env(TOKEN, base, dict(self.env, GIT_TERMINAL_PROMPT="0"))
        r = push.git(self.work, "push", base + "/o/r", "HEAD:refs/heads/main", check=False, env=env)
        self.assertNotEqual(r.returncode, 0, "the server refuses everything")
        self.assertIn(("/o/r/info/refs?service=git-receive-pack", "basic " + b64("x-access-token:" + TOKEN)), seen)
        # control: a header for another server is not sent to this one
        del seen[:]
        env = push.auth_env(TOKEN, "https://github.com", dict(self.env, GIT_TERMINAL_PROMPT="0"))
        push.git(self.work, "push", base + "/o/r", "HEAD:refs/heads/main", check=False, env=env)
        self.assertEqual([auth for _path, auth in seen], [None] * len(seen))
        self.assertTrue(seen, "the control reached the server")


class LinkTests(RunCase):
    """The merged range decides the kind of every file the release edits. A link at one of them would send the edit
    anywhere on the machine, and .git/config is enough to run a program of the range beside the token."""

    NOTES = "[core]\n\thooksPath = hooks\n"

    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")
        self.planned = {"bump": "patch", "version": "1.0.1", "notes": b64(self.NOTES)}
        self.config = os.path.join(self.work, ".git", "config")

    def link(self, rel, target):
        path = os.path.join(self.work, rel)
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.unlink(path)
        os.symlink(target, path)
        return self.commit("fix: a link")

    def assert_refused(self, sha):
        before = slurp(self.config)
        r, state = self.check(self.planned, sha)
        self.assertEqual((r.returncode, state), (2, None), r.stdout + r.stderr)
        self.assertIn("is a link", r.stderr)
        self.assertEqual(self.commit_release(self.planned, sha).returncode, 2)
        self.assertEqual(slurp(self.config), before)
        self.assertEqual((self.head(), git(self.work, "status", "--porcelain").stdout), (sha, ""))
        planned = self.prepare(sha)
        self.assertEqual((planned[0].returncode, planned[1]), (2, {}), "refused before anyone is asked to approve")

    def test_a_linked_changelog(self):
        self.assert_refused(self.link("CHANGELOG.md", ".git/config"))

    def test_a_changelog_linked_to_a_file_that_is_not_there_yet(self):
        self.assert_refused(self.link("CHANGELOG.md", ".git/hooks/pre-push"))
        self.assertFalse(os.path.exists(os.path.join(self.work, ".git", "hooks", "pre-push")))

    def test_a_linked_manifest(self):
        name = "plugins/orchestrator-nx/.claude-plugin/plugin.json"
        shutil.copy(os.path.join(self.work, name), os.path.join(self.work, "other.json"))
        self.assert_refused(self.link(name, "../../../other.json"))

    def test_a_manifest_under_a_linked_folder(self):
        shutil.copytree(os.path.join(self.work, "plugins", "orchestrator-nx"), os.path.join(self.work, "elsewhere"))
        self.assert_refused(self.link("plugins/orchestrator-nx", "../elsewhere"))

    def test_the_notes_of_a_tag_are_not_read_through_a_link(self):
        self.link("CHANGELOG.md", "f1.txt")
        self.tag_released("1.0.1")
        r = push_cli("notes", "--remote", self.remote, "--out", os.path.join(self.tmp, "n.md"), cwd=self.work, env=self.env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("is a link", r.stderr)

    def test_no_hook_runs_whatever_the_git_config_names(self):
        ran = os.path.join(self.tmp, "hook-ran")
        hooks = os.path.join(self.tmp, "hooks")
        os.makedirs(hooks)
        for name in ("pre-commit", "pre-push"):
            with open(os.path.join(hooks, name), "w") as fh:
                fh.write('#!/bin/sh\necho %s >> "%s"\n' % (name, ran))
            os.chmod(os.path.join(hooks, name), 0o755)
        sha = self.commit("fix: repair it")
        planned = self.prepare(sha)[1]
        git(self.work, "config", "core.hooksPath", hooks)
        r = self.release_job(planned, sha)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])
        self.assertFalse(os.path.exists(ran), "a hook ran in the release")
        # control: git alone does run them
        self.commit("chore: control", push=False)
        self.assertEqual(slurp(ran), "pre-commit\n")


class IsolatedStartTests(unittest.TestCase):
    def test_a_module_planted_beside_the_script_is_not_imported(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(PUSH, tmp)
            with open(os.path.join(tmp, "json.py"), "w") as fh:
                fh.write("raise SystemExit('planted module ran')\n")
            script = os.path.join(tmp, "release_push.py")
            run = lambda *flags: subprocess.run([sys.executable, *flags, script, "--help"], capture_output=True, text=True)
            self.assertEqual(run("-I").returncode, 0)
            self.assertIn("planted module ran", run().stderr, "control: without -I the planted module runs")


class HandReleaseEditTests(RunCase):
    """`check-hand-release`: a pull request must not change a manifest version or add a CHANGELOG version heading,
    because the release job owns both and a hand edit makes every later release run fail."""

    def setUp(self):
        RunCase.setUp(self)
        self.base = self.head()

    def check(self):
        return cli("check-hand-release", "--root", self.work, "--base", self.base)

    def manifest(self, name, version):
        return ("plugins/%s/.claude-plugin/plugin.json" % name,
                '{\n  "name": "%s",\n  "version": "%s",\n  "description": "d"\n}\n' % (name, version))

    def test_a_bumped_manifest_version_fails_naming_the_file_and_the_section(self):
        path, text = self.manifest("orchestrator-nx", "1.0.1")
        self.commit("fix: x", files={path: text}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(path, r.stderr)
        self.assertIn("1.0.0", r.stderr)
        self.assertIn("1.0.1", r.stderr)
        self.assertIn("CONTRIBUTING.md", r.stderr)
        self.assertIn("Releases", r.stderr)

    def test_an_unrelated_manifest_edit_passes(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", push=False, files={
            path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n  "description": "a new description"\n}\n'})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_nested_version_key_is_not_the_manifest_version(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", push=False, files={
            path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n  "dependencies": [{"version": "2"}]\n}\n'})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_new_changelog_version_heading_fails(self):
        self.commit("docs: x", push=False, files={"CHANGELOG.md": "# Changelog\n\n## 1.0.1 (2026-01-01)\n\n- hand\n"})
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("CHANGELOG.md", r.stderr)
        self.assertIn("Releases", r.stderr)

    def test_an_edited_changelog_version_heading_fails(self):
        self.commit("chore: seed log", files={"CHANGELOG.md": "# Changelog\n\n## 1.0.0 (2026-01-01)\n\n- first\n"})
        self.base = self.head()
        self.commit("docs: x", push=False, files={"CHANGELOG.md": "# Changelog\n\n## 1.0.0 (2026-02-02)\n\n- first\n"})
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_a_changelog_edit_that_leaves_every_heading_alone_passes(self):
        self.commit("chore: seed log", files={"CHANGELOG.md": "# Changelog\n\n## 1.0.0 (2026-01-01)\n\n- first\n"})
        self.base = self.head()
        self.commit("docs: x", push=False, files={"CHANGELOG.md": "# Changelog\n\nnew seed text\n\n## 1.0.0 (2026-01-01)\n\n- first\n"})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_added_manifest_at_another_version_fails(self):
        path, text = self.manifest("orchestrator-new", "0.1.0")
        self.commit("feat: x", files={path: text}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(path, r.stderr)

    def test_an_added_manifest_at_the_shared_version_passes(self):
        path, text = self.manifest("orchestrator-new", "1.0.0")
        self.commit("feat: x", files={path: text}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_manifest_that_does_not_parse_is_reported_as_such(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", files={path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n}\n'}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not valid JSON", r.stderr)

    def test_a_nested_plugin_json_is_not_a_release_manifest(self):
        nested = "plugins/a/b/.claude-plugin/plugin.json"
        self.commit("chore: seed", files={nested: self.manifest("a", "1.0.0")[1]})
        self.base = self.head()
        self.commit("docs: x", files={nested: self.manifest("a", "9.9.9")[1]}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_repairing_a_manifest_that_did_not_parse_at_the_base_passes(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("chore: break it", files={path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n}\n'})
        self.base = self.head()
        self.commit("fix: repair it", files={path: '{\n  "name": "orchestrator",\n  "version": "1.0.0"\n}\n'}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_manifest_version_that_is_not_a_string_fails(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", files={path: '{\n  "name": "orchestrator",\n  "version": 2\n}\n'}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(path, r.stderr)

    def test_a_branch_behind_its_base_is_judged_by_its_own_change_only(self):
        # main moved on with a release commit after the branch point: a local run against main must not blame the branch
        branch_point = self.head()
        git(self.work, "checkout", "-q", "-b", "feature")
        self.commit("docs: mine", push=False)
        git(self.work, "checkout", "-q", "main")
        path, text = self.manifest("orchestrator", "1.0.1")
        self.commit("chore(release): v1.0.1", files={path: text}, push=False)
        git(self.work, "checkout", "-q", "feature")
        self.base = "main"
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotEqual(branch_point, self.head())

    def test_a_bad_base_fails_rather_than_passing_over_nothing(self):
        self.base = "0" * 40
        r = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_a_release_commit_is_a_hand_edit_by_this_check(self):
        # the check runs on pull requests only: the release bot pushes to main and never opens one (ci.yml `release`)
        path, text = self.manifest("orchestrator", "1.0.1")
        self.commit("chore(release): v1.0.1", files={path: text}, push=False)
        self.assertEqual(self.check().returncode, 1)


class PlanCliTests(RunCase):
    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")

    def plan(self, rng):
        return cli("plan", "--root", self.work, "--range", rng, "--repo-url", URL, "--date", "2026-01-02")

    def test_plan_prints_json(self):
        self.commit("feat: add a thing")
        self.commit("fix: repair it")
        r = self.plan("v1.0.0..HEAD")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual((got["bump"], got["current"], got["version"], got["unparsed"]), ("minor", "1.0.0", "1.1.0", []))
        self.assertIn("### Features", got["notes"])

    def test_plan_with_nothing_to_release(self):
        self.commit("docs: words")
        got = json.loads(self.plan("v1.0.0..HEAD").stdout)
        self.assertEqual((got["bump"], got["version"]), (None, None))

    def test_plan_exits_hold_for_plan_too(self):
        self.commit("chore(release): v1.0.1")
        self.assertEqual(self.plan("v1.0.0..HEAD").returncode, 1)
        self.commit('Revert "feat: x"')
        r = self.plan("v1.0.0..HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(json.loads(r.stdout)["unparsed"]), 1)

    def test_apply_writes_manifests_and_changelog(self):
        self.commit("fix: repair it")
        r = cli("apply", "--root", self.work, "--range", "v1.0.0..HEAD", "--repo-url", URL, "--date", "2026-01-02",
                "--version", "1.0.1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.manifest_versions("HEAD"), {"1.0.0"}, "committed copy unchanged")
        self.assertEqual(push.read_versions(self.work).popitem()[1], "1.0.1")
        self.assertEqual(release.newest_changelog_version(self.work), "1.0.1")


class ReleaseNotesCliTests(RunCase):
    def notes_step(self, remote=None):
        """`release_push.py notes`: (result, its `tag` output, the notes file's text or None)."""
        self.runs = getattr(self, "runs", 0) + 1
        out = os.path.join(self.tmp, "notes-output-%d" % self.runs)
        path = os.path.join(self.tmp, "notes-%d.md" % self.runs)
        r = push_cli("notes", "--remote", remote or self.remote, "--out", path, cwd=self.work,
                     env=dict(self.env, GITHUB_OUTPUT=out))
        return r, outputs(out).get("tag"), slurp(path) if os.path.exists(path) else None

    def test_the_newest_tag_by_version_not_by_name_or_age(self):
        r, tag, _text = self.notes_step()
        self.assertEqual((r.returncode, tag), (0, ""), r.stderr)
        for version in ("1.0.0", "1.0.10", "1.0.9"):
            self.tag_released(version)
        push.prepend_changelog(self.work, "## 1.0.10 (2026-01-02)\n\n### Fixes\n\n- a thing\n")
        r, tag, text = self.notes_step()
        self.assertEqual((r.returncode, tag, text), (0, "v1.0.10", "### Fixes\n\n- a thing\n"), r.stderr)

    def test_the_first_tag_has_no_section_and_gets_the_fixed_text(self):
        self.tag_released("1.0.0")
        r, tag, text = self.notes_step()
        self.assertEqual((r.returncode, tag, text.strip()), (0, "v1.0.0", "First versioned release"), r.stderr)

    def test_a_tag_this_checkout_has_no_section_for_is_left_to_the_run_that_made_it(self):
        self.tag_released("1.0.1")
        r, tag, _text = self.notes_step()
        self.assertEqual((r.returncode, tag), (0, ""), r.stderr)
        self.assertIn("no notes for v1.0.1", r.stdout)

    def test_a_remote_that_cannot_be_read_fails(self):
        r, tag, _text = self.notes_step(remote=os.path.join(self.tmp, "gone.git"))
        self.assertEqual((r.returncode, tag), (1, None), r.stdout)

    def test_notes_come_from_the_tag_when_the_tree_is_older(self):
        self.tag_released("1.0.0")
        old = self.commit("chore: before the release")
        self.commit("fix: repair it")
        self.assertEqual(self.run_release().returncode, 0)
        git(self.work, "fetch", "-q", "origin", "--tags")
        git(self.work, "checkout", "-q", old)
        r, tag, text = self.notes_step()
        self.assertEqual((r.returncode, tag), (0, "v1.0.1"), r.stderr)
        self.assertIn("- repair it", text)
        # control: without the tag in the clone, an older tree has no section
        git(self.work, "tag", "-d", "v1.0.1")
        self.assertEqual(self.notes_step()[1], "")


class StableBranchTests(RunCase):
    """A release moves `stable` in the same atomic push as main and the tag; `prepare` decides without pushing."""

    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")

    def remote_stable(self):
        out = git(self.remote, "rev-parse", "--verify", "-q", "refs/heads/stable", check=False).stdout.strip()
        return out or None

    def seed_stable(self, ref="v1.0.0^{commit}"):
        git(self.work, "push", "-q", "origin", "%s:refs/heads/stable" % ref)

    def test_the_first_release_creates_stable_at_the_release_commit(self):
        self.commit("fix: repair it")
        self.assertIsNone(self.remote_stable())
        self.assertEqual(self.run_release().returncode, 0)
        self.assertEqual(self.remote_stable(), self.remote_main())

    def test_a_later_release_fast_forwards_stable_with_main_and_the_tag(self):
        self.seed_stable()
        old = self.remote_stable()
        self.commit("feat: add a thing")
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotEqual(self.remote_stable(), old)
        self.assertEqual(self.remote_stable(), self.remote_main())
        self.assertEqual(git(self.remote, "rev-parse", "v1.1.0^{commit}").stdout.strip(), self.remote_main())

    def test_a_no_bump_run_leaves_stable_alone(self):
        self.seed_stable()
        old = self.remote_stable()
        self.commit("docs: words")
        self.assertEqual(self.run_release().returncode, 0)
        self.assertEqual(self.remote_stable(), old)

    def test_a_refused_stable_update_takes_nothing_with_it(self):
        # planted: the remote refuses stable only; the atomic push must leave main and the tag unmoved
        self.seed_stable()
        sha = self.commit("fix: repair it")
        hook = os.path.join(self.remote, "hooks", "update")
        with open(hook, "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = refs/heads/stable ] && { echo rejected by the test hook >&2; exit 1; }\nexit 0\n')
        os.chmod(hook, 0o755)
        r = self.run_release()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.remote_main(), self.remote_tags()), (sha, ["v1.0.0"]))
        self.assertEqual(self.head(), sha)

    def diverge_stable(self):
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "clone", "-q", self.remote, other)
        self.write(other, "s.txt", "s\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "chore: off to the side")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/stable")

    def test_a_diverged_stable_fails_the_push_and_names_stable(self):
        # stable leaves main's line between the plan and the approval: only the push can see it
        sha = self.commit("fix: repair it")
        _r, planned = self.prepare()
        self.diverge_stable()
        r = self.release_job(planned, sha)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("stable", r.stderr)
        self.assertEqual((self.remote_main(), self.remote_tags()), (sha, ["v1.0.0"]))

    def test_a_diverged_stable_is_not_mistaken_for_main_having_moved(self):
        # planted: main also looks moved when the refused push is examined; the diverged stable is the cause and exits 1
        sha = self.commit("fix: repair it")
        _r, planned = self.prepare()
        self.diverge_stable()
        calls = []

        def remote_main(remote, root):
            calls.append(1)
            return sha if len(calls) == 1 else "9" * 40

        code, _out, err = self.push_with(remote_main, sha, planned)
        self.assertEqual(code, 1)
        self.assertIn("not an ancestor", err)

    def test_prepare_writes_the_level_the_version_and_the_notes(self):
        for subject, bump, version in (("fix: a", "patch", "1.0.1"), ("feat: b", "minor", "1.1.0"), ("feat!: c", "major", "2.0.0")):
            self.commit(subject)
            r, planned = self.prepare()
            self.assertEqual((r.returncode, r.stdout.splitlines()[-1]), (0, bump), r.stderr)
            self.assertEqual((sorted(planned), planned["bump"], planned["version"]), (["bump", "notes", "version"], bump, version))
            self.assertIn("- %s (" % subject[-1], base64.b64decode(planned["notes"]).decode("utf-8"))

    def test_prepare_shows_the_version_and_the_notes_in_the_job_summary(self):
        self.commit("fix: repair it")
        summary = os.path.join(self.tmp, "summary.md")
        self.assertEqual(self.prepare(env={"GITHUB_STEP_SUMMARY": summary})[0].returncode, 0)
        self.assertIn("1.0.1", slurp(summary))
        self.assertIn("- repair it (", slurp(summary))

    def test_prepare_is_empty_for_a_docs_range(self):
        self.commit("docs: words")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned), (0, {"bump": ""}), r.stderr)

    def test_prepare_is_empty_over_the_release_commit_itself(self):
        self.commit("fix: repair it")
        self.assertEqual(self.run_release().returncode, 0)
        git(self.work, "pull", "-q", "origin", "main")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned), (0, {"bump": ""}), r.stdout + r.stderr)

    def test_prepare_is_empty_when_main_has_moved(self):
        stale = self.commit("fix: repair it")
        self.commit("docs: newer")
        r, planned = self.prepare(stale)
        self.assertEqual((r.returncode, planned), (0, {"bump": ""}), r.stdout + r.stderr)
        self.assertIn("nothing to release here", r.stdout)

    def test_prepare_pushes_nothing_and_leaves_the_checkout_as_it_was(self):
        sha = self.commit("fix: repair it")
        before = (self.remote_main(), self.remote_tags(), git(self.work, "status", "--porcelain").stdout)
        self.assertEqual(self.prepare()[0].returncode, 0)
        self.assertEqual((self.remote_main(), self.remote_tags(), git(self.work, "status", "--porcelain").stdout), before)
        self.assertIsNone(self.remote_stable())
        self.assertEqual(self.head(), sha)
        self.assertEqual(git(self.work, "tag", "--list").stdout.split(), ["v1.0.0"])

    def test_prepare_refuses_a_tree_with_uncommitted_changes_and_keeps_them(self):
        # it edits and then resets the tree, so a change it did not make would be lost
        self.commit("fix: repair it")
        self.write(self.work, "f1.txt", "mine\n")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned), (1, {}), r.stdout + r.stderr)
        self.assertIn("uncommitted", r.stderr)
        self.assertEqual(slurp(os.path.join(self.work, "f1.txt")), "mine\n")

    def test_prepare_fails_on_a_rule_failure_so_release_is_skipped(self):
        self.commit("not a conventional subject")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned), (1, {}), r.stdout + r.stderr)

    def test_prepare_applies_the_release_jobs_own_test_to_its_plan(self):
        sha = self.commit("fix: repair it")
        out = os.path.join(self.tmp, "early")
        with mock.patch.object(push, "NOTES_LIMIT", 10), mock.patch("sys.stderr", io.StringIO()) as se, \
                mock.patch("sys.stdout", io.StringIO()), mock.patch.dict(os.environ, {"GITHUB_OUTPUT": out}):
            code = release.main(["prepare", "--root", self.work, "--remote", self.remote, "--sha", sha,
                                 "--date", "2026-01-02", "--repo-url", URL])
        self.assertEqual((code, outputs(out)), (1, {}))
        self.assertIn("limit", se.getvalue())

    def test_a_control_character_in_a_subject_does_not_block_the_release(self):
        # a merged subject cannot be edited, so `prepare` failing on it would fail every later release too
        self.commit("fix: repair\x1b[31m\x85 it\x7f")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned.get("bump")), (0, "patch"), r.stderr)
        self.assertIn("- repair[31m it (", base64.b64decode(planned["notes"]).decode("utf-8"))
        self.assertEqual(self.check(planned)[1], "ready")

    def test_prepare_fails_on_a_leak_check_hit_and_hands_nothing_over(self):
        self.commit("fix: mention " + "/Users/" + "someone/notes")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned), (1, {}), r.stdout + r.stderr)
        self.assertIn("leak", r.stderr.lower())
        self.assertEqual(git(self.work, "status", "--porcelain").stdout, "")

    def test_prepare_fails_when_stable_is_not_an_ancestor(self):
        self.diverge_stable()
        self.commit("fix: repair it")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned), (1, {}), r.stdout + r.stderr)
        self.assertIn("not an ancestor", r.stderr)
        # control: with stable back on the tag's commit the same range plans a patch
        git(self.work, "push", "-q", "-f", "origin", "v1.0.0^{commit}:refs/heads/stable")
        r, planned = self.prepare()
        self.assertEqual((r.returncode, planned["bump"]), (0, "patch"), r.stderr)


if __name__ == "__main__":
    unittest.main()
