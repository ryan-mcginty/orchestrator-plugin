"""Tests for the status-line snippet `orch-questions snippet` prints.

The snippet is POSIX `sh` and is run here as `sh` in a subprocess, from a scratch cwd, with HOME and CLAUDE_CONFIG_DIR
in a scratch dir. The one property that matters: it can never change what the status-line script prints or its exit
status, whatever the count does.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-questions")
SEP = " · "
ROW = "ask:auto (/orch-ask-mode)"
HERE_LINE = ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1"


class SnippetCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.cfg = os.path.join(self.tmp, "cfg")
        self.root = os.path.join(self.tmp, "root")
        self.cwd = os.path.join(self.tmp, "cwd")
        for d in (self.home, os.path.join(self.cfg, "plugins"), self.root, self.cwd):
            os.makedirs(d)
        with open(os.path.join(self.cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        dom = os.path.join(self.root, "effort")
        os.makedirs(os.path.join(dom, "questions", "open"))
        with open(os.path.join(dom, "ORCHESTRATOR"), "w") as fh:
            fh.write("orch\nstate: online\nsession: s1\n")
        open(os.path.join(dom, "questions", "open", "q-20261122T000001.000001Z-1-aaaaaaaa.json"), "w").close()
        self.install(os.path.join(PLUGIN))

    def install(self, install_path, scope="user", key="orchestrator@some-marketplace"):
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"version": 2, "plugins": {key: [{"scope": scope, "installPath": install_path}]}}, fh)

    def snippet(self, *args):
        proc = subprocess.run([sys.executable, CLI, "snippet"] + list(args), capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def run_script(self, snippet, payload=None, prefix="", path=None, cwd=None):
        """A status-line script: read stdin into `input`, print `A` with no newline, then the snippet."""
        script = os.path.join(self.tmp, "status.sh")
        with open(script, "w") as fh:
            fh.write(prefix + "input=$(cat)\nprintf 'A'\n" + snippet)
        env = {"HOME": self.home, "CLAUDE_CONFIG_DIR": self.cfg, "PATH": path or os.environ["PATH"]}
        return subprocess.run(["/bin/sh", script], input=json.dumps(payload or {"session_id": "s1"}),
                              capture_output=True, text=True, timeout=60, env=env, cwd=cwd or self.cwd)

    def plant(self, body):
        """A copy of the plugin whose orch-questions is `body` (a Python script), as the installed plugin."""
        copy = os.path.join(self.tmp, "planted")
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(PLUGIN, copy, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        path = os.path.join(copy, "bin", "orch-questions")
        with open(path, "w") as fh:
            fh.write("#!/usr/bin/env python3\n" + body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.install(copy)


class SnippetTests(SnippetCase):
    def test_here_prints_newline_and_segment(self):
        proc = self.run_script(self.snippet("--payload-var", "input", "--leading-newline"))
        self.assertEqual((proc.returncode, proc.stdout), (0, "A\n" + HERE_LINE))

    def test_trailing_newline_form(self):
        proc = self.run_script(self.snippet("--payload-var", "input"))
        self.assertEqual((proc.returncode, proc.stdout), (0, "A" + HERE_LINE + "\n"))

    def test_reads_stdin_without_payload_var(self):
        script = os.path.join(self.tmp, "bare.sh")
        with open(script, "w") as fh:
            fh.write("printf 'A'\n" + self.snippet("--leading-newline"))
        proc = subprocess.run(["/bin/sh", script], input=json.dumps({"session_id": "s1"}), capture_output=True,
                              text=True, timeout=60, cwd=self.cwd,
                              env={"HOME": self.home, "CLAUDE_CONFIG_DIR": self.cfg, "PATH": os.environ["PATH"]})
        self.assertEqual((proc.returncode, proc.stdout), (0, "A\n" + HERE_LINE))

    def test_properties_of_the_text(self):
        text = self.snippet("--payload-var", "input")
        self.assertIn("python3 -I -c", text)
        self.assertIn("signal.alarm(2)", text)
        self.assertNotIn("/.claude/plugins/cache", text)  # never names a cache folder
        self.assertNotRegex(text, r"(^|[\s;|(])orch-questions\s")  # never calls the command by bare name
        self.assertTrue(text.rstrip().endswith("true"))

    def test_bad_payload_var_is_bad_input(self):
        for bad in ("a b", "1x", "x;y", "$x", ""):
            with self.subTest(bad):
                proc = subprocess.run([sys.executable, CLI, "snippet", "--payload-var", bad], capture_output=True,
                                      text=True, timeout=60)
                self.assertEqual(proc.returncode, 2)

    # --- the segment is dropped, the script is untouched ---------------------------------------------------

    def assert_only_a(self, proc, label):
        self.assertEqual((proc.returncode, proc.stdout), (0, "A"), "%s: %r" % (label, proc.stderr))

    def test_failures_print_exactly_a(self):
        text = self.snippet("--payload-var", "input", "--leading-newline")
        self.assertEqual(self.run_script(text).stdout, "A\n" + HERE_LINE)  # control for every row below
        os.unlink(os.path.join(self.cfg, "plugins", "installed_plugins.json"))
        self.assert_only_a(self.run_script(text), "no installed_plugins.json")
        self.install(os.path.join(self.tmp, "missing-dir"))
        self.assert_only_a(self.run_script(text), "installPath names a missing dir")
        self.install(PLUGIN, scope="project")
        self.assert_only_a(self.run_script(text), "no user-scope entry")
        self.install(PLUGIN, key="some-other-plugin@mp")
        self.assert_only_a(self.run_script(text), "no orchestrator entry")
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
            fh.write("{truncated")
        self.assert_only_a(self.run_script(text), "unreadable installed_plugins.json")
        self.plant("import sys\nprint('x')\nsys.exit(3)\n")
        self.assert_only_a(self.run_script(text), "count prints then exits 3")
        self.plant("print('x')\nraise UnicodeEncodeError('ascii', 'x', 0, 1, 'cannot encode')\n")
        self.assert_only_a(self.run_script(text), "count prints then raises")
        self.plant("import time\ntime.sleep(30)\n")
        proc = self.run_script(text)  # the 2 s alarm ends it
        self.assert_only_a(proc, "count hangs")

    def test_no_python3_prints_exactly_a(self):
        text = self.snippet("--payload-var", "input", "--leading-newline")
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        os.symlink(shutil.which("cat"), os.path.join(bindir, "cat"))
        self.assert_only_a(self.run_script(text, path=bindir), "no python3 on PATH")
        os.symlink(sys.executable, os.path.join(bindir, "python3"))  # control: with python3 it works again
        self.assertEqual(self.run_script(text, path=bindir).stdout, "A\n" + HERE_LINE)

    def test_nothing_open_prints_exactly_a(self):
        os.unlink(os.path.join(self.root, "effort", "questions", "open", "q-20261122T000001.000001Z-1-aaaaaaaa.json"))
        text = self.snippet("--payload-var", "input", "--leading-newline")
        # a pane that is not the orchestrator's: no row, no bytes, so the `[ -n "$orch_seg" ]` branch stays tested
        self.assert_only_a(self.run_script(text, payload={"session_id": "other"}), "nothing open, not here")
        proc = self.run_script(text)  # control: the orchestrator's own pane prints its row
        self.assertEqual((proc.returncode, proc.stdout), (0, "A\n" + ROW))

    def test_set_e_does_not_trip(self):
        text = self.snippet("--payload-var", "input", "--leading-newline")
        proc = self.run_script(text, prefix="set -e\n")
        self.assertEqual((proc.returncode, proc.stdout), (0, "A\n" + HERE_LINE))
        os.unlink(os.path.join(self.cfg, "plugins", "installed_plugins.json"))
        self.assert_only_a(self.run_script(text, prefix="set -e\n"), "set -e, no installed_plugins.json")
        self.plant("import sys\nsys.exit(3)\n")
        self.assert_only_a(self.run_script(text, prefix="set -e\n"), "set -e, count exits 3")
        self.assert_only_a(self.run_script(text, prefix="set -eu\n"), "set -eu, count exits 3")

    def test_script_exit_status_is_untouched(self):
        text = self.snippet("--payload-var", "input")
        self.plant("import sys\nsys.exit(3)\n")
        script = os.path.join(self.tmp, "status2.sh")
        with open(script, "w") as fh:
            fh.write("input=$(cat)\n" + text + "\nexit 7\n")
        proc = subprocess.run(["/bin/sh", script], input="{}", capture_output=True, text=True, timeout=60,
                              env={"HOME": self.home, "CLAUDE_CONFIG_DIR": self.cfg, "PATH": os.environ["PATH"]})
        self.assertEqual(proc.returncode, 7)  # the script's own status, not the snippet's

    def test_script_ending_with_the_snippet_exits_zero(self):
        # The snippet is the last command, so its status is the script's: a failed count must not make it non-zero
        # (a non-zero exit blanks the whole status line).
        text = self.snippet("--payload-var", "input")
        for label, body in (("exit 3", "import sys\nsys.exit(3)\n"), ("raise", "raise RuntimeError('x')\n")):
            with self.subTest(label):
                self.plant(body)
                script = os.path.join(self.tmp, "last.sh")
                with open(script, "w") as fh:
                    fh.write("input=$(cat)\nprintf 'A'\n" + text)
                proc = subprocess.run(["/bin/sh", script], input="{}", capture_output=True, text=True, timeout=60,
                                      env={"HOME": self.home, "CLAUDE_CONFIG_DIR": self.cfg,
                                           "PATH": os.environ["PATH"]})
                self.assertEqual((proc.returncode, proc.stdout), (0, "A"))

    def test_shadow_module_in_the_session_folder_is_not_imported(self):
        marker = os.path.join(self.tmp, "shadow-ran")
        for name in ("json.py", "os.py", "re.py", "runpy.py", "signal.py", "sys.py"):
            with open(os.path.join(self.cwd, name), "w") as fh:
                fh.write("open(%r, 'a').write('repo %s executed\\n')\nraise ImportError('not the stdlib')\n" % (marker, name))
        text = self.snippet("--payload-var", "input", "--leading-newline")
        proc = self.run_script(text)
        self.assertEqual((proc.returncode, proc.stdout), (0, "A\n" + HERE_LINE))
        self.assertFalse(os.path.exists(marker), "a repo file was imported by the status line")
        # control: the same snippet without -I does import the repo's file (so the probe can fire)
        unsafe = text.replace("python3 -I -c", "python3 -c")
        self.assertNotEqual(unsafe, text)
        proc = self.run_script(unsafe)
        self.assertTrue(os.path.exists(marker), "control: without -I the shadow module should have run")
        self.assertEqual(proc.stdout, "A")


if __name__ == "__main__":
    unittest.main()
