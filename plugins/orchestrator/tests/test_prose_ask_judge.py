"""Tests for the prose-ask judge (`orchlib/proseaskjudge.py`): the prompt, the strict verdict parser, and `run` against a
fake `claude` script that records its argv, stdin and the environment marker it was given."""
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

from fakeclaude import FAKE
from orchlib import proseaskjudge as J

QUESTIONS = [{"header": "Merge order", "text": "Which PR first?", "options": ["A", "B"]}]


class ParseCase(unittest.TestCase):
    def test_exactly_one_verdict_word_parses(self):
        for word in J.VERDICTS:
            self.assertEqual(J.parse_verdict(word), word)
            self.assertEqual(J.parse_verdict("  %s\n" % word), word)

    def test_anything_else_is_none(self):
        for bad in ("ask", "ASK.", "ASK OK", "The answer is ASK", "", "ASKCUT", None, 3, ["ASK"], "AS K"):
            self.assertIsNone(J.parse_verdict(bad), repr(bad))

    def test_the_prompt_carries_the_rule_the_open_questions_and_the_message_tail(self):
        prompt = J.build_prompt("x" * 9000 + "THE END", QUESTIONS)
        self.assertIn("Reply with exactly one of: ASK, CUT, OK", prompt)
        self.assertIn("Merge order: Which PR first? [A; B]", prompt)
        self.assertIn("THE END", prompt)
        self.assertLess(prompt.count("x"), J.MAX_MESSAGE + 1)

    def test_no_open_question_reads_none(self):
        self.assertIn("OPEN QUESTIONS (0):\nnone", J.build_prompt("hi", []))


class RunCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.claude = os.path.join(self.tmp, "claude")
        with open(self.claude, "w") as fh:
            fh.write(FAKE)
        os.chmod(self.claude, 0o755)
        self.env = {"CLAUDE_CODE_EXECPATH": self.claude, "PATH": os.path.dirname(sys.executable)}

    def mode(self, name):
        with open(os.path.join(self.tmp, "mode"), "w") as fh:
            fh.write(name)

    def seen(self):
        with open(os.path.join(self.tmp, "seen.json")) as fh:
            return json.load(fh)

    def run_judge(self, **kw):
        return J.run("the prompt, with MESSAGE-TEXT", self.env, self.tmp, **kw)

    def test_each_verdict_comes_back_with_latency_and_tokens(self):
        for word in J.VERDICTS:
            self.mode(word)
            out = self.run_judge()
            self.assertEqual((out["verdict"], out["error"]), (word, None))
            self.assertEqual(out["tokens"], 902)  # only the *_tokens counters
            self.assertIsInstance(out["latency_ms"], int)

    def test_the_message_goes_on_stdin_never_on_the_command_line(self):
        self.mode("ASK")
        self.run_judge()
        seen = self.seen()
        self.assertIn("MESSAGE-TEXT", seen["stdin"])
        self.assertNotIn("MESSAGE-TEXT", " ".join(seen["argv"]))

    def test_the_child_runs_with_hooks_disabled_no_settings_sources_no_tools_and_the_marker_set(self):
        self.mode("OK")
        self.run_judge()
        seen = self.seen()
        argv = seen["argv"]
        self.assertEqual(argv[argv.index("--settings") + 1], '{"disableAllHooks":true}')
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertIn("--no-session-persistence", argv)
        self.assertEqual(seen["marker"], "1")
        self.assertEqual(os.path.realpath(seen["cwd"]), self.tmp)

    def test_the_parent_environment_is_not_changed(self):
        self.mode("OK")
        self.run_judge()
        self.assertNotIn(J.CHILD_ENV, self.env)

    def test_a_verdict_that_is_not_one_word_is_an_output_error(self):
        for mode in ("garbage", "maybe", "ASK because"):
            self.mode(mode)
            out = self.run_judge()
            self.assertEqual((out["verdict"], out["error"]), (None, "output"), mode)

    def test_a_non_zero_exit_is_an_exit_error(self):
        self.mode("fail")
        out = self.run_judge()
        self.assertEqual((out["verdict"], out["error"]), (None, "exit"))

    def test_a_slow_child_is_cut_off_at_the_timeout(self):
        self.mode("sleep")
        out = self.run_judge(timeout=0.5)
        self.assertEqual((out["verdict"], out["error"]), (None, "timeout"))
        self.assertLess(out["latency_ms"], 5000)

    def test_no_binary_is_unavailable(self):
        out = J.run("p", {"PATH": os.path.join(self.tmp, "none")}, self.tmp)
        self.assertEqual((out["verdict"], out["error"]), (None, "unavailable"))

    def test_a_binary_that_cannot_start_is_unavailable(self):
        with open(self.claude, "w") as fh:
            fh.write("#!/nonexistent/interp\n")
        os.chmod(self.claude, stat.S_IRWXU)
        out = self.run_judge()
        self.assertEqual((out["verdict"], out["error"]), (None, "unavailable"))

    def test_the_session_binary_wins_over_path(self):
        other = os.path.join(self.tmp, "bin")
        os.makedirs(other)
        shutil.copy(self.claude, os.path.join(other, "claude"))
        self.env["PATH"] = other
        self.assertEqual(J.find_claude(self.env), self.claude)
        del self.env["CLAUDE_CODE_EXECPATH"]
        self.assertEqual(J.find_claude(self.env), os.path.join(other, "claude"))


if __name__ == "__main__":
    unittest.main()
