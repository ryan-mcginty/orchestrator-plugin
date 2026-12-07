"""Tests for the prose-ask log hook (`hooks/prose_ask.py`) run as a subprocess with the Stop payload Claude Code sends
(probed: `session_id`, `hook_event_name`, `last_assistant_message`, `prompt_id`, `stop_hook_active`; a subagent's
payload also carries `agent_id`). The hook only logs: stdout and stderr stay empty on every path and the exit is 0.

HOME and CLAUDE_CONFIG_DIR point into a scratch dir; CLAUDE_PLUGIN_DATA holds the log; PATH holds only python3.
"""
import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
HOOK = os.path.join(PLUGIN, "hooks", "prose_ask.py")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import address, proseask, questions

SESSION = "sess-1"
ASK = "The release design is still waiting for your approval."


def stop(message=ASK, session=SESSION, **extra):
    data = {"session_id": session, "hook_event_name": "Stop", "last_assistant_message": message,
            "prompt_id": "p-1", "stop_hook_active": False}
    data.update(extra)
    return data


class HookCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "effort")
        os.makedirs(self.records)
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg)
        self.data = os.path.join(self.tmp, "data")
        self.env = {"HOME": self.tmp, "CLAUDE_CONFIG_DIR": cfg, "PATH": os.path.dirname(sys.executable),
                    "CLAUDE_PLUGIN_DATA": self.data}
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        address.set_state(self.records, "tok", 0, "online", name="orch-01", session=SESSION)
        self.log = os.path.join(self.data, "prose-ask", "fires.jsonl")

    def run_hook(self, data, env=None, hook=HOOK):
        stdin = data if isinstance(data, str) else json.dumps(data)
        proc = subprocess.run([sys.executable, hook], input=stdin, capture_output=True, text=True, timeout=60,
                              env=env or self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, "")

    def lines(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(ln) for ln in fh if ln.strip()]

    def open_question(self, header, text="Which way?"):
        item = {"question": text, "header": header, "multiSelect": False,
                "options": [{"label": "A", "description": "the A way"}, {"label": "B", "description": "the B way"}]}
        return questions.add(self.records, "tok", item, blocking=False)

    def assertNoLine(self):
        self.assertEqual(self.lines(), [])


class FireCase(HookCase):
    def test_an_unnamed_ask_writes_one_line_with_only_the_planned_fields(self):
        self.run_hook(stop())
        (line,) = self.lines()
        self.assertEqual(set(line), set(proseask.LINE_KEYS))
        self.assertEqual(line["session"], SESSION)
        self.assertEqual(line["n_open"], 0)
        self.assertEqual(line["open"], [])
        self.assertEqual(line["family"], "core")
        self.assertIn("waiting for your approval", line["unit"])
        self.assertEqual(set(line["gates"]), set(proseask.GATE_ORDER))
        self.assertTrue(all(line["gates"][g] is True for g in ("A", "B", "Aq", "Bq")))
        self.assertRegex(line["t"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_the_log_is_private(self):
        self.run_hook(stop())
        self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.log)).st_mode), 0o700)

    def test_the_line_holds_not_the_message(self):
        self.run_hook(stop(ASK + " " + "SECRETTAIL " * 200 + "\nMore text."))
        with open(self.log, encoding="utf-8") as fh:
            raw = fh.read()
        self.assertNotIn("SECRETTAIL", raw)
        self.assertLessEqual(len(self.lines()[0]["unit"]), 200)

    def test_open_headers_are_listed_and_capped(self):
        for i in range(6):
            self.open_question("Header %d" % i)
        self.run_hook(stop())
        (line,) = self.lines()
        self.assertEqual(line["n_open"], 6)
        self.assertEqual(len(line["open"]), 4)
        self.assertEqual(line["open"][0], "Header 0")
        self.assertIs(line["gates"]["A"], False)  # something is open
        self.assertIs(line["gates"]["B"], True)

    def test_a_named_ask_logs_nothing(self):
        self.open_question("Release")  # the ask names the header (12 characters at most)
        self.run_hook(stop())
        self.assertNoLine()

    def test_a_plain_report_logs_nothing(self):
        self.run_hook(stop("All checks are green and the slice is merged."))
        self.assertNoLine()

    def test_a_seam_marker_does_not_stop_the_log(self):
        seam = os.path.join(self.data, "seam")
        os.makedirs(seam)
        open(os.path.join(seam, SESSION + ".soft"), "w").close()
        self.run_hook(stop())
        self.assertEqual(len(self.lines()), 1)

    def turn_began(self, at="2000-01-01T00:00:00Z"):
        state = os.path.join(self.data, "sessions")
        os.makedirs(state, exist_ok=True)
        with open(os.path.join(state, SESSION + ".json"), "w") as fh:
            json.dump({"v": 1, "session": SESSION, "turn": "open", "prompt_at": at}, fh)

    def test_a_question_filed_this_turn_clears_only_B2(self):
        self.turn_began()
        self.open_question("Unrelated")
        self.run_hook(stop())
        (line,) = self.lines()
        self.assertIs(line["gates"]["B"], True)
        self.assertIs(line["gates"]["B2"], False)

    def test_a_question_filed_and_answered_this_turn_still_counts_as_filed(self):
        self.turn_began()
        path = self.open_question("Unrelated")
        answered = os.path.join(self.records, "questions", "answered")
        os.makedirs(answered, exist_ok=True)
        os.rename(path, os.path.join(answered, os.path.basename(path)))
        self.run_hook(stop())
        (line,) = self.lines()
        self.assertIs(line["gates"]["B"], True)
        self.assertIs(line["gates"]["B2"], False)

    def test_a_question_filed_before_the_turn_does_not_count(self):
        self.open_question("Unrelated")
        self.turn_began(at="2999-01-01T00:00:00Z")
        self.run_hook(stop())
        self.assertIs(self.lines()[0]["gates"]["B2"], True)

    def test_filed_is_unknown_without_a_turn_start_or_on_a_second_stop(self):
        self.run_hook(stop())  # no session-state file
        self.turn_began()
        self.run_hook(stop(stop_hook_active=True))
        first, second = self.lines()
        for line in (first, second):
            self.assertIs(line["gates"]["B"], True)
            self.assertIsNone(line["gates"]["B2"])
            self.assertIsNone(line["gates"]["B2q"])

    def test_the_line_has_no_control_characters(self):
        self.run_hook(stop("The design is waiting on your approval \x1b[31mnow\x1b[0m\u202e."))
        (line,) = self.lines()
        self.assertNotIn("\x1b", line["unit"])
        self.assertNotIn("\u202e", line["unit"])

    def test_an_oversize_message_is_read_by_its_tail_and_finishes(self):
        began = time.time()
        self.run_hook(stop("filler " * 120000 + "\n" + ASK))
        self.assertLess(time.time() - began, 12)
        self.assertEqual(len(self.lines()), 1)

    def test_a_message_is_read_by_its_tail_only(self):
        self.run_hook(stop(ASK + "\n" + "filler " * 5000))  # the ask is 35000 characters from the end
        self.assertNoLine()

    def test_a_held_lock_skips_the_write_and_does_not_stall(self):
        os.makedirs(os.path.dirname(self.log))
        fd = os.open(os.path.join(os.path.dirname(self.log), "fires.lock"), os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        began = time.time()
        self.run_hook(stop())
        self.assertLess(time.time() - began, 12)
        self.assertNoLine()

    def test_concurrent_stops_each_leave_one_line_and_the_prune_loses_none(self):
        os.makedirs(os.path.dirname(self.log))
        old = {"t": "2000-01-01T00:00:00Z", "session": "old"}
        with open(self.log, "w") as fh:
            fh.write(json.dumps(old) + "\n")
        data = json.dumps(stop())
        procs = [subprocess.Popen([sys.executable, HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=self.env) for _ in range(12)]
        for proc in procs:
            proc.stdin.write(data)
            proc.stdin.close()
        for proc in procs:
            self.assertEqual(proc.wait(timeout=60), 0)
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual([ln["session"] for ln in self.lines()], [SESSION] * 12)

    def test_old_lines_are_pruned_on_write(self):
        os.makedirs(os.path.dirname(self.log))
        old = {"t": "2000-01-01T00:00:00Z", "session": "old", "gates": ["A"], "family": "core", "unit": "x",
               "open": [], "n_open": 0}
        fresh = dict(old, t=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600)), session="fresh")
        with open(self.log, "w") as fh:
            fh.write(json.dumps(old) + "\n" + json.dumps(fresh) + "\n")
        self.run_hook(stop())
        self.assertEqual([ln["session"] for ln in self.lines()], ["fresh", SESSION])
        self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode), 0o600)

    def test_a_stop_with_no_fire_still_prunes(self):
        os.makedirs(os.path.dirname(self.log))
        with open(self.log, "w") as fh:
            fh.write(json.dumps({"t": "2000-01-01T00:00:00Z", "session": "old"}) + "\n")
        self.run_hook(stop("All checks are green and the slice is merged."))
        self.assertNoLine()

    def test_a_line_that_does_not_parse_is_dropped_on_prune(self):
        os.makedirs(os.path.dirname(self.log))
        with open(self.log, "w") as fh:
            fh.write("not json\n")
        self.run_hook(stop())
        self.assertEqual([ln["session"] for ln in self.lines()], [SESSION])

    def test_a_log_that_exists_wider_is_narrowed_to_0600(self):
        os.makedirs(os.path.dirname(self.log))
        with open(self.log, "w") as fh:
            fh.write("")
        os.chmod(self.log, 0o644)
        self.run_hook(stop())
        self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode), 0o600)

    def test_a_symlinked_log_directory_is_refused(self):
        target = os.path.join(self.tmp, "elsewhere")
        os.makedirs(target)
        os.makedirs(self.data)
        os.symlink(target, os.path.join(self.data, "prose-ask"))
        self.run_hook(stop())
        self.assertEqual(os.listdir(target), [])


class SilentCase(HookCase):
    def test_not_here_logs_nothing(self):
        self.run_hook(stop(session="someone-else"))
        self.assertNoLine()

    def test_reseating_logs_nothing(self):
        address.set_state(self.records, "tok", 1, "reseating", name="orch-01", session=SESSION, bound_minutes=20)
        self.run_hook(stop())
        self.assertNoLine()

    def test_a_subagent_logs_nothing(self):
        self.run_hook(stop(agent_id="agent-1"))
        self.assertNoLine()

    def test_another_event_logs_nothing(self):
        self.run_hook(stop(hook_event_name="StopFailure"))
        self.assertNoLine()

    def test_the_switch_off_logs_nothing(self):
        env = dict(self.env, CLAUDE_PLUGIN_OPTION_PROSE_ASK_CHECK="false")
        self.run_hook(stop(), env=env)
        self.assertNoLine()

    def test_the_switch_on_logs(self):
        env = dict(self.env, CLAUDE_PLUGIN_OPTION_PROSE_ASK_CHECK="true")
        self.run_hook(stop(), env=env)
        self.assertEqual(len(self.lines()), 1)

    def test_bad_stdin_exits_zero(self):
        for bad in ("", "not json", "[]", "null", json.dumps(stop("x" * (2 << 20)))):
            self.run_hook(bad)
        self.assertNoLine()

    def test_a_non_string_message_logs_nothing(self):
        self.run_hook(stop(message=None))
        self.run_hook(stop(message=["x"]))
        self.assertNoLine()

    def test_an_exception_inside_decide_is_swallowed(self):
        shim = os.path.join(self.tmp, "shim")
        os.makedirs(os.path.join(shim, "hooks"))
        os.makedirs(os.path.join(shim, "lib", "orchlib"))
        shutil.copy(HOOK, os.path.join(shim, "hooks", "prose_ask.py"))
        for name in os.listdir(os.path.join(PLUGIN, "lib", "orchlib")):
            if name.endswith(".py"):
                shutil.copy(os.path.join(PLUGIN, "lib", "orchlib", name), os.path.join(shim, "lib", "orchlib", name))
        with open(os.path.join(shim, "lib", "orchlib", "proseask.py"), "a") as fh:
            fh.write("\n\ndef decide(*a, **k):\n    raise RuntimeError('boom')\n")
        self.run_hook(stop(), hook=os.path.join(shim, "hooks", "prose_ask.py"))
        self.assertNoLine()

    def test_a_missing_lib_exits_zero_silently(self):
        shim = os.path.join(self.tmp, "bare", "hooks")
        os.makedirs(shim)
        shutil.copy(HOOK, os.path.join(shim, "prose_ask.py"))
        env = dict(self.env, CLAUDE_PLUGIN_ROOT=os.path.join(self.tmp, "bare"))
        self.run_hook(stop(), env=env, hook=os.path.join(shim, "prose_ask.py"))
        self.assertNoLine()

    def test_no_data_dir_writes_nothing(self):
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_PLUGIN_DATA"}
        self.run_hook(stop(), env=env)
        self.assertNoLine()

    def test_an_unwritable_data_dir_exits_zero_silently(self):
        blocker = os.path.join(self.tmp, "blocker")
        open(blocker, "w").close()
        env = dict(self.env, CLAUDE_PLUGIN_DATA=os.path.join(blocker, "sub"))
        self.run_hook(stop(), env=env)


if __name__ == "__main__":
    unittest.main()
