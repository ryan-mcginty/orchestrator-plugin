"""Tests for orchlib.seatwait: a seat's waiting-on-the-partner entry, its moves and the hook transitions."""
import os
import shutil
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import seatwait

S1 = "11111111-1111-1111-1111-111111111111"
S2 = "22222222-2222-2222-2222-222222222222"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rec = os.path.join(self.tmp, "rec")
        os.makedirs(self.rec)

    def state(self, seat, rec=None):
        got = seatwait.read(rec or self.rec, seat)
        return got[0] if got else None


class TrailingNewlineTests(Case):
    def test_a_file_named_with_a_trailing_newline_is_no_entry(self):
        """`valid` refuses such a name, so no reader may count one: nothing could move or remove it."""
        os.makedirs(seatwait.waiting_dir(self.rec))
        with open(os.path.join(seatwait.waiting_dir(self.rec), "zz\n"), "w") as fh:
            fh.write("session: S-z\nmode: ask\n")
        self.assertEqual(seatwait.count_waiting(self.rec), 0)
        self.assertEqual(seatwait.entries(self.rec), [])


class RegisterTests(Case):
    def test_register_writes_an_idle_entry_owner_only(self):
        seatwait.register(self.rec, "seat-a", S1, "ask", now=1000)
        state, fields, _ = seatwait.read(self.rec, "seat-a")
        self.assertEqual(state, "idle")
        self.assertEqual(fields["session"], S1)
        self.assertEqual(fields["mode"], "ask")
        path = os.path.join(seatwait.idle_dir(self.rec), "seat-a")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(seatwait.waiting_dir(self.rec)).st_mode), 0o700)
        self.assertEqual(seatwait.count_waiting(self.rec), 0)

    def test_register_again_replaces_and_leaves_waiting(self):
        seatwait.register(self.rec, "seat-a", S1, "ask")
        seatwait.move(self.rec, "seat-a", "waiting")
        seatwait.register(self.rec, "seat-a", S2, "every-turn")
        state, fields, _ = seatwait.read(self.rec, "seat-a")
        self.assertEqual((state, fields["session"], fields["mode"]), ("idle", S2, "every-turn"))
        self.assertEqual(seatwait.count_waiting(self.rec), 0)

    def test_bad_name_and_mode_are_refused(self):
        for name in ("../roster", "a/b", ".idle", "", "-x"):
            with self.assertRaises(ValueError):
                seatwait.register(self.rec, name, S1, "ask")
        with self.assertRaises(ValueError):
            seatwait.register(self.rec, "seat-a", S1, "sometimes")
        self.assertFalse(os.path.exists(os.path.join(self.rec, "roster")))

    def test_writes_stage_outside_the_listed_folders(self):
        seatwait.register(self.rec, "seat-a", S1, "ask")
        seatwait.register(self.rec, "seat-b", S2, "ask")
        seatwait.move(self.rec, "seat-a", "waiting")
        self.assertEqual(sorted(os.listdir(seatwait.waiting_dir(self.rec))), [".idle", ".tmp", "seat-a"])
        self.assertEqual(os.listdir(seatwait.idle_dir(self.rec)), ["seat-b"])
        self.assertEqual(os.listdir(os.path.join(seatwait.waiting_dir(self.rec), seatwait.STAGE)), [])
        self.assertEqual(seatwait.count_waiting(self.rec), 1)

    def test_a_file_without_a_session_line_is_not_an_entry(self):
        os.makedirs(seatwait.idle_dir(self.rec))
        open(os.path.join(seatwait.idle_dir(self.rec), "seat-b.tmp.ab_c1"), "w").close()
        self.assertTrue(seatwait.SEAT_RE.match("seat-b.tmp.ab_c1"))  # control: such a name is a valid seat name
        self.assertEqual(seatwait.entries(self.rec), [])

    def test_symlinked_entry_is_not_read(self):
        os.makedirs(seatwait.idle_dir(self.rec))
        target = os.path.join(self.tmp, "elsewhere")
        with open(target, "w") as fh:
            fh.write("session: %s\nmode: ask\n" % S1)
        os.symlink(target, os.path.join(seatwait.idle_dir(self.rec), "seat-a"))
        self.assertIsNone(seatwait.read(self.rec, "seat-a"))


class MoveTests(Case):
    def test_move_round_trip_and_count(self):
        seatwait.register(self.rec, "seat-a", S1, "ask")
        self.assertTrue(seatwait.move(self.rec, "seat-a", "waiting", now=5000))
        self.assertEqual(self.state("seat-a"), "waiting")
        self.assertEqual(seatwait.read(self.rec, "seat-a")[2], 5000)
        self.assertEqual(seatwait.count_waiting(self.rec), 1)
        self.assertFalse(seatwait.move(self.rec, "seat-a", "waiting"))  # already there
        self.assertTrue(seatwait.move(self.rec, "seat-a", "idle"))
        self.assertEqual(seatwait.count_waiting(self.rec), 0)

    def test_move_without_entry_creates_nothing(self):
        self.assertFalse(seatwait.move(self.rec, "seat-a", "waiting"))
        self.assertEqual(seatwait.entries(self.rec), [])

    def test_remove_both_and_bad_name(self):
        seatwait.register(self.rec, "seat-a", S1, "ask")
        self.assertEqual(seatwait.remove(self.rec, "seat-a"), 1)
        self.assertIsNone(seatwait.read(self.rec, "seat-a"))
        self.assertEqual(seatwait.remove(self.rec, "../x"), 0)

    def test_rename_keeps_the_state_and_replaces_a_stale_entry(self):
        seatwait.register(self.rec, "seat-a", S1, "ask")
        seatwait.move(self.rec, "seat-a", "waiting")
        seatwait.register(self.rec, "seat-b", "stale", "ask")
        self.assertTrue(seatwait.rename(self.rec, "seat-a", "seat-b"))
        self.assertIsNone(seatwait.read(self.rec, "seat-a"))
        state, fields, _mtime = seatwait.read(self.rec, "seat-b")
        self.assertEqual((state, fields["session"]), ("waiting", S1))
        for old, new in (("seat-b", "seat-b"), ("seat-x", "seat-y"), ("seat-b", "../x")):
            self.assertFalse(seatwait.rename(self.rec, old, new))
        self.assertEqual([e[0] for e in seatwait.entries(self.rec)], ["seat-b"])

    def test_count_missing_folder_is_zero(self):
        self.assertEqual(seatwait.count_waiting(self.rec), 0)


class TargetTests(unittest.TestCase):
    def t(self, event, mode="ask", cron=(), **payload):
        return seatwait.target(event, payload, mode, cron)

    def test_form_opens_and_returns(self):
        self.assertEqual(self.t("PreToolUse", tool_name="AskUserQuestion"), "waiting")
        self.assertEqual(self.t("PostToolUse", tool_name="AskUserQuestion"), "idle")

    def test_a_subagents_form_and_other_tools_change_nothing(self):
        self.assertIsNone(self.t("PreToolUse", tool_name="AskUserQuestion", agent_id="a1"))
        self.assertIsNone(self.t("PreToolUse", tool_name="Bash"))

    def test_turn_end_waits_only_in_every_turn_mode(self):
        self.assertEqual(self.t("Stop", mode="every-turn"), "waiting")
        self.assertEqual(self.t("StopFailure", mode="every-turn"), "waiting")
        self.assertIsNone(self.t("Stop", mode="ask"))

    def test_a_typed_prompt_answers(self):
        self.assertEqual(self.t("UserPromptSubmit", prompt="yes, option B"), "idle")
        self.assertEqual(self.t("UserPromptSubmit"), "idle")

    def test_prompts_the_partner_did_not_type_change_nothing(self):
        self.assertIsNone(self.t("UserPromptSubmit", prompt="<task-notification>\n<task-id>x</task-id>"))
        self.assertIsNone(self.t("UserPromptSubmit", prompt='<cross-session-message from="x">hi'))
        cron = (seatwait.prompt_hash("Reply with the single word TICK."),)
        self.assertIsNone(self.t("UserPromptSubmit", cron=cron, prompt="Reply with the single word TICK."))
        self.assertEqual(self.t("UserPromptSubmit", cron=cron, prompt="something else"), "idle")

    def test_session_end_and_unknown_events(self):
        self.assertEqual(self.t("SessionEnd"), "idle")
        self.assertIsNone(self.t("SessionStart"))


class ApplyTests(Case):
    def test_apply_moves_only_this_sessions_entries_in_every_domain(self):
        other = os.path.join(self.tmp, "other")
        seatwait.register(self.rec, "seat-a", S1, "ask")
        seatwait.register(other, "seat-b", S1, "ask")
        seatwait.register(self.rec, "seat-c", S2, "ask")
        moved = seatwait.apply([self.rec, other], {"session_id": S1, "hook_event_name": "PreToolUse",
                                                   "tool_name": "AskUserQuestion"})
        self.assertEqual(sorted(m[1] for m in moved), ["seat-a", "seat-b"])
        self.assertEqual(self.state("seat-c"), "idle")
        moved = seatwait.apply([self.rec, other], {"session_id": S1, "hook_event_name": "PostToolUse",
                                                   "tool_name": "AskUserQuestion"})
        self.assertEqual(len(moved), 2)
        self.assertEqual(seatwait.count_waiting(self.rec), 0)

    def test_stop_on_an_ask_seat_leaves_it_idle(self):
        seatwait.register(self.rec, "seat-a", S1, "ask")
        self.assertEqual(seatwait.apply([self.rec], {"session_id": S1, "hook_event_name": "Stop"}), [])
        self.assertEqual(self.state("seat-a"), "idle")

    def test_every_turn_cycle(self):
        seatwait.register(self.rec, "seat-a", S1, "every-turn")
        seatwait.apply([self.rec], {"session_id": S1, "hook_event_name": "Stop"})
        self.assertEqual(self.state("seat-a"), "waiting")
        seatwait.apply([self.rec], {"session_id": S1, "hook_event_name": "UserPromptSubmit",
                                    "prompt": "<task-notification>done"})
        self.assertEqual(self.state("seat-a"), "waiting")
        seatwait.apply([self.rec], {"session_id": S1, "hook_event_name": "UserPromptSubmit", "prompt": "B"})
        self.assertEqual(self.state("seat-a"), "idle")

    def test_bad_payloads_do_nothing(self):
        seatwait.register(self.rec, "seat-a", S1, "every-turn")
        for payload in (None, [], {}, {"session_id": S1}, {"session_id": 3, "hook_event_name": "Stop"},
                        {"session_id": S1, "hook_event_name": 7}):
            self.assertEqual(seatwait.apply([self.rec], payload), [])
        self.assertEqual(seatwait.apply([os.path.join(self.tmp, "missing")],
                                        {"session_id": S1, "hook_event_name": "Stop"}), [])
        self.assertEqual(self.state("seat-a"), "idle")


if __name__ == "__main__":
    unittest.main()
