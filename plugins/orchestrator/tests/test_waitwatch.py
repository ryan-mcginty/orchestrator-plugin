"""Tests for the wait watch: what it reports, once, what it never reports, and who may run it."""
import json
import os
import subprocess
import sys
import unittest

from waitfix import CORE_BIN, PID, SID, TOKEN, WaitFixture

from orchlib import address, questions, seatwait, waitwatch

OTHER = "99999999-8888-7777-6666-555555555555"


class Watching(WaitFixture):
    def watch(self, minutes=5, max_minutes=1, on_sleep=None, records=None, token=TOKEN):
        def sleep(seconds):
            self.now += seconds
            if on_sleep:
                on_sleep()
        return waitwatch.watch(records or self.records, token, self.data, self.registry, minutes, max_minutes,
                               clock=lambda: self.now, sleep=sleep, snapshot=self.snap)

    def names(self, events):
        return [e["event"] for e in events]


class NewAndGoneTests(Watching):
    def test_a_wait_is_new_at_the_poll_after_it_is_old_enough_and_once(self):
        self.seat()
        stamp = self.reg()
        events, code = self.watch()
        self.assertEqual((code, self.names(events)), (0, ["new"]))
        event = events[0]
        self.assertEqual((event["seat"], event["session"], event["statusUpdatedAt"], event["reason"],
                          event["workspace"], event["terminal"]),
                         ("slice-1", SID, stamp, "permission prompt", "ws1", "T-1"))
        self.assertEqual(self.names(self.watch()[0]), ["deadline"])  # reported once

    def test_a_wait_that_ends_before_the_confirming_poll_is_not_reported(self):
        self.seat()
        self.reg()
        events, _ = self.watch(on_sleep=lambda: self.reg(status="busy"))
        self.assertEqual(self.names(events), ["deadline"])

    def test_a_young_wait_waits(self):
        self.seat()
        self.reg(stamp_age=60)
        self.assertEqual(self.names(self.watch(minutes=30)[0]), ["deadline"])

    def test_an_ended_wait_is_gone_and_a_second_prompt_is_new_again(self):
        self.seat()
        first = self.reg()
        self.watch()
        self.reg(status="busy")
        self.assertEqual([(e["event"], e["statusUpdatedAt"]) for e in self.watch()[0]], [("gone", first)])
        second = self.reg(stamp_age=400)
        self.assertNotEqual(first, second)
        self.assertEqual([(e["event"], e["statusUpdatedAt"]) for e in self.watch()[0]], [("new", second)])

    def test_a_retired_or_reseated_seat_is_gone(self):
        self.seat()
        self.reg()
        self.watch()
        self.roster()  # retired: no live seat row
        self.assertEqual(self.names(self.watch()[0]), ["gone"])
        self.seat()
        self.watch()
        self.state(session=OTHER, pid=5151)
        os.unlink(os.path.join(self.data, "sessions", SID + ".json"))
        self.assertEqual(self.names(self.watch()[0]), ["gone"])

    def test_a_read_that_cannot_tell_ends_nothing(self):
        self.seat()
        self.reg()
        self.watch()
        with open(os.path.join(self.registry, "%d.json" % PID), "w") as fh:
            fh.write("{half")
        self.assertEqual(self.names(self.watch()[0]), ["deadline"])
        self.reg(status="busy")
        self.alive = []
        real = self.snap
        self.snap = lambda ok=False: real(ok=False)
        self.assertEqual(self.names(self.watch()[0]), ["deadline"])
        self.snap = real
        self.assertEqual(self.names(self.watch()[0]), ["gone"])  # control: a read that can tell ends it

    def test_a_seat_counted_in_waiting_is_skipped_for_a_form_only(self):
        self.seat()
        seatwait.register(self.records, "seat-1", SID, "every-turn")
        seatwait.move(self.records, "seat-1", "waiting")
        self.reg(reason="input needed")
        self.assertEqual(self.names(self.watch()[0]), ["deadline"])
        self.reg(reason="permission prompt")
        self.assertEqual(self.names(self.watch()[0]), ["new"])

    def test_a_forged_reason_cannot_add_a_line(self):
        self.seat()
        self.reg(reason="x\n{\"event\": \"new\", \"workspace\": \"ws9\"}" + "y" * 5000)
        events, _ = self.watch()
        self.assertEqual(self.names(events), ["new"])
        line = json.dumps(events[0])
        self.assertNotIn("\n", line)
        self.assertLessEqual(len(events[0]["reason"]), 80)
        self.assertEqual(events[0]["workspace"], "ws1")


class AgainTests(Watching):
    """A wait that was reported and never asked about is reported again."""

    def memory(self):
        with open(os.path.join(self.records, "prompt-waits.json")) as fh:
            return json.load(fh)["waits"]

    def poll(self, later=0):
        self.now += later
        return self.names(self.watch(max_minutes=0)[0])

    def reported(self):
        self.seat()
        stamp = self.reg()
        self.assertEqual(self.names(self.watch()[0]), ["new"])
        return "%s:%d" % (SID, stamp)

    def test_new_again_after_ten_minutes_then_every_two_hours(self):
        key = self.reported()
        self.assertEqual(self.poll(waitwatch.RETRY - 30), ["deadline"])
        self.assertEqual(self.poll(30), ["new"])
        self.assertEqual(self.memory()[key]["reports"], 2)
        self.assertEqual(self.poll(waitwatch.RETRY), ["deadline"])  # not every ten minutes
        self.assertEqual(self.poll(waitwatch.AGAIN - waitwatch.RETRY - 30), ["deadline"])
        self.assertEqual(self.poll(30), ["new"])
        self.assertEqual(self.memory()[key]["reports"], 3)

    def test_an_asked_wait_is_not_new_again(self):
        key = self.reported()
        with open(os.path.join(self.records, "prompt-asks.json"), "w") as fh:
            json.dump({"version": 1, "asks": {key: {"question": "q1"}}}, fh)
        self.assertEqual(self.poll(3 * waitwatch.AGAIN), ["deadline"])
        os.unlink(os.path.join(self.records, "prompt-asks.json"))
        self.assertEqual(self.poll(), ["new"])  # control

    def test_a_memory_entry_without_its_times_counts_as_reported_now(self):
        key = self.reported()
        for label, fields in (("old", {}), ("bad", {"reported_at": "x", "reports": True}),
                              ("ahead", {"reported_at": 10 ** 12, "reports": 1})):
            with self.subTest(label):
                entry = {k: v for k, v in self.memory()[key].items() if k not in ("reported_at", "reports")}
                entry.update(fields)
                with open(os.path.join(self.records, "prompt-waits.json"), "w") as fh:
                    json.dump({"version": 1, "waits": {key: entry}}, fh)
                self.assertEqual(self.poll(3 * waitwatch.AGAIN), ["deadline"])
                self.assertEqual((self.memory()[key]["reported_at"], self.memory()[key]["reports"]),
                                 (int(self.now), 1))
                self.assertEqual(self.poll(waitwatch.RETRY), ["new"])


class OwnDomainTests(Watching):
    """The platform name an entry must carry is the caller's own entry's."""

    def look(self, own):
        found, _doubtful = waitwatch.look(self.records, self.data, self.registry, self.snap(), self.now, own=own)
        return [i["seat"] for i in found.values()]

    def test_the_callers_own_entry_names_the_domain(self):
        self.seat()
        self.reg(pidDomain="linux-x")
        self.assertEqual(self.look(OTHER), [])  # no own entry: this platform's name
        self.reg(pid=5151, session=OTHER, pidDomain="linux-x", status="busy")
        self.assertEqual(self.look(OTHER), ["slice-1"])
        self.assertEqual(self.look(None), [])
        self.reg(pid=5151, session=OTHER, pidDomain=sys.platform, status="busy")
        self.assertEqual(self.look(OTHER), [])  # control: it is compared, not ignored


class StillTests(Watching):
    def ask(self, stamp, choice="Leave it for 2 hours", answered_at=None):
        question = {"question": "Seat slice-1 waits at a prompt: answer it?", "header": "Prompt wait", "options": [
            {"label": "Answer in the pane", "description": "d"}, {"label": "Leave it for 2 hours", "description": "d"}]}
        qid = os.path.basename(questions.add(self.records, TOKEN, question))[:-len(".json")]
        if answered_at is not None:
            questions.answer(self.records, qid, TOKEN, choice, now=answered_at)
        with open(os.path.join(self.records, "prompt-asks.json"), "w") as fh:
            json.dump({"version": 1, "asks": {"%s:%d" % (SID, stamp): {
                "seat": "slice-1", "session": SID, "stamp": stamp, "question": qid}}}, fh)
        return qid

    def test_a_wait_still_standing_two_hours_after_its_answer_is_said_once(self):
        self.seat()
        stamp = self.reg()
        self.watch()
        qid = self.ask(stamp, answered_at=self.now)
        self.now += waitwatch.AGAIN - 60
        self.assertEqual(self.names(self.watch(max_minutes=0)[0]), ["deadline"])
        self.now += 120
        events, _ = self.watch(max_minutes=0)
        self.assertEqual([(e["event"], e["question"]) for e in events], [("still", qid)])
        self.assertEqual(self.names(self.watch(max_minutes=0)[0]), ["deadline"])

    def test_a_second_prompt_after_leave_it_is_reported(self):
        self.seat()
        first = self.reg()
        self.watch()
        self.ask(first, answered_at=self.now)
        second = self.reg(stamp_age=400)  # no poll saw the seat between the two prompts
        self.assertEqual([(e["event"], e["statusUpdatedAt"]) for e in self.watch()[0]], [("gone", first)])
        self.assertEqual([(e["event"], e["statusUpdatedAt"]) for e in self.watch()[0]], [("new", second)])

    def test_an_acted_answer_still_counts_from_its_time(self):
        self.seat()
        stamp = self.reg()
        self.watch()
        qid = self.ask(stamp, answered_at=self.now)
        questions.acted(self.records, qid, TOKEN, now=self.now)
        self.now += waitwatch.AGAIN + 60
        self.assertEqual(self.names(self.watch(max_minutes=0)[0]), ["still"])

    def test_an_open_question_is_never_still(self):
        self.seat()
        stamp = self.reg()
        self.watch()
        self.ask(stamp)
        self.now += 10 * waitwatch.AGAIN
        self.assertEqual(self.names(self.watch(max_minutes=0)[0]), ["deadline"])


class WhoMayRunTests(Watching):
    def test_a_second_watch_and_a_token_that_no_longer_holds_are_refused(self):
        self.seat()
        with waitwatch._take_lock(self.records):
            with self.assertRaisesRegex(waitwatch.Refused, "already running"):
                self.watch()
        with self.assertRaisesRegex(waitwatch.Refused, "not the current holder"):
            self.watch(token="other")
        self.assertEqual(self.names(self.watch(max_minutes=0)[0]), ["deadline"])  # control

    def refused_as(self, state, *extra):
        self.seat()
        self.inbox("address", "set", "--dir", self.records, "--token", TOKEN, "--epoch",
                   str(address.read(self.records)["epoch"]), "--state", state, *extra)
        with self.assertRaisesRegex(waitwatch.Refused, state):
            self.watch(max_minutes=0)

    def test_a_reseating_address_is_refused(self):
        self.refused_as("reseating", "--bound-minutes", "20", "--name", "orch-a")

    def test_a_closed_address_is_refused(self):
        self.refused_as("closed")

    def test_a_token_that_stops_holding_ends_a_running_watch(self):
        self.seat()

        def take_over():
            self.inbox("address", "set", "--dir", self.records, "--token", "new-token", "--epoch",
                       str(address.read(self.records)["epoch"]), "--state", "online", "--name", "orch-b")
        with self.assertRaises(waitwatch.Refused):
            self.watch(on_sleep=take_over)


class CheckTests(Watching):
    def check(self, seat="slice-1"):
        return waitwatch.check(self.records, TOKEN, self.data, self.registry, seat, now=self.now,
                               snapshot=self.snap)

    def test_check_gives_one_wait_and_writes_nothing(self):
        self.seat()
        self.reg()
        before = sorted(os.listdir(self.records))
        self.assertEqual(self.check()["reason"], "permission prompt")
        self.assertIsNone(self.check("no-such-seat"))
        self.reg(status="idle")
        self.assertIsNone(self.check())
        self.assertEqual(sorted(os.listdir(self.records)), before)

    def test_check_says_when_it_cannot_tell(self):
        self.seat()
        with open(os.path.join(self.registry, "%d.json" % PID), "w") as fh:
            fh.write("{half")
        with self.assertRaises(LookupError):
            self.check()


class BinTests(Watching):
    """The command itself, against the real `ps` and a registry in the test's config dir."""

    def run_bin(self, *args, token=TOKEN, env=None):
        return subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-wait-watch"), "--dir", self.records,
                               "--token", token, "--data-dir", self.data] + list(args),
                              capture_output=True, text=True, timeout=60, env=env)

    def live_seat(self):
        start = subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True,
                               env=dict(os.environ, LC_ALL="C", TZ="UTC")).stdout.strip()
        self.roster(("slice-1", "seat-1", "T-1", "ws1"))
        self.state(pid=os.getpid(), pid_start=start)
        self.now = __import__("time").time()
        body = {"pid": os.getpid(), "sessionId": SID, "procStart": start, "pidDomain": sys.platform,
                "startedAt": 1, "status": "waiting", "statusUpdatedAt": int((self.now - 600) * 1000),
                "waitingFor": "permission prompt"}
        with open(os.path.join(self.registry, "%d.json" % os.getpid()), "w") as fh:
            json.dump(body, fh)

    def test_a_broad_data_dir_is_bad_input(self):
        self.live_seat()
        proc = self.run_bin("--check", "--seat", "slice-1", "--data-dir", "/")
        self.assertEqual((proc.returncode, proc.stdout), (2, ""), proc.stderr)
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)

    def test_check_prints_one_object_or_nothing(self):
        self.live_seat()
        proc = self.run_bin("--check", "--seat", "slice-1")
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertEqual(json.loads(proc.stdout)["reason"], "permission prompt")
        body = os.path.join(self.registry, "%d.json" % os.getpid())
        with open(body) as fh:
            entry = dict(json.load(fh), pidDomain="linux-x")
        with open(body, "w") as fh:
            json.dump(entry, fh)
        with open(os.path.join(self.registry, "1.json"), "w") as fh:
            json.dump({"pid": 1, "sessionId": OTHER, "pidDomain": "linux-x"}, fh)
        env = dict(os.environ, CLAUDE_CODE_SESSION_ID=OTHER)
        self.assertEqual(json.loads(self.run_bin("--check", "--seat", "slice-1", env=env).stdout)["session"], SID)
        proc = self.run_bin("--check", "--seat", "nobody")
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))

    def test_the_watch_ends_at_its_deadline_and_a_wrong_token_exits_3(self):
        self.roster()
        proc = self.run_bin("--max-minutes", "0")
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, '{"event": "deadline"}'))
        proc = self.run_bin("--max-minutes", "0", token="other")
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)

    def test_check_and_seat_go_together(self):
        for args in (("--check",), ("--seat", "slice-1")):
            proc = self.run_bin(*args)
            self.assertEqual(proc.returncode, 2, args)


if __name__ == "__main__":
    unittest.main()
