"""Tests for the superset row `orch-prereqs` prints: login state and version. The CLI is a stub on PATH, never the real one."""
import contextlib
import io
import os
import shutil
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import prereqs  # noqa: E402 -- the import needs the lib path inserted above


class SupersetRow(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.env = {"PATH": self.bin + os.pathsep + "/usr/bin:/bin", "HOME": self.tmp}

    def stub(self, body, name="superset"):
        path = os.path.join(self.bin, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def row(self, plugins=()):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            prereqs.check_superset(self.env, set(plugins))
        return out.getvalue().strip()

    # A stub that answers `auth whoami` with `whoami_rc` and `--version` with `version`.
    def cli(self, whoami_rc=0, version="paradev 2.0.15", version_rc=0, extra=""):
        self.stub(extra + 'case "$1 $2" in\n"auth whoami") exit %d;;\nesac\n'
                  'case "$1" in --version) echo "%s"; exit %d;; esac\nexit 0' % (whoami_rc, version, version_rc))

    def test_logged_in_shows_version(self):
        self.cli()
        self.assertEqual(self.row(), "ok superset found superset 2.0.15")

    def test_logged_out_is_missing_with_the_login_command(self):  # the planted violation for the login check
        self.cli(whoami_rc=1)
        got = self.row()
        self.assertTrue(got.startswith("missing superset not logged in, or the login could not be verified; run: superset auth login"), got)

    def test_logged_out_is_missing_even_without_the_preset(self):
        self.cli(whoami_rc=1)
        self.assertTrue(self.row(plugins=()).startswith("missing superset"))

    def test_login_command_names_the_binary_found(self):
        self.cli(whoami_rc=1)
        os.rename(os.path.join(self.bin, "superset"), os.path.join(self.bin, "paradev"))
        self.assertIn("run: paradev auth login", self.row())

    def test_api_key_form_counts_as_logged_in(self):
        # The stub is logged in only when an API key is in the environment, as the real CLI reports it.
        self.stub('if [ "$1 $2" = "auth whoami" ]; then [ -n "$PARADEV_API_KEY" ] && exit 0; exit 1; fi\n'
                  'if [ "$1" = "--version" ]; then echo 2.0.15; fi\nexit 0')
        self.assertTrue(self.row().startswith("missing superset"))
        self.env["PARADEV_API_KEY"] = "sk_live_stub"
        self.assertEqual(self.row(), "ok superset found superset 2.0.15")

    def test_the_check_never_logs_in_or_out(self):
        log = os.path.join(self.tmp, "calls")
        self.cli(extra='echo "$@" >> %s\n' % log)
        self.row()
        with open(log, encoding="utf-8") as fh:
            calls = fh.read().splitlines()
        self.assertEqual(sorted(calls), ["--version", "auth whoami"])

    def test_whoami_output_never_reaches_the_row(self):
        self.stub('if [ "$1 $2" = "auth whoami" ]; then echo "Pat Example org-marker-7"; exit 0; fi\nexit 0')
        got = self.row()
        self.assertNotIn("Pat", got)
        self.assertNotIn("org-marker-7", got)

    def test_failed_version_read_does_not_fail_the_check(self):
        self.cli(version="", version_rc=1)
        self.assertEqual(self.row(), "ok superset found superset")

    def test_version_without_a_number_is_not_shown(self):
        self.cli(version="no idea")
        self.assertEqual(self.row(), "ok superset found superset")

    def test_whoami_timeout_is_reported_not_raised(self):
        self.stub('if [ "$1" = auth ]; then exec sleep 5; fi\nexit 0')
        old, prereqs.TIMEOUT = prereqs.TIMEOUT, 1
        self.addCleanup(setattr, prereqs, "TIMEOUT", old)
        got = self.row()
        self.assertTrue(got.startswith("missing superset"), got)
        self.assertIn("timed out", got)

    def test_unrunnable_cli_is_reported_not_raised(self):
        path = os.path.join(self.bin, "superset")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/nonexistent/interpreter\n")
        os.chmod(path, 0o755)
        got = self.row()
        self.assertTrue(got.startswith("missing superset"), got)
        self.assertIn("could not be run", got)

    def test_absent_cli_rows_are_unchanged(self):
        self.assertTrue(self.row().startswith("n/a superset"))
        self.assertTrue(self.row(plugins=("orchestrator-paradev",)).startswith("missing superset"))


if __name__ == "__main__":
    unittest.main()
