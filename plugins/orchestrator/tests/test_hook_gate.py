"""Tests for the hooks' `gate.sh` files: which sessions start a hook's python. Each runs under `sh` and, when it is
installed, `dash` (the Linux container's `/bin/sh`)."""
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
CORE_GATE = os.path.join(PLUGINS, "orchestrator", "hooks", "gate.sh")
PARADEV_GATE = os.path.join(PLUGINS, "orchestrator-paradev", "hooks", "gate.sh")
SHELLS = [s for s in ("sh", "dash") if shutil.which(s)]
SID = "11111111-2222-3333-4444-555555555555"
PLANTED = "import os, sys\nopen(os.environ['SENTINEL'], 'w').write(sys.stdin.read())\nprint('ran')\n"

import sys
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
from orchlib import config

OPTION_CASES = ["true", "True", "TRUE", " true ", "\ttrue\n", "false", "False", "", "yes", "1", "untrue"]


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)
        self.script = os.path.join(self.tmp, "planted.py")
        self.sentinel = os.path.join(self.tmp, "sentinel")
        with open(self.script, "w") as fh:
            fh.write(PLANTED)

    def run_gate(self, shell, gate, *args, env=None, stdin="payload"):
        full = {"PATH": os.environ["PATH"], "SENTINEL": self.sentinel}
        full.update(env or {})
        return subprocess.run([shell, gate] + list(args), input=stdin, capture_output=True, text=True, env=full,
                              timeout=30)

    def mark(self, sid=SID):
        os.makedirs(os.path.join(self.data, "active"), exist_ok=True)
        open(os.path.join(self.data, "active", sid), "w").close()

    def ran(self):
        return os.path.exists(self.sentinel)

    def env(self, **extra):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CODE_SESSION_ID": SID}
        env.update(extra)
        return env

    def each(self, fn):
        for shell in SHELLS:
            if os.path.exists(self.sentinel):
                os.remove(self.sentinel)
            with self.subTest(shell=shell):
                fn(shell)


class CoreGateTests(GateCase):
    def test_marked_runs_script(self):
        self.mark()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env())
            self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "ran"))
            self.assertTrue(self.ran())
        self.each(go)

    def test_unmarked_exits_0_without_python(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env())
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
            self.assertFalse(self.ran())
        self.each(go)

    def test_stdin_reaches_script(self):
        self.mark()

        def go(shell):
            self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env(), stdin="hello-json")
            with open(self.sentinel) as fh:
                self.assertEqual(fh.read(), "hello-json")
        self.each(go)

    def test_state_runs_when_watched(self):
        os.makedirs(os.path.join(self.data, "watch", SID))

        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertTrue(self.ran())
        self.each(go)

    def test_state_runs_when_marked(self):
        self.mark()

        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertTrue(self.ran())
        self.each(go)

    def test_state_unwatched_unmarked_exits_0(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(self.ran())
        self.each(go)

    def test_a_watch_of_another_session_does_not_run_state(self):
        os.makedirs(os.path.join(self.data, "watch", "other-session"))

        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertFalse(self.ran())
        self.each(go)

    def test_missing_session_env_fails_open(self):
        def go(shell):
            self.run_gate(shell, CORE_GATE, "marked", self.script, env={"CLAUDE_PLUGIN_DATA": self.data})
            self.assertTrue(self.ran())
        self.each(go)

    def test_missing_data_env_fails_open(self):
        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env={"CLAUDE_CODE_SESSION_ID": SID})
            self.assertTrue(self.ran())
        self.each(go)

    def test_malformed_session_id_fails_open(self):
        for bad in ("a/b", "a b", "a" * 65):
            def go(shell, bad=bad):
                self.run_gate(shell, CORE_GATE, "marked", self.script,
                              env=self.env(CLAUDE_CODE_SESSION_ID=bad))
                self.assertTrue(self.ran(), bad)
            self.each(go)

    def test_a_64_character_session_id_is_gated(self):
        sid = "a" * 64

        def go(shell):
            self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env(CLAUDE_CODE_SESSION_ID=sid))
            self.assertFalse(self.ran())
        self.each(go)

    def test_unknown_mode_exits_0(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "nonsense", self.script, env=self.env())
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(self.ran())
        self.each(go)

    def test_seam_runs_for_marked_or_option(self):
        def go(shell):
            self.run_gate(shell, CORE_GATE, "seam", self.script, env=self.env())
            self.assertFalse(self.ran())
            self.run_gate(shell, CORE_GATE, "seam", self.script,
                          env=self.env(CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS="true"))
            self.assertTrue(self.ran())
        self.each(go)

    def test_option_matrix_agrees_with_config_bool(self):
        for value in OPTION_CASES:
            want = config._bool(value) is True
            for shell in SHELLS:
                if os.path.exists(self.sentinel):
                    os.remove(self.sentinel)
                self.run_gate(shell, CORE_GATE, "seam", self.script,
                              env=self.env(CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS=value))
                self.assertEqual(self.ran(), want, "%r under %s" % (value, shell))


class ParadevGateTests(GateCase):
    def layout(self, core_name, paradev_name, mark=True, core_exists=True):
        base = os.path.join(self.tmp, "plugins", "data")
        core = os.path.join(base, core_name)
        paradev = os.path.join(base, paradev_name)
        os.makedirs(paradev)
        if core_exists:
            os.makedirs(os.path.join(core, "active"))
            if mark:
                open(os.path.join(core, "active", SID), "w").close()
        return paradev

    def go(self, paradev, expect_run):
        def go(shell):
            self.run_gate(shell, PARADEV_GATE, "marked", self.script,
                          env={"CLAUDE_PLUGIN_DATA": paradev, "CLAUDE_CODE_SESSION_ID": SID})
            self.assertEqual(self.ran(), expect_run)
        self.each(go)

    def test_paradev_gate_reads_core_marker(self):
        self.go(self.layout("orchestrator-mkt", "orchestrator-paradev-mkt"), True)

    def test_paradev_gate_unmarked_session_does_not_run(self):
        self.go(self.layout("orchestrator-mkt", "orchestrator-paradev-mkt", mark=False), False)

    def test_paradev_gate_inline_layout(self):
        self.go(self.layout("orchestrator-inline", "orchestrator-paradev-inline", mark=False), False)

    def test_paradev_inline_beside_installed_core_fails_open(self):
        base = os.path.join(self.tmp, "plugins", "data")
        os.makedirs(os.path.join(base, "orchestrator-mkt", "active"))
        paradev = os.path.join(base, "orchestrator-paradev-inline")
        os.makedirs(paradev)
        self.go(paradev, True)

    def test_paradev_gate_no_core_active_dir_fails_open(self):
        self.go(self.layout("orchestrator-mkt", "orchestrator-paradev-mkt", core_exists=False), True)

    def test_paradev_gate_unknown_layout_fails_open(self):
        paradev = os.path.join(self.tmp, "somewhere", "elsewhere")
        os.makedirs(paradev)
        self.go(paradev, True)


if __name__ == "__main__":
    unittest.main()
