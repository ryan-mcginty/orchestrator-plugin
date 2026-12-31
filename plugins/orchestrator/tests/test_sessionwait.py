"""Tests for `sessionwait`: a wait is read only from an entry that passes every check, and a read that cannot tell says
so instead of saying there is no wait."""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import procs, sessionwait

SID = "11111111-2222-3333-4444-555555555555"
START = "Fri Dec 18 22:38:41 2026"
NOW = 1798000000.0
STARTED = int((NOW - 3600) * 1000)
STAMP = int((NOW - 600) * 1000)


def snap(*rows, ok=True):
    return procs.Snapshot([{"pid": pid, "ppid": 1, "etime_s": 5, "start": start, "argv": "claude", "cwd": None}
                           for pid, start in rows], False, ok)


class WaitCase(unittest.TestCase):
    def setUp(self):
        self.registry = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.registry, True)

    def reg(self, pid=4242, name=None, raw=None, **fields):
        body = {"pid": pid, "sessionId": SID, "procStart": START, "pidDomain": sys.platform, "startedAt": STARTED,
                "status": "waiting", "statusUpdatedAt": STAMP, "waitingFor": "permission prompt"}
        body.update(fields)
        with open(os.path.join(self.registry, name or "%d.json" % pid), "w") as fh:
            fh.write(json.dumps(body) if raw is None else raw)

    def wait(self, snapshot=None, **kwargs):
        return sessionwait.wait_of(sessionwait.read_registry(self.registry), SID, snapshot or snap((4242, START)),
                                   NOW, **kwargs)


class ReadTests(WaitCase):
    def test_a_permission_prompt_is_a_wait(self):
        self.reg()
        self.assertEqual(self.wait(), {"session": SID, "stamp": STAMP, "reason": "permission prompt"})

    def test_each_drop_rule(self):
        for label, change in (
                ("pid is not the file name", {"name": "99.json"}),
                ("another pidDomain", {"pidDomain": "elsewhere"}),
                ("a float time", {"statusUpdatedAt": float(STAMP)}),
                ("a bool time", {"startedAt": True}),
                ("stamp before start", {"statusUpdatedAt": STARTED - 1}),
                ("stamp in the future", {"statusUpdatedAt": int((NOW + 61) * 1000)}),
                ("not waiting", {"status": "busy"}),
                ("another start", {"procStart": "Fri Dec 18 22:00:00 2026"}),
                ("no start", {"procStart": None}),
        ):
            with self.subTest(label):
                for name in os.listdir(self.registry):
                    os.unlink(os.path.join(self.registry, name))
                self.reg(**change)
                self.assertIsNone(self.wait())
        for name in os.listdir(self.registry):
            os.unlink(os.path.join(self.registry, name))
        self.reg()
        self.assertIsNotNone(self.wait())  # control: the unchanged entry is a wait
        self.assertIsNone(self.wait(snap()))  # its process is gone

    def test_waiting_with_no_reason_is_still_a_wait(self):
        for raw in (None, "  ", 7, "\x1b\x07"):
            with self.subTest(raw=raw):
                self.reg(waitingFor=raw)
                self.assertEqual(self.wait()["reason"], "no reason given")

    def test_stamp_just_ahead_is_within_the_slack(self):
        self.reg(statusUpdatedAt=int((NOW + 59) * 1000))
        self.assertIsNotNone(self.wait())

    def test_two_live_entries_naming_the_session_cannot_be_told_apart(self):
        self.reg()
        self.reg(pid=4243)
        self.assertEqual(self.wait(snap((4242, START), (4243, START))), sessionwait.UNKNOWN)

    def test_a_dead_processs_entry_does_not_hide_the_live_one(self):
        self.reg()
        self.reg(pid=4243, status="idle")
        self.assertEqual(self.wait()["stamp"], STAMP)  # only 4242 runs
        self.assertIsNone(self.wait(snap()))

    def test_what_cannot_be_read_is_unknown_not_gone(self):
        self.reg()
        self.assertEqual(self.wait(snap(ok=False)), sessionwait.UNKNOWN)
        self.reg(raw="{half a wr")
        self.assertEqual(self.wait(pid=4242), sessionwait.UNKNOWN)
        self.assertIsNone(self.wait(pid=7))  # control: another process's bad file is no doubt about this one
        self.assertEqual(sessionwait.wait_of(sessionwait.read_registry(self.registry + "/no"), SID, snap(), NOW),
                         sessionwait.UNKNOWN)

    def test_a_counted_form_is_skipped_and_only_a_form(self):
        self.reg(waitingFor="input needed")
        self.assertIsNone(self.wait(counted_form=True))
        self.assertIsNotNone(self.wait(counted_form=False))
        self.reg(waitingFor="permission prompt")  # a subagent's prompt under a seat already counted
        self.assertEqual(self.wait(counted_form=True)["reason"], "permission prompt")

    def test_a_reason_is_one_short_printable_line(self):
        self.reg(waitingFor="input\nworkspace=ws9 \x1b[31m" + "x" * 5000)
        reason = self.wait()["reason"]
        self.assertNotIn("\n", reason)
        self.assertNotIn("\x1b", reason)
        self.assertLessEqual(len(reason), sessionwait.REASON_MAX)
        self.reg(waitingFor="a\U000e0041b")  # a tag character is not printable either
        self.assertEqual(self.wait()["reason"], "a b")


if __name__ == "__main__":
    unittest.main()
