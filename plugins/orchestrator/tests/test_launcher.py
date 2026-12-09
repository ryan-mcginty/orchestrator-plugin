"""Unit tests for the orchestrator-paradev `launcher` module: the launcher's model check and the launch budget that
`orch-reseat` and `orch-seat-reseat` share. The launch command is a stub script run by this Python, so no `superset`
is needed or reached."""
import os
import shutil
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev", "lib")
sys.path.insert(0, LIB)

import launcher
from paradevws import Stop

STUB = textwrap.dedent(r'''
    import json, os, sys
    mode = os.environ.get("LAUNCHER_STUB", "reject")
    model = sys.argv[sys.argv.index("--model") + 1]
    if mode == "creates":
        print(json.dumps({"kind": "terminal", "sessionId": "term-probe", "label": "Claude"}))
        sys.exit(0)
    sys.stderr.write('Error: Unsupported model "%s" for Claude. Choose one of: haiku, claude-opus-5-5, claude-test-1.\n'
                     % model)
    sys.exit(1)
''')


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stub = os.path.join(self.tmp, "stub.py")
        with open(self.stub, "w") as fh:
            fh.write(STUB)
        self.addCleanup(os.environ.pop, "LAUNCHER_STUB", None)

    def launch(self, model):
        return [sys.executable, self.stub, "agents", "create", "--workspace", "ws-1", "--local", "--agent", "claude",
                "--model", model, "--prompt", "Read x and follow it.", "--json"]

    def test_prefixed_id_refused_with_plain_hint(self):
        with self.assertRaises(Stop) as caught:
            launcher.refuse_prefixed("us.anthropic.claude-opus-5-5-v1:0")
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("did you mean `claude-opus-5-5`?", str(caught.exception))
        launcher.refuse_prefixed("claude-opus-5-5")  # control: a plain name passes layer 1

    def test_rejection_list_parsed(self):
        self.assertEqual(launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10),
                         ("accepted", None))
        state, detail = launcher.model_check("claude", "claude-opus-5-5-x", self.launch("claude-opus-5-5-x"), "ws-1", 10)
        self.assertEqual(state, "rejected")
        self.assertIn("did you mean `claude-opus-5-5`?", detail)
        state, detail = launcher.model_check("codex", "m", self.launch("m"), "ws-1", 10)
        self.assertEqual(state, "cannot")

    def test_probe_that_starts_a_session_stops(self):
        os.environ["LAUNCHER_STUB"] = "creates"
        with self.assertRaises(Stop) as caught:
            launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("term-probe", str(caught.exception))
        self.assertIn("report it to your partner", str(caught.exception))
        self.assertNotIn("terminals close", str(caught.exception))  # no raw command is ever printed

    def test_probe_session_is_closed_through_the_callback(self):
        os.environ["LAUNCHER_STUB"] = "creates"
        closed = []
        with self.assertRaises(Stop) as caught:
            launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10,
                                 close=lambda tid: closed.append(tid))
        self.assertEqual(closed, ["term-probe"])
        self.assertIn("closed: term-probe", str(caught.exception))
        with self.assertRaises(Stop) as caught:
            launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10,
                                 close=lambda tid: "no such terminal")
        self.assertIn("could not close it (no such terminal)", str(caught.exception))

    def test_check_command_replaces_only_model_and_prompt(self):
        cmd = launcher.check_command(self.launch("claude-test-1"))
        self.assertEqual(cmd[cmd.index("--model") + 1], launcher.SENTINEL_MODEL)
        self.assertEqual(cmd[cmd.index("--prompt") + 1], launcher.PROBE_PROMPT)
        self.assertEqual(len(cmd), len(self.launch("claude-test-1")))

    def test_budget_names_each_part_and_the_cap(self):
        launcher.budget([("launch", 100), (None, 30), ("online", 440)])  # exactly the cap passes
        with self.assertRaises(Stop) as caught:
            launcher.budget([("launch", 100), (None, 30), ("online", 441)])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("571 s (launch 100 + 30 + online 441), over the 570 s cap", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
