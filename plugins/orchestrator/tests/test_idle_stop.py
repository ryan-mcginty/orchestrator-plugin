"""Tests for orchlib.idlestop: the pattern, each condition that stops the warning, the log and the deadline."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import address, idlestop, procs, questions, seatwait, sessionstate

SESSION = "11111111-aaaa-bbbb-cccc-000000000001"
SEAT_SESSION = "22222222-aaaa-bbbb-cccc-000000000002"
ISSUE = "I'll start slice A and write the dispatch for B alongside it."
MANIFEST = os.path.join(PLUGIN, ".claude-plugin", "plugin.json")
NOW = 1_800_000_000
PID_START = "Fri Jan  1 00:00:00 2027"


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def payload(message=ISSUE, **extra):
    data = {"session_id": SESSION, "hook_event_name": "Stop", "last_assistant_message": message,
            "stop_hook_active": False, "background_tasks": [], "session_crons": []}
    data.update(extra)
    return data


def ps_with(*pids):
    def run(timeout):
        rows = [{"pid": pid, "start": PID_START} for pid in pids]
        return procs.Snapshot(rows, False, True)
    return run


def ps_failed(timeout):
    return procs.Snapshot([], False, False)


class PatternTests(unittest.TestCase):
    def test_the_issue_sentence_and_the_listed_verbs_match(self):
        for text in (ISSUE, "Next I will write the plan.", "I'm going to dispatch the second slice.",
                     "I am going to set up the seat.", "I\u2019ll now archive that workspace."):
            self.assertEqual(idlestop.announced(text), text, text)

    def test_waiting_and_reporting_verbs_do_not_match(self):
        for text in ("I'll re-check the inbox at 14:00.", "I'll check on the seat then.", "I'll wait for the report.",
                     "I'll tell you when it is done.", "I'll let you know.", "I'll read the reply."):
            self.assertIsNone(idlestop.announced(text), text)

    def test_a_negated_offered_or_asked_step_does_not_match(self):
        for text in ("I'll start nothing more.", "Shall I go, or I'll start B?", "I'll start B, want me to?",
                     "Say go and I'll start the slice.", "I will not start it."):
            self.assertIsNone(idlestop.announced(text), text)

    def test_a_condition_on_either_side_does_not_match(self):
        for word in ("if", "when", "after", "once", "until", "as soon as", "unless"):
            self.assertIsNone(idlestop.announced("%s the seat reports, I'll start B." % word.capitalize()), word)
            self.assertIsNone(idlestop.announced("I'll start B %s the seat reports." % word), word)

    def test_only_the_last_paragraph_counts(self):
        self.assertIsNone(idlestop.announced(ISSUE + "\n\nDone."))
        self.assertIsNone(idlestop.announced("Done.\n\n```\nI'll start B.\n```"))
        self.assertIsNone(idlestop.announced("Done.\n\n> I'll start B."))
        self.assertEqual(idlestop.announced("Done.\n\n" + ISSUE + "\n\n"), ISSUE)

    def test_pathological_text_stays_linear(self):
        for text in ("I'll " * 4000, "say " * 5000, "?)" * 10000, "\n" * 20000, "> \n" * 7000, " " * 20000 + "x",
                     "I'll start " + "if" * 10000, "I will " + "next " * 4000, ":" + "*" * 20000):
            began = time.monotonic()
            idlestop.announced(text)
            self.assertLess(time.monotonic() - began, 2.0, text[:20])


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = os.path.join(self.tmp, "root")
        self.records = os.path.join(root, "effort")
        self.data = os.path.join(self.tmp, "data")
        cfg = os.path.join(self.tmp, "cfg")
        for path in (self.records, cfg, sessionstate.sessions_dir(self.data)):
            os.makedirs(path)
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % root)
        address.set_state(self.records, "tok", 0, "online", name="orch-01", session=SESSION)
        self.env = {"HOME": self.tmp, "CLAUDE_CONFIG_DIR": cfg}
        self.started(NOW - 30)

    def started(self, at):
        self.state(SESSION, prompt_at=iso(at), turn="closed")

    def state(self, sid, **fields):
        data = {"v": 1, "session": sid, "event": "stop", "at": iso(NOW - 3600), "turn": "closed"}
        data.update(fields)
        with open(os.path.join(sessionstate.sessions_dir(self.data), sid + ".json"), "w") as fh:
            json.dump(data, fh)

    def roster(self, *rows):
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("".join(row + "\n" for row in rows))

    def seat_row(self, name="seat-a", terminal="t-1", dispatched=NOW - 7200):
        return "seat name=%s from=%s terminal=%s dispatched=%s" % (name, name, terminal, iso(dispatched))

    def seat_state(self, sid=SEAT_SESSION, **fields):
        fields.setdefault("terminal", "t-1")
        self.state(sid, **fields)

    def decide(self, data=None, env=None, spoken=False, left=10.0, run_ps=None, now=NOW):
        return idlestop.decide(dict(self.env, **(env or {})), data or payload(), now, self.data, MANIFEST, spoken,
                               lambda: left, run_ps or ps_with(100))

    def lines(self):
        path = os.path.join(self.data, "prose-ask", idlestop.LOG_NAME)
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(ln) for ln in fh]

    def stopped(self):
        return [ln["stopped"] for ln in self.lines() if "stopped" in ln]

    def assertMuted(self, why, **kwargs):
        self.assertIsNone(self.decide(**kwargs))
        self.assertEqual(self.stopped(), [why])

    def assertWarns(self, **kwargs):
        said = self.decide(**kwargs)
        self.assertIsNotNone(said, self.stopped())
        self.assertEqual(self.stopped(), ["warned"])
        return said


class WarnTests(Case):
    def test_the_issue_sentence_with_nothing_running_warns(self):
        said = self.assertWarns()
        self.assertIn(ISSUE, said)
        self.assertIn("no background task or timer", said)
        self.assertIn("no seat on its roster was seen working", said)
        (line,) = self.lines()
        self.assertEqual(set(line), {"t", "id", "session", "unit", "stopped"})

    def test_the_sentence_is_cut_and_cleaned(self):
        said = self.assertWarns(data=payload("I'll start \x1b[31mthe\u202e " + "long " * 80 + "slice."))
        self.assertNotIn("\x1b", said)
        self.assertNotIn("\u202e", said)
        self.assertLess(len(said), 400)
        self.assertLessEqual(len(self.lines()[0]["unit"]), 200)

    def test_no_line_outside_the_orchestrator_pane_or_without_an_announcement(self):
        for data in (payload("Done."), payload(agent_id="a1"), payload(stop_hook_active=True),
                     payload(session_id=SEAT_SESSION), payload(hook_event_name="SubagentStop"), [1]):
            self.assertIsNone(self.decide(data=data))
        self.assertEqual(self.lines(), [])


class ConditionTests(Case):
    def test_a_running_task(self):
        self.assertMuted("tasks", data=payload(background_tasks=[{"status": "running"}]))

    def test_a_task_of_another_status_or_shape_or_an_absent_list(self):
        for extra in ({"background_tasks": [{"status": "done"}]}, {"background_tasks": ["x"]},
                      {"session_crons": [{"id": "1"}]}, {"background_tasks": None}, {"session_crons": None}):
            self.assertIsNone(self.decide(data=payload(**extra)), extra)
        self.assertEqual(self.stopped(), ["tasks-unknown"] * 5)
        absent = payload()
        del absent["background_tasks"]
        self.assertIsNone(self.decide(data=absent))
        self.assertEqual(self.stopped()[-1], "tasks-unknown")

    def test_each_seam_marker(self):
        seam = os.path.join(self.data, "seam")
        os.makedirs(seam)
        for name in (".soft", ".12", ".hard.14"):
            path = os.path.join(seam, SESSION + name)
            open(path, "w").close()
            self.assertIsNone(self.decide(), name)
            os.unlink(path)
        self.assertEqual(self.stopped(), ["seam"] * 3)

    def test_a_config_marker_and_another_sessions_marker_do_not_stop_it(self):
        seam = os.path.join(self.data, "seam")
        os.makedirs(seam)
        for name in (SESSION + ".config.handhook", SESSION + ".config.manifest", SEAT_SESSION + ".soft"):
            open(os.path.join(seam, name), "w").close()
        self.assertWarns()

    def test_a_last_line_that_is_a_path(self):
        self.assertMuted("seam", data=payload("I'll start B.\n`/tmp/x/CONTINUATION.md`"))

    def test_a_slash_command_is_not_a_path(self):
        self.assertWarns(data=payload("I'll start B.\n/orch-questions"))

    def test_an_open_question(self):
        item = {"question": "Which?", "header": "H", "multiSelect": False,
                "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}]}
        questions.add(self.records, "tok", item, blocking=False)
        self.assertMuted("questions")

    def test_a_question_filed_this_turn_or_an_unknown_turn_start(self):
        folder = os.path.join(self.records, "questions", "acted")
        os.makedirs(folder)
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(NOW - 10))
        open(os.path.join(folder, "q-%s.000000Z-1-0123abcd.json" % stamp), "w").close()
        self.assertMuted("filed")
        self.started(NOW)  # filed before the turn began: the control
        self.assertIsNotNone(self.decide())
        self.state(SESSION)  # no prompt_at
        self.assertIsNone(self.decide())
        self.assertEqual(self.stopped()[-1], "filed")

    def test_the_time_left(self):
        self.assertMuted("time", left=3.9)

    def test_after_a_prose_ask_line_it_only_logs(self):
        self.assertMuted("prose-ask", spoken=True)

    def test_log_and_unknown_modes_only_log_and_off_does_nothing(self):
        for value in ("log", "loud"):
            self.assertIsNone(self.decide(env={idlestop.OPTION_VAR: value}), value)
        self.assertEqual(self.stopped(), ["log-only"] * 2)
        self.assertIsNone(self.decide(env={idlestop.OPTION_VAR: "off"}))
        self.assertEqual(len(self.stopped()), 2)

    def test_the_manifest_default_is_warn(self):
        self.assertEqual(idlestop.mode({}, MANIFEST), "warn")
        self.assertEqual(idlestop.mode({}, os.path.join(self.tmp, "none.json")), "warn")

    def test_a_failing_ps(self):
        self.assertMuted("ps", run_ps=ps_failed)

    def test_an_unreadable_roster(self):
        self.roster("seat name=")
        self.assertMuted("roster")

    def test_a_raising_fact_read_mutes(self):
        def boom(timeout):
            raise RuntimeError("x")
        self.assertMuted("error", run_ps=boom)


class SeatTests(Case):
    def setUp(self):
        super().setUp()
        self.roster(self.seat_row())

    def test_an_idle_seat_does_not_stop_it(self):
        self.seat_state(pid=100, pid_start=PID_START)
        self.assertWarns()

    def test_a_live_seat_with_an_open_turn(self):
        self.seat_state(turn="open", pid=100, pid_start=PID_START)
        self.assertMuted("seats")

    def test_a_dead_seat_with_an_open_turn_does_not(self):
        self.seat_state(turn="open", pid=999, pid_start=PID_START)
        self.assertWarns()

    def test_an_open_turn_with_no_pid_counts_as_alive(self):
        self.seat_state(turn="open")
        self.assertMuted("seats")

    def test_a_task_or_cron_at_the_last_stop(self):
        for key in ("background_tasks", "session_crons"):
            self.seat_state(pid=100, pid_start=PID_START, **{key: 1})
            self.assertIsNone(self.decide(), key)
        self.assertEqual(self.stopped(), ["seats"] * 2)

    def test_a_moving_transcript_after_a_closed_turn(self):
        transcript = os.path.join(self.tmp, "s.jsonl")
        open(transcript, "w").close()
        os.utime(transcript, (NOW - 100, NOW - 100))
        self.seat_state(pid=100, pid_start=PID_START, transcript_path=transcript)
        self.assertMuted("seats")

    def test_a_session_start_under_a_minute_old(self):
        for event in sessionstate.START_EVENTS.values():
            self.seat_state(event=event, at=iso(NOW - 5), pid=100, pid_start=PID_START)
            self.assertIsNone(self.decide(), event)
        self.assertEqual(self.stopped(), ["seats"] * len(sessionstate.START_EVENTS))
        self.seat_state(event="start", at=iso(NOW - 61), pid=100, pid_start=PID_START)
        self.assertIsNotNone(self.decide())

    def test_a_closed_turn_or_an_end_never_counts_by_age(self):
        self.started(NOW - 30)  # the seat's stop is written after the orchestrator's prompt
        for event in ("stop", "stop-failure", "end"):
            self.seat_state(event=event, at=iso(NOW - 5), pid=100, pid_start=PID_START)
            self.assertIsNotNone(self.decide(), event)

    def test_an_ambiguous_row_with_one_live_candidate(self):
        work = os.path.join(self.tmp, "work")
        os.makedirs(os.path.join(work, ".git"))
        self.roster("seat name=seat-a from=seat-a worktree=%s dispatched=%s" % (work, iso(NOW - 7200)))
        self.state(SEAT_SESSION, cwd=work, pid=999, pid_start=PID_START, turn="open")
        self.state(SEAT_SESSION[:-1] + "3", cwd=work, pid=100, pid_start=PID_START, turn="open")
        self.assertMuted("seats")

    def test_a_row_with_no_candidate_counts_for_fifteen_minutes(self):
        self.roster(self.seat_row(dispatched=NOW - 5 * 60))
        self.assertMuted("seats")
        self.roster(self.seat_row(dispatched=NOW - 20 * 60))
        self.assertIsNotNone(self.decide())
        self.roster("seat name=seat-a from=seat-a terminal=t-1")
        self.assertIsNotNone(self.decide())

    def entry(self, mode, state="idle"):
        seatwait.register(self.records, "seat-a", SEAT_SESSION, mode)
        if state == "waiting":
            seatwait.move(self.records, "seat-a", "waiting")

    def test_a_waiting_seat_and_an_every_turn_seat_that_may_still_be_there(self):
        for mode, state in (("ask", "waiting"), ("every-turn", "idle")):
            self.entry(mode, state)
            for pid in ({"pid": 100, "pid_start": PID_START}, {}):  # alive, and unknown
                self.seat_state(**pid)
                self.assertIsNone(self.decide(), (mode, pid))
        self.assertEqual(self.stopped(), ["seats"] * 4)
        self.entry("ask")  # idle and asked: the control
        self.assertIsNotNone(self.decide())

    def test_an_entry_of_a_seat_that_ended_or_is_gone_does_not_count(self):
        for mode, state in (("ask", "waiting"), ("every-turn", "idle")):
            self.entry(mode, state)
            self.seat_state(event="end", pid=100, pid_start=PID_START)
            self.assertIsNotNone(self.decide(), (mode, "ended"))
            self.seat_state(pid=999, pid_start=PID_START)
            self.assertIsNotNone(self.decide(), (mode, "gone"))

    def test_an_entry_with_no_candidate_session_keeps_the_fifteen_minutes(self):
        self.entry("every-turn")
        self.assertWarns()
        self.roster(self.seat_row(dispatched=NOW - 5 * 60))
        self.assertIsNone(self.decide())

    def test_the_orchestrators_own_session_is_not_a_seat(self):
        work = os.path.join(self.tmp, "work")
        os.makedirs(os.path.join(work, ".git"))
        self.roster("seat name=seat-a from=seat-a worktree=%s dispatched=%s" % (work, iso(NOW - 7200)))
        self.state(SESSION, cwd=work, turn="open", pid=100, pid_start=PID_START, prompt_at=iso(NOW - 30))
        self.assertWarns()

    def test_a_retired_row_does_not_count(self):
        self.roster("retired name=seat-a from=seat-a terminal=t-1")
        self.seat_state(turn="open", pid=100, pid_start=PID_START)
        self.assertWarns()


class LogTests(Case):
    def test_the_next_stop_writes_one_outcome(self):
        self.assertWarns()
        self.decide(data=payload("Done."), now=NOW + 90)
        self.decide(data=payload("Done."), now=NOW + 120)
        outcomes = [ln for ln in self.lines() if "outcome_of" in ln]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["seconds"], 90)
        self.assertEqual(outcomes[0]["outcome_of"], self.lines()[0]["id"])

    def test_a_muted_fire_gets_no_outcome(self):
        self.assertMuted("time", left=0)
        self.decide(data=payload("Done."), now=NOW + 90)
        self.assertEqual(len(self.lines()), 1)

    def test_the_log_is_private_and_pruned(self):
        self.assertWarns()
        path = os.path.join(self.data, "prose-ask", idlestop.LOG_NAME)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.decide(data=payload("Done."), now=NOW + 15 * 24 * 3600)
        self.assertEqual(self.lines(), [])


if __name__ == "__main__":
    unittest.main()
