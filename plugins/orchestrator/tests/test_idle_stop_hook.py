"""The idle-stop check through `hooks/prose_ask.py` run as a subprocess: one line at most, the prose-ask warning first,
exit 0 and no `decision` on every path."""
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_prose_ask_hook as prose  # module import, so unittest does not collect its classes twice

from orchlib import config, idlestop

PLUGIN = os.path.dirname(HERE)
ISSUE = "I'll start slice A and write the dispatch for B alongside it."
BOTH = prose.ASK + "\n" + ISSUE


def stop(message=ISSUE, **extra):
    return prose.stop(message, background_tasks=[], session_crons=[], **extra)


class Case(prose.HookCase):
    def setUp(self):
        super().setUp()
        self.env["PATH"] = os.pathsep.join([os.path.dirname(sys.executable), "/bin", "/usr/bin"])
        self.idle = os.path.join(self.data, "prose-ask", idlestop.LOG_NAME)
        sessions = os.path.join(self.data, "sessions")
        os.makedirs(sessions)
        with open(os.path.join(sessions, prose.SESSION + ".json"), "w") as fh:
            json.dump({"session": prose.SESSION, "prompt_at": "2026-01-01T00:00:00Z"}, fh)

    def stopped(self):
        if not os.path.exists(self.idle):
            return []
        with open(self.idle, encoding="utf-8") as fh:
            return [ln["stopped"] for ln in map(json.loads, fh) if "stopped" in ln]

    def said(self, data, env=None, hook=prose.HOOK):
        out = self.run_hook(data, env=env, hook=hook, stdout=None)
        if not out:
            return None
        obj = json.loads(out)  # one object, or this raises
        self.assertEqual(set(obj), {"systemMessage"})
        return obj["systemMessage"]


class HookTests(Case):
    def test_it_warns_in_one_line(self):
        self.assertIn("Idle-stop check", self.said(stop()))
        self.assertEqual(self.stopped(), ["warned"])

    def test_after_a_prose_ask_warning_it_only_logs(self):
        self.judge("ASK")
        self.assertIn("Prose-ask check", self.said(stop(BOTH)))
        self.assertEqual(self.stopped(), ["prose-ask"])

    def test_each_option_switches_only_its_own_check(self):
        self.judge("ASK")
        off = dict(self.env, **{config.PROSE_ASK_VAR: "false"})
        self.assertIn("Idle-stop check", self.said(stop(BOTH), env=off))
        self.assertFalse(self.judge_called())
        off = dict(self.env, **{idlestop.OPTION_VAR: "off"})
        self.assertIn("Prose-ask check", self.said(stop(BOTH), env=off))
        self.assertEqual(self.stopped(), ["warned"])

    def test_the_judges_child_runs_neither(self):
        env = dict(self.env, ORCH_PROSE_ASK_JUDGE="1")
        self.assertIsNone(self.said(stop(), env=env))
        self.assertEqual(self.stopped(), [])

    def test_bad_input_prints_nothing(self):
        for data in ("{", "[]", json.dumps(stop(session="../x"))):
            self.assertIsNone(self.said(data), data)

    def test_a_failing_ps_prints_nothing(self):
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "ps"), "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(bin_dir, "ps"), 0o755)
        env = dict(self.env, PATH=bin_dir + os.pathsep + self.env["PATH"])
        self.assertIsNone(self.said(stop(), env=env))
        self.assertEqual(self.stopped(), ["ps"])


class SecondCheckFailsTests(Case):
    """The new check replaced in a copy of the plugin: what the first check said stays on stdout."""

    def copy(self, body):
        root = os.path.join(self.tmp, "plugin")
        shutil.copytree(PLUGIN, root, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        with open(os.path.join(root, "lib", "orchlib", "idlestop.py"), "a") as fh:
            fh.write("\n\ndef decide(*a, **k):\n    %s\n" % body)
        return os.path.join(root, "hooks", "prose_ask.py")

    def test_it_raising_keeps_the_first_line(self):
        self.judge("ASK")
        hook = self.copy("raise SystemExit(7)")
        self.assertIn("Prose-ask check", self.said(stop(BOTH), env=dict(self.env, CLAUDE_PLUGIN_ROOT=""), hook=hook))

    def test_it_hanging_past_the_hooks_timeout_keeps_the_first_line(self):
        self.judge("ASK")
        hook = self.copy("import time; time.sleep(60)")
        env = dict(self.env, CLAUDE_PLUGIN_ROOT="")
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            subprocess.run([sys.executable, hook], input=json.dumps(stop(BOTH)).encode(), capture_output=True,
                           timeout=8, env=env)
        self.assertIn(b"Prose-ask check", caught.exception.stdout or b"")

    def test_the_first_check_raising_does_not_stop_the_second(self):
        root = os.path.join(self.tmp, "plugin")
        shutil.copytree(PLUGIN, root, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        with open(os.path.join(root, "lib", "orchlib", "proseask.py"), "a") as fh:
            fh.write("\n\ndef decide(*a, **k):\n    raise RuntimeError('x')\n")
        env = dict(self.env, CLAUDE_PLUGIN_ROOT="")
        self.assertIn("Idle-stop check", self.said(stop(), env=env, hook=os.path.join(root, "hooks", "prose_ask.py")))


if __name__ == "__main__":
    unittest.main()
