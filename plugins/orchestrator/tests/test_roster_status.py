"""`orch-roster status`: what Claude Code's session registry says the seat's session does now. Anything it cannot tie to
the seat's process is `unknown`, never a word a caller could act on."""
import json
import os
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
ROSTER = os.path.join(PLUGIN, "bin", "orch-roster")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

import waitfix
from orchlib import checkin, procs, sessionstatus
from waitfix import NOW, PID, SID, START, iso

OTHER = "99999999-2222-3333-4444-555555555555"
SINCE = int((NOW - 600) * 1000)
LINE = "status idle since %d session %s version 2.1.358" % (SINCE, SID)


class StatusCase(waitfix.WaitFixture):
    def reg(self, **fields):
        fields.setdefault("status", "idle")
        fields.setdefault("version", "2.1.358")
        return super().reg(**fields)

    def seat_status(self, snapshot=None, seat="slice-1", **kwargs):
        return sessionstatus.read(self.data, self.registry, snapshot or self.snap(), NOW, records=self.records,
                                  seat=seat, **kwargs)

    def session_status(self, session=SID, snapshot=None, **kwargs):
        return sessionstatus.read(self.data, self.registry, snapshot or self.snap(), NOW, session=session, **kwargs)

    def assert_both_unknown(self, needle="", snapshot=None):
        for name, answer in (("seat", self.seat_status(snapshot)), ("session", self.session_status(snapshot=snapshot))):
            with self.subTest(form=name):
                self.assertEqual(answer[0], "unknown", answer)
                self.assertIn(needle, answer[1])
                self.assertIn(self.registry, answer[1])


class WordTests(StatusCase):
    def test_each_word_is_read_in_both_forms(self):
        self.seat()
        for word in ("idle", "busy", "shell", "waiting"):
            with self.subTest(word=word):
                self.reg(status=word)
                line = LINE.replace("idle", word)
                self.assertEqual(self.seat_status(), ("status", line))
                self.assertEqual(self.session_status(), ("status", line))

    def test_a_word_that_is_not_one_of_them_is_unknown(self):
        self.seat()
        for word in ("Idle", "sleeping", "", None, 1, ["idle"], {"idle": 1}, True):
            with self.subTest(word=word):
                self.reg(status=word)
                self.assert_both_unknown()

    def test_a_time_that_is_no_plain_int_in_range_is_unknown(self):
        self.seat()
        for stamp in (None, True, "1", 1.5, int((NOW + 120) * 1000), int((NOW - 7200) * 1000)):
            with self.subTest(stamp=stamp):
                self.reg(statusUpdatedAt=stamp)
                self.assert_both_unknown()
        self.reg(statusUpdatedAt=int((NOW + 30) * 1000))  # within the slack
        self.assertEqual(self.seat_status()[0], "status")

    def test_a_version_that_is_not_one_token_is_unknown(self):
        self.seat()
        for version in (None, "", 2, "2.1 x", "a\nstatus idle"):
            with self.subTest(version=version):
                self.reg(version=version)
                self.assert_both_unknown("version")


class EntryTests(StatusCase):
    def test_two_living_entries_are_unknown(self):
        self.seat()
        self.reg()
        self.reg(pid=5151)
        self.alive = [(PID, START), (5151, START)]
        self.assert_both_unknown()

    def test_a_dead_entry_does_not_hide_the_living_one(self):
        self.seat()
        self.reg()
        self.reg(pid=5151, status="busy")
        self.assertEqual(self.seat_status(), ("status", LINE))
        self.assertEqual(self.session_status(), ("status", LINE))

    def test_a_dead_process_and_another_start_are_unknown(self):
        self.seat()
        self.reg()
        for alive in ([], [(PID, "Fri Dec 18 22:00:00 2026")]):
            with self.subTest(alive=alive):
                self.alive = alive
                self.assert_both_unknown()

    def test_an_untrusted_process_list_is_unknown(self):
        self.seat()
        self.reg()
        self.assert_both_unknown(snapshot=self.snap(ok=False))

    def test_a_clear_is_unknown_for_the_session_before_it(self):
        self.seat()
        self.reg(session=OTHER)  # the same process, a new session id: the old state still names the old one
        self.assert_both_unknown()

    def test_no_state_is_unknown(self):
        self.seat()
        os.unlink(os.path.join(self.data, "sessions", SID + ".json"))
        self.reg()
        self.assert_both_unknown()

    def test_an_ended_session_is_unknown(self):
        self.seat()
        self.state(event="end")
        self.reg()
        self.assert_both_unknown()

    def test_a_state_of_another_process_than_the_entrys_is_unknown(self):
        self.seat()
        self.reg()
        self.alive = [(PID, START), (7, START)]
        for fields in ({"pid": 7}, {"pid": None}, {"pid": "4242"}, {"pid": True}, {"pid_start": None},
                       {"pid_start": "Fri Dec 18 22:38:44 2026"}):
            with self.subTest(fields=fields):
                self.state(**fields)
                self.assert_both_unknown("process")
        self.state(pid_start="Fri Dec 18 22:38:42 2026")  # within the slack
        self.assertEqual(self.seat_status(), ("status", LINE))

    def test_the_callers_entry_says_the_pid_domain(self):
        self.seat()
        self.reg(pidDomain="other")
        self.assert_both_unknown()
        with open(os.path.join(self.registry, "8.json"), "w") as fh:
            json.dump({"pid": 8, "sessionId": OTHER, "pidDomain": "other"}, fh)
        self.assertEqual(self.seat_status(own=OTHER), ("status", LINE))


class RowTests(StatusCase):
    def test_a_retired_or_unknown_seat_is_unknown(self):
        self.seat()
        self.reg()
        self.assertEqual(self.seat_status(seat="gone")[0], "unknown")
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("retired name=slice-1\n")
        self.assertEqual(self.seat_status()[0], "unknown")

    def test_a_row_newer_than_the_state_is_unknown_for_the_seat_only(self):
        self.seat()
        self.reg()
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write(self.rows[0].replace(iso(NOW - 7200), iso(NOW - 60)) + "\n")
        self.assertEqual(self.seat_status()[0], "unknown")
        self.assertEqual(self.session_status(), ("status", LINE))  # the id was read at the gate; the row moved since

    def test_no_match_beside_an_unreadable_state_file_cannot_be_told(self):
        self.roster(("slice-1", "seat-1", "T-1", "ws1"))
        self.assertIn("no session state matches", self.seat_status()[1])  # control: every file was read
        with open(os.path.join(self.data, "sessions", OTHER + ".json"), "w") as fh:
            fh.write("not json")
        self.assertIn("cannot be told", self.seat_status()[1])

    def test_untold_is_several_or_none_beside_an_unreadable_file(self):
        self.assertEqual([checkin.untold(status, unreadable) for status, unreadable in
                          (("ambiguous", 0), ("none", 1), ("none", 0), ("ok", 1))], [True, True, False, False])

    def test_a_state_on_another_terminal_than_the_rows_is_unknown(self):
        self.roster(("slice-1", "seat-1", "T-2", "ws1"))
        self.state(terminal="T-1", terminals_before=[{"id": "T-2", "until": iso(NOW - 900)}])
        self.reg()
        answer = self.seat_status()
        self.assertEqual(answer[0], "unknown")
        self.assertIn("terminal", answer[1])

    def test_a_roster_that_cannot_be_read_is_unknown(self):
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("nonsense line\n")
        self.assertEqual(self.seat_status()[0], "unknown")
        os.unlink(os.path.join(self.records, "roster"))
        self.assertEqual(self.seat_status()[0], "unknown")


class StatusCliTests(StatusCase):
    """`orch-roster status` against a real live process: the test's own child stands in for a Claude process."""

    def live(self, **fields):
        pid, start = waitfix.start_child(self)
        now = time.time()
        self.state(pid=pid, pid_start=start, at=iso(now))
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("seat name=slice-1 from=seat-1 terminal=T-1 workspace=ws1\n")
        body = {"pid": pid, "sessionId": SID, "procStart": start, "pidDomain": sys.platform,
                "startedAt": int((now - 60) * 1000), "status": "idle", "statusUpdatedAt": int(now * 1000),
                "version": "2.1.358"}
        body.update(fields)
        with open(os.path.join(self.registry, "%d.json" % pid), "w") as fh:
            json.dump(body, fh)
        return body

    def run_cli(self, *args):
        return subprocess.run([sys.executable, ROSTER, "status"] + list(args) + ["--data-dir", self.data],
                              capture_output=True, text=True, timeout=30)

    def test_both_forms_print_one_status_line(self):
        body = self.live()
        want = "status idle since %d session %s version 2.1.358\n" % (body["statusUpdatedAt"], SID)
        for args in (("--dir", self.records, "--seat", "slice-1"), ("--session", SID)):
            with self.subTest(args=args[0]):
                proc = self.run_cli(*args)
                self.assertEqual((proc.returncode, proc.stdout), (0, want), proc.stderr)

    def test_unknown_is_exit_1_with_one_line(self):
        self.live(status="sleeping")
        proc = self.run_cli("--session", SID)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(proc.stdout.startswith("unknown "), proc.stdout)
        self.assertEqual(len(proc.stdout.splitlines()), 1)

    def test_it_writes_nothing(self):
        self.live()
        before = sorted(os.listdir(self.records))
        self.run_cli("--dir", self.records, "--seat", "slice-1")
        self.assertEqual(sorted(os.listdir(self.records)), before)

    def test_bad_input(self):
        for args in (("--session", "a b"), ("--seat", "slice-1"), (), ("--session", SID, "--seat", "slice-1"),
                     ("--dir", self.records), ("--session", SID, "--seat", "")):
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
                self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()
