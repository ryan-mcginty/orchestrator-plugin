"""Tests for orch-continuation-lint: required headings per kind, non-empty sections, and absolute paths that exist."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-continuation-lint")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import continuation


def complete(kind, path_line):
    """A continuation with every required heading for `kind`, each with a body."""
    parts = ["# Continuation: fixture\n"]
    for heading in continuation.required_headings(kind):
        parts.append("## %s\n\nBody for %s. %s\n" % (heading, heading.lower(), path_line))
    return "\n".join(parts)


class LintCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real = os.path.join(self.tmp, "evidence", "gate.log")
        os.makedirs(os.path.dirname(self.real))
        with open(self.real, "w", encoding="utf-8") as fh:
            fh.write("ok\n")
        self.cont = os.path.join(self.tmp, "CONTINUATION.md")

    def write(self, text):
        with open(self.cont, "w", encoding="utf-8") as fh:
            fh.write(text)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, timeout=30)


class TemplateTests(LintCase):
    def test_print_template_lists_every_heading_once(self):
        for kind in continuation.KINDS:
            proc = self.run_cli("--print-template", "--kind", kind)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for heading in continuation.required_headings(kind):
                self.assertEqual(proc.stdout.count("## %s\n" % heading), 1, (kind, heading))

    def test_orchestrator_kind_adds_headings(self):
        seat = set(continuation.required_headings("seat"))
        orch = set(continuation.required_headings("orchestrator"))
        self.assertTrue(seat < orch, "the orchestrator kind is the seat kind plus its own headings")
        self.assertIn("Roster", orch - seat)

    def test_template_documents_placeholders_tier_and_own_terminal(self):
        seat = self.run_cli("--print-template").stdout
        orch = self.run_cli("--print-template", "--kind", "orchestrator").stdout
        self.assertIn("`<dir>/name`", seat)
        self.assertIn("model TIER", seat)
        self.assertIn("- Roster file: <records>/roster", orch)
        self.assertNotIn("your own terminal id", seat)

    def test_future_output_as_placeholder_passes(self):
        self.write(complete("seat", "Report goes to `/nonexistent/<dir>/report.md` once written."))
        self.assertEqual(self.run_cli(self.cont).returncode, 0)
        self.write(complete("seat", "Report goes to `/nonexistent/dir/report.md`."))
        self.assertEqual(self.run_cli(self.cont).returncode, 1)

    def test_printed_template_fails_until_filled(self):
        # The bare template has every heading but no bodies, so it must not pass.
        proc = self.run_cli("--print-template")
        self.write(proc.stdout)
        out = self.run_cli(self.cont)
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("empty section", out.stdout)

    def test_template_hints_stamp_access_claims(self):
        for kind in continuation.KINDS:
            hint = dict(continuation.sections(kind))
            state = hint["State"]
            for word in ("principal", "resource", "read-only command", "when", "positive control", "unverified"):
                self.assertIn(word, state)
            self.assertIn("stamped like State", hint["Traps"])
            for text in hint.values():
                # A newline or "-->" would break the one-line comment wrapper; a ">" would leave a tail after the acceptance sed fill.
                self.assertNotIn("\n", text)
                self.assertNotIn("-->", text)
                self.assertEqual(continuation.absolute_paths(text), [])
                self.assertNotIn(">", text.replace("<records>", ""))


class LintTests(LintCase):
    def test_complete_fixture_passes_both_kinds(self):
        for kind in continuation.KINDS:
            self.write(complete(kind, "Log at `%s`." % self.real))
            proc = self.run_cli(self.cont, "--kind", kind)
            self.assertEqual(proc.returncode, 0, (kind, proc.stdout, proc.stderr))
            self.assertIn("OK", proc.stdout)

    def test_default_kind_is_seat(self):
        self.write(complete("seat", ""))
        self.assertEqual(self.run_cli(self.cont).returncode, 0)
        # A seat continuation is not an orchestrator one: the roster is missing.
        proc = self.run_cli(self.cont, "--kind", "orchestrator")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Roster", proc.stdout)

    def test_each_heading_removed_in_turn_fails_and_is_named(self):
        for kind in continuation.KINDS:
            headings = continuation.required_headings(kind)
            for gone in headings:
                text = complete(kind, "")
                text = text.replace("## %s\n\nBody for %s. \n" % (gone, gone.lower()), "")
                self.assertNotIn("## %s\n" % gone, text, "fixture control: heading %r was not removed" % gone)
                self.write(text)
                proc = self.run_cli(self.cont, "--kind", kind)
                self.assertEqual(proc.returncode, 1, (kind, gone, proc.stdout))
                self.assertIn("missing heading: %s" % gone, proc.stdout)
                others = [h for h in headings if h != gone]
                for other in others:
                    self.assertNotIn("missing heading: %s\n" % other, proc.stdout)

    def test_empty_section_fails_and_is_named(self):
        text = complete("seat", "").replace("Body for in flight. \n", "\n")
        self.write(text)
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("empty section: In flight", proc.stdout)

    def test_heading_with_suffix_counts(self):
        text = complete("seat", "").replace("## Dead ends\n", "## Dead ends and disproved premises\n")
        self.write(text)
        self.assertEqual(self.run_cli(self.cont).returncode, 0)

    def test_missing_absolute_path_fails_and_is_named(self):
        gone = os.path.join(self.tmp, "evidence", "never-written.log")
        self.write(complete("seat", "See `%s` and %s." % (self.real, gone)))
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("missing path: %s" % gone, proc.stdout)
        self.assertNotIn("missing path: %s\n" % self.real, proc.stdout)

    def test_path_forms_that_are_not_checked_or_are_trimmed(self):
        line = (
            "Run /clear then /plugin configure. URL https://example.com/a/b. Placeholder <worktree>/x and "
            "$PRIVATE/a/b and ${CLAUDE_PLUGIN_DATA}/c/d. Home ~/x/y. Relative a/b/c. Cite %s:12, %s:3-9, (%s), "
            "%s/." % (self.real, self.real, self.real, os.path.dirname(self.real))
        )
        self.write(complete("seat", line))
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_paths_found(self):
        text = "a `/x/y/z.md` b /p/q, c (/r/s) d /t/u:4 e /v/w/ f /only g https://h.io/i/j <w>/k/l"
        self.assertEqual(continuation.absolute_paths(text), ["/x/y/z.md", "/p/q", "/r/s", "/t/u", "/v/w"])

    def test_empty_file_fails(self):
        self.write("")
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("empty", proc.stdout)

    def test_missing_file_fails(self):
        proc = self.run_cli(os.path.join(self.tmp, "nope.md"))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no such file", proc.stdout)

    def test_bad_kind_is_a_usage_error(self):
        self.write(complete("seat", ""))
        self.assertEqual(self.run_cli(self.cont, "--kind", "bogus").returncode, 2)

    def test_no_path_is_a_usage_error(self):
        self.assertEqual(self.run_cli().returncode, 2)

class RosterFileTests(LintCase):
    """`- Roster file: <path>` in the Roster section: the lint parses that file with `roster.parse`."""

    def roster_cont(self, roster_text, line=True):
        rost = os.path.join(self.tmp, "roster")
        if roster_text is not None:
            with open(rost, "w", encoding="utf-8") as fh:
                fh.write(roster_text)
        body = ("- Roster file: `%s`\n" % rost) if line else ""
        self.write(complete("orchestrator", "").replace("## Roster\n", "## Roster\n\n" + body, 1))

    def test_lint_roster_file_ok(self):
        self.roster_cont("orchestrator name=o terminal=t1\nseat name=a from=a\n")
        proc = self.run_cli(self.cont, "--kind", "orchestrator")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_lint_roster_file_error_names_line(self):
        self.roster_cont("orchestrator name=o\nbogus row\n")
        proc = self.run_cli(self.cont, "--kind", "orchestrator")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Roster file: roster line 2:", proc.stdout)

    def test_lint_old_roster_section_still_ok(self):
        self.roster_cont(None, line=False)
        proc = self.run_cli(self.cont, "--kind", "orchestrator")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_template_roster_hint_names_the_file(self):
        hint = dict(continuation.ORCHESTRATOR_SECTIONS)["Roster"]
        self.assertIn("Roster file:", hint)
        self.assertIn("orch-roster", hint)


class ReviewFixTests(LintCase):
    def test_backticked_path_with_spaces_is_one_path(self):
        self.assertEqual(continuation.absolute_paths("see `/tmp/My Dir/x.log` and /a/b"), ["/tmp/My Dir/x.log", "/a/b"])
        spaced = os.path.join(self.tmp, "My Dir", "x.log")
        os.makedirs(os.path.dirname(spaced))
        open(spaced, "w").close()
        self.write(complete("seat", "See `%s`." % spaced))
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_multiple_line_suffix_and_glued_separators(self):
        self.assertEqual(continuation.absolute_paths("/r/a.py:12:5 /etc/hosts,/etc/passwd /usr/bin/ls\u2014x"),
                         ["/r/a.py", "/etc/hosts", "/etc/passwd", "/usr/bin/ls"])

    def test_unterminated_comment_is_not_content(self):
        text = complete("seat", "").replace("Body for in flight. \n", "<!-- hint left behind\n")
        self.assertIn("empty section: In flight", continuation.lint(text, "seat"))

    def test_second_empty_duplicate_heading_fails(self):
        text = complete("seat", "") + "\n## Dead ends\n\n"
        self.assertIn("empty section: Dead ends", continuation.lint(text, "seat"))

    def test_heading_inside_a_fence_is_not_a_heading(self):
        text = complete("seat", "").replace("## Next step\n", "## Notes\n\n```\n## Next step\n```\n")
        problems = continuation.lint(text, "seat")
        self.assertIn("missing heading: Next step", problems)
        fenced = complete("seat", "").replace("Body for traps. \n", "```\n## Blocked\n```\n")
        self.assertEqual(continuation.lint(fenced, "seat"), [])

    def test_directory_and_unreadable_file_are_one_line_failures(self):
        proc = self.run_cli(self.tmp)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        self.write(complete("seat", ""))
        os.chmod(self.cont, 0)
        self.addCleanup(os.chmod, self.cont, 0o600)
        if os.access(self.cont, os.R_OK):
            self.skipTest("running as a user that can read mode 000")
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        self.assertIn("cannot read", proc.stdout)


def with_body(kind, heading, body, suffix=""):
    """`complete()` with one section's body replaced."""
    parts = ["# Continuation: fixture\n"]
    for h in continuation.required_headings(kind):
        if h == heading:
            parts.append("## %s%s\n\n%s\n" % (h, suffix, body))
        else:
            parts.append("## %s\n\nBody for %s.\n" % (h, h.lower()))
    return "\n".join(parts)


class SizeWarningTests(LintCase):
    def test_state_over_limit_warns_and_still_exits_0(self):
        self.write(with_body("seat", "State", "x" * 9000))
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("OK", proc.stdout)
        warns = [l for l in proc.stdout.splitlines() if l.startswith("WARN")]
        self.assertEqual(len(warns), 1, proc.stdout)
        self.assertTrue(warns[0].startswith("WARN section State is 9002 bytes, over its 8192 limit"), warns[0])
        self.assertTrue(warns[0].endswith("at your next boundary"), warns[0])
        # control: the same file under the limit prints no warning
        self.write(with_body("seat", "State", "x" * 8000))
        self.assertNotIn("WARN", self.run_cli(self.cont).stdout)

    def test_a_body_exactly_at_the_limit_does_not_warn(self):
        self.write(with_body("seat", "State", "x" * 98))  # body is "\\n" + 98 + "\\n" = 100 bytes
        self.assertNotIn("WARN", self.run_cli(self.cont, "--limit", "State=100").stdout)
        self.assertIn("WARN section State is 100 bytes", self.run_cli(self.cont, "--limit", "State=99").stdout)

    def test_under_limits_prints_no_warning(self):
        self.write(complete("seat", "fine"))
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("WARN", proc.stdout)

    def test_next_step_limit_and_override(self):
        self.write(with_body("seat", "Next step", "y" * 4000))
        self.assertIn("WARN section Next step is", self.run_cli(self.cont).stdout)
        proc = self.run_cli(self.cont, "--limit", "Next step=5000")
        self.assertNotIn("WARN", proc.stdout)
        self.assertEqual(proc.returncode, 0)

    def test_unknown_limit_heading_is_usage_error(self):
        self.write(complete("seat", "fine"))
        proc = self.run_cli(self.cont, "--limit", "Foo=1")
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertEqual(self.run_cli(self.cont, "--limit", "State=1").returncode, 0)  # control: a known key is accepted

    def test_limit_not_a_number_exits_2(self):
        self.write(complete("seat", "fine"))
        proc = self.run_cli(self.cont, "--limit", "State=abc")
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertEqual(self.run_cli(self.cont, "--limit", "State=10").returncode, 0)

    def test_limit_non_ascii_digit_exits_2(self):
        self.write(complete("seat", "fine"))
        proc = self.run_cli(self.cont, "--limit", "State=\u00b2")
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)

    def test_limit_zero_exits_2(self):
        self.write(complete("seat", "fine"))
        self.assertEqual(self.run_cli(self.cont, "--limit", "State=0").returncode, 2)
        self.assertEqual(self.run_cli(self.cont, "--limit", "State=-5").returncode, 2)
        self.assertEqual(self.run_cli(self.cont, "--limit", "State=1").returncode, 0)

    def test_suffixed_heading_is_sized(self):
        self.write(with_body("seat", "State", "z" * 9000, suffix=" (as of 17:00)"))
        self.assertIn("WARN section State is", self.run_cli(self.cont).stdout)
        # control: a heading that merely starts with the same letters is not State
        text = with_body("seat", "State", "ok").replace("## Next step", "## Statement\n\n" + "q" * 9000 + "\n\n## Next step")
        self.write(text)
        self.assertNotIn("WARN", self.run_cli(self.cont).stdout)

    def test_two_state_sections_are_summed(self):
        text = with_body("seat", "State", "a" * 5000) + "\n## State (older)\n\n" + "b" * 5000 + "\n"
        self.write(text)
        out = self.run_cli(self.cont).stdout
        self.assertRegex(out, r"WARN section State is 100\d\d bytes", out)
        warns = continuation.size_warnings(text)
        self.assertEqual(len(warns), 1)

    def test_fenced_heading_is_not_a_section(self):
        fence = chr(96) * 3
        text = with_body("seat", "Next step", "intro\n%s\n## State\n%s\n" % (fence, fence) + "n" * 100)
        bodies = continuation.section_bodies(text)
        self.assertEqual([h for h, _ in bodies].count("State"), 1)
        # control: unfenced, the same line is a second State section
        unfenced = with_body("seat", "Next step", "intro\n## State\n" + "n" * 100)
        self.assertEqual([h for h, _ in continuation.section_bodies(unfenced)].count("State"), 2)

    def test_size_is_utf8_bytes(self):
        self.write(with_body("seat", "State", "\u00e9" * 3000))
        out = self.run_cli(self.cont, "--limit", "State=5000").stdout
        self.assertIn("WARN section State is 6002 bytes, over its 5000 limit", out)
        self.assertEqual(len(("\u00e9" * 3000)), 3000)  # control: characters would be under the limit

    def test_failing_lint_still_prints_warnings_after_problems(self):
        text = with_body("seat", "State", "s" * 9000) + "\nSee `/nonexistent/gone/file.txt`.\n"
        self.write(text)
        proc = self.run_cli(self.cont)
        self.assertEqual(proc.returncode, 1)
        lines = proc.stdout.splitlines()
        self.assertTrue(lines[0].startswith("FAIL"))
        problem = [i for i, l in enumerate(lines) if l.startswith("missing path")]
        warn = [i for i, l in enumerate(lines) if l.startswith("WARN section State")]
        self.assertTrue(problem and warn and warn[0] > problem[-1], proc.stdout)

    def test_sizer_that_raises_keeps_exit_0(self):
        import importlib.machinery
        import importlib.util
        import io
        from contextlib import redirect_stdout
        loader = importlib.machinery.SourceFileLoader("lintcli", CLI)
        spec = importlib.util.spec_from_loader("lintcli", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.write(complete("seat", "fine"))

        def boom(*a, **k):
            raise RuntimeError("sizer broke")

        real = mod.continuation.size_warnings
        mod.continuation.size_warnings = boom
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = mod.main([self.cont])
        finally:
            mod.continuation.size_warnings = real
        self.assertEqual(code, 0)
        self.assertIn("OK", buf.getvalue())
        self.assertIn("WARN could not size sections: sizer broke", buf.getvalue())
        # control: unpatched, the same call prints no such line
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(mod.main([self.cont]), 0)
        self.assertNotIn("could not size", buf.getvalue())

    def test_template_hints_name_history(self):
        orch = continuation.template("orchestrator")
        self.assertIn("-history.md", orch)
        self.assertIn("read on demand, not at boot", orch)
        self.assertIn("read on demand only", orch)
        self.assertIn("-history.md", continuation.template("seat"))


class ArchiveTests(LintCase):
    def archive(self, *extra, path=None):
        return self.run_cli("--archive", path or self.cont, *extra)

    def raw(self):
        with open(self.cont, "rb") as fh:
            return fh.read()

    def hist(self):
        with open(continuation.history_path(self.cont), encoding="utf-8") as fh:
            return fh.read()

    def two(self, state="State body one.", nxt="Next body one."):
        return with_body("seat", "State", state).replace("Body for next step.", nxt)

    def test_history_name_rule_with_and_without_md(self):
        self.assertEqual(continuation.history_path("/a/CONTINUATION.md"), "/a/CONTINUATION-history.md")
        self.assertEqual(continuation.history_path("/a/notes"), "/a/notes-history.md")
        self.assertEqual(continuation.history_path("/a/x.md.md"), "/a/x.md-history.md")

    def test_archive_refusal_names_the_way_out_and_a_rename_unblocks_it(self):
        """A history file that starts `# Continuation` (a continuation saved under the history name) is refused. The
        message says how to get out: move it aside, then run --archive again, which starts a new history file."""
        self.write(self.two())
        hist = continuation.history_path(self.cont)
        with open(hist, "w", encoding="utf-8") as fh:
            fh.write("# Continuation\n\nnot a history file\n")
        proc = self.archive("--by", "seat-a")
        self.assertNotEqual(proc.returncode, 0)
        out = proc.stdout + proc.stderr
        self.assertIn("looks like a continuation, not a history file; not appending", out)
        self.assertIn("Move it aside (rename it), then run --archive again: it starts a new history file", out)
        os.rename(hist, hist + ".aside")
        proc = self.archive("--by", "seat-a")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(self.hist().startswith("# History: "))

    def test_archive_creates_history_beside_continuation(self):
        self.write(self.two())
        proc = self.archive("--by", "seat-a")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        hist = os.path.join(self.tmp, "CONTINUATION-history.md")
        self.assertTrue(os.path.exists(hist))
        text = self.hist()
        self.assertTrue(text.startswith("# History: CONTINUATION.md\n"), text)
        self.assertRegex(text, r"\n## Snapshot \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ by seat-a\n")
        self.assertIn("### State\n", text)
        self.assertIn("### Next step\n", text)
        self.assertIn("State body one.", text)
        self.assertIn("archived State (", proc.stdout)
        self.assertIn("keep in State: Past stretches: %s (read on demand, not at boot)" % hist, proc.stdout)

    def test_archive_appends_and_leaves_continuation_untouched(self):
        self.write(self.two())
        before = self.raw()
        self.assertEqual(self.archive().returncode, 0)
        self.write(self.two(state="State body two."))
        before2 = self.raw()
        mtime2 = os.stat(self.cont).st_mtime_ns
        self.assertEqual(self.archive().returncode, 0)
        self.assertEqual(self.raw(), before2)
        self.assertEqual(os.stat(self.cont).st_mtime_ns, mtime2)
        text = self.hist()
        self.assertEqual(text.count("## Snapshot "), 2)
        self.assertLess(text.index("State body one."), text.index("State body two."))
        self.assertNotEqual(before, before2)  # control: the two continuations differ, so two blocks are right
        self.assertIn("by unknown", text)

    def test_archive_twice_is_unchanged(self):
        self.write(self.two())
        self.assertEqual(self.archive().returncode, 0)
        size = os.path.getsize(continuation.history_path(self.cont))
        proc = self.archive()
        self.assertEqual(proc.returncode, 0)
        self.assertIn("unchanged since the last snapshot", proc.stdout)
        self.assertEqual(os.path.getsize(continuation.history_path(self.cont)), size)

    def test_archive_after_edit_appends_again(self):
        self.write(self.two())
        self.archive()
        self.write(self.two(nxt="Next body CHANGED."))
        proc = self.archive()
        self.assertIn("archived State", proc.stdout)
        self.assertEqual(self.hist().count("## Snapshot "), 2)

    def test_archive_truncated_last_block_is_not_unchanged(self):
        self.write(self.two())
        self.archive()
        hist = continuation.history_path(self.cont)
        text = self.hist()
        cut = text[:text.index("<!-- sha256:")]  # the append died before the trailer
        with open(hist, "w", encoding="utf-8") as fh:
            fh.write(cut)
        proc = self.archive()
        self.assertIn("archived State", proc.stdout, proc.stdout)
        self.assertEqual(self.hist().count("## Snapshot "), 2)
        self.assertTrue(self.hist().rstrip().endswith("-->"))
        self.assertEqual(self.archive().returncode, 0)  # control: complete now, so a third run is unchanged
        self.assertEqual(self.hist().count("## Snapshot "), 2)

    def test_archive_missing_section_exits_1_and_writes_nothing(self):
        self.write("# Continuation: x\n\n## State\n\nonly state\n")
        proc = self.archive()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Next step", proc.stdout)
        self.assertFalse(os.path.exists(continuation.history_path(self.cont)))

    def test_archive_demotes_headings_only(self):
        self.write(self.two(state="line\n### own sub-heading\nmore"))
        self.archive()
        text = self.hist()
        self.assertIn("### State\n", text)
        self.assertNotIn("\n## State", text)
        self.assertEqual(text.count("### own sub-heading"), 1)
        self.assertNotIn("#### own sub-heading", text)

    def test_archive_keeps_heading_suffix(self):
        self.write(with_body("seat", "State", "stamped", suffix=" (as of 17:00)"))
        self.archive()
        self.assertIn("### State (as of 17:00)\n", self.hist())

    def test_archive_two_state_sections(self):
        self.write(self.two() + "\n## State (older)\n\nOLDER STATE BODY\n")
        self.archive()
        text = self.hist()
        self.assertIn("### State (older)\n", text)
        self.assertIn("OLDER STATE BODY", text)
        self.assertIn("State body one.", text)

    def test_archive_moving_text_across_the_boundary_changes_the_snapshot(self):
        self.write(self.two(state="A\nB", nxt="C"))
        self.archive()
        self.write(self.two(state="A", nxt="B\nC"))
        proc = self.archive()
        self.assertIn("archived State", proc.stdout, proc.stdout)
        self.assertEqual(self.hist().count("## Snapshot "), 2)

    def test_archive_non_utf8_exits_1_and_writes_nothing(self):
        with open(self.cont, "wb") as fh:
            fh.write(self.two().encode("utf-8") + b"\xff\xfe")
        proc = self.archive()
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(os.path.exists(continuation.history_path(self.cont)))

    def test_archive_a_quoted_snapshot_line_in_a_fence_is_not_the_last_snapshot(self):
        fence = chr(96) * 3
        self.write(self.two(state="quoted:\n%s\n## Snapshot 2000-01-01T00:00:00Z by x\n## Other\n%s" % (fence, fence)))
        self.assertEqual(self.archive().returncode, 0)
        # the fenced lines are archived whole (a fence-blind parser would cut State at the quoted heading)
        self.assertIn("## Snapshot 2000-01-01T00:00:00Z by x\n## Other\n", self.hist())
        out = self.archive()
        self.assertIn("unchanged since the last snapshot", out.stdout, out.stdout)
        self.assertEqual(self.hist().count("by unknown\n"), 1)

    def test_archive_text_after_the_trailer_means_the_last_block_is_not_complete(self):
        self.write(self.two())
        self.archive()
        with open(continuation.history_path(self.cont), "a", encoding="utf-8") as fh:
            fh.write("hand-written note\n")
        proc = self.archive()
        self.assertIn("archived State", proc.stdout, proc.stdout)

    def test_archive_hash_separates_the_two_bodies(self):
        # "A" + "B\n" and "AB" + "\n" concatenate to the same text; only a separator tells them apart.
        self.write("# C\n\n## State\nA\n## Next step\nB\n")
        self.assertEqual(self.archive().returncode, 0)
        self.write("# C\n\n## State\nAB\n## Next step\n\n")
        proc = self.archive()
        self.assertIn("archived State", proc.stdout, proc.stdout)

    def test_archive_heading_only_change_is_archived(self):
        self.write(with_body("seat", "State", "same body"))
        self.archive()
        self.write(with_body("seat", "State", "same body", suffix=" (as of 18:00)"))
        proc = self.archive()
        self.assertIn("archived State", proc.stdout, proc.stdout)
        self.assertIn("### State (as of 18:00)\n", self.hist())

    def test_archive_torn_multibyte_tail_heals(self):
        self.write(self.two())
        with open(continuation.history_path(self.cont), "wb") as fh:
            fh.write(b"# History: CONTINUATION.md\n\n## Snapshot 2026 by x\n\n### State\n\xc3")
        proc = self.archive()
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("archived State", proc.stdout)

    def test_archive_unwritable_directory_fails_cleanly(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        self.write(self.two())
        os.chmod(self.tmp, 0o555)
        self.addCleanup(os.chmod, self.tmp, 0o755)
        proc = self.archive()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("cannot write the history file", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)

    def test_archive_prints_an_absolute_history_path_for_a_relative_argument(self):
        self.write(self.two())
        proc = subprocess.run([sys.executable, CLI, "--archive", "CONTINUATION.md"], capture_output=True, text=True,
                              cwd=self.tmp, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        hist = os.path.join(self.tmp, "CONTINUATION-history.md")
        self.assertIn("keep in State: Past stretches: %s (" % hist, proc.stdout)
        again = subprocess.run([sys.executable, CLI, "--archive", "CONTINUATION.md"], capture_output=True, text=True,
                               cwd=self.tmp, timeout=30)
        self.assertIn("unchanged since the last snapshot: %s" % hist, again.stdout)

    def test_a_hand_appended_section_after_the_last_snapshot_keeps_it_unchanged(self):
        # The skill text moves a retired seat's Roster line into the history file under its own `## ` heading.
        self.write(self.two())
        self.archive()
        with open(continuation.history_path(self.cont), "a", encoding="utf-8") as fh:
            fh.write("\n## Retired seats (2026-11-23)\n\n- seat-a: workspace archived\n")
        proc = self.archive()
        self.assertIn("unchanged since the last snapshot", proc.stdout, proc.stdout)
        # control: the same line appended inside the snapshot block (no heading) is a torn block, so it re-archives
        with open(continuation.history_path(self.cont), "w", encoding="utf-8") as fh:
            fh.write(self.hist().split("\n## Retired seats")[0] + "\n- seat-a: loose line\n")
        self.assertIn("archived State", self.archive().stdout)

    def test_archive_rejects_limit_kind_and_an_empty_by(self):
        self.write(self.two())
        self.assertEqual(self.archive("--limit", "State=5").returncode, 2)
        self.assertEqual(self.archive("--kind", "orchestrator").returncode, 2)
        self.assertEqual(self.archive("--by", "").returncode, 2)
        self.assertEqual(self.archive("--by", "me").returncode, 0)  # control: the plain form works

    def test_archive_by_with_newline_exits_2(self):
        self.write(self.two())
        proc = self.archive("--by", "a\nb")
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(os.path.exists(continuation.history_path(self.cont)))

    def test_by_without_archive_is_a_usage_error(self):
        self.write(self.two())
        self.assertEqual(self.run_cli(self.cont, "--by", "x").returncode, 2)

    def test_archive_refuses_a_history_file_that_is_a_continuation(self):
        self.write(self.two())
        with open(continuation.history_path(self.cont), "w", encoding="utf-8") as fh:
            fh.write("# Continuation: not a history\n")
        before = self.hist()
        proc = self.archive()
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.hist(), before)

    def test_archive_appends_a_blank_line_after_a_file_without_a_final_newline(self):
        self.write(self.two())
        with open(continuation.history_path(self.cont), "w", encoding="utf-8") as fh:
            fh.write("# History: CONTINUATION.md\nhand note")
        self.archive()
        self.assertIn("hand note\n\n## Snapshot ", self.hist())

    def test_snapshot_function_returns_history_status_and_sizes(self):
        import datetime
        self.write(self.two())
        now = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
        hist, status, state_bytes, next_bytes = continuation.snapshot(self.cont, "w", now)
        self.assertEqual((hist, status), (continuation.history_path(self.cont), "archived"))
        self.assertGreater(state_bytes, 0)
        self.assertGreater(next_bytes, 0)
        self.assertIn("## Snapshot 2026-01-02T03:04:05Z by w\n", self.hist())


if __name__ == "__main__":
    unittest.main()
