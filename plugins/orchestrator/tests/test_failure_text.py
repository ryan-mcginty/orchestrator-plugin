"""The Paradev preset prints a host command's error text as one clean line (`paradevws.failure_text`): one test of the
helper and one site of each module that calls it."""
import os
import subprocess
import sys
import tempfile
import shutil
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True
import branchdelete  # (after the sys.path line that makes it importable)
import closeguard
import closerun
import launcher
import ownworkspace
import paradevws
import seatreseat
import selfreseat
import shellprocs
import workspacemark

# two lines with an escape and a bell, the shape a host CLI can print
SAID = "first \x1b[31m\nsecond\x07 end\n"
WHOLE = "first [31m second end"
LAST = "second end"


def done(code=1, stdout="", stderr=SAID):
    return subprocess.CompletedProcess(["x"], code, stdout, stderr)


def call(*a, **k):
    return done()


class Helper(unittest.TestCase):
    def test_control_characters_and_newlines_become_one_line(self):
        self.assertEqual(paradevws.failure_text(SAID, 7), WHOLE)

    def test_the_last_line_form(self):
        self.assertEqual(paradevws.failure_text(SAID, 7, last_line=True), LAST)

    def test_a_long_text_is_cut_to_the_limit(self):
        got = paradevws.failure_text("x" * 500, 7)
        self.assertEqual((len(got), got[-3:]), (paradevws.FAILURE_LIMIT, "..."))
        self.assertEqual(len(paradevws.failure_text("x" * 500, 7, limit=300)), 300)

    def test_nothing_said_gives_the_fallback(self):
        for text in ("", " \n ", None, "\x07\n"):
            self.assertEqual(paradevws.failure_text(text, 7), 7, repr(text))
            self.assertEqual(paradevws.failure_text(text, 7, last_line=True), 7, repr(text))


class Sites(unittest.TestCase):
    def raised(self, kind, fn, *args, **kw):
        with self.assertRaises(kind) as ctx:
            fn(*args, **kw)
        return str(ctx.exception)

    def test_paradevws_workspace_list(self):
        with mock.patch.object(paradevws, "run", call):
            self.assertEqual(self.raised(paradevws.Stop, paradevws.entries), "superset workspaces list failed: " + WHOLE)

    def test_branchdelete_delete(self):
        with mock.patch.object(branchdelete, "git", call):
            self.assertEqual(branchdelete.delete("/r", "topic"), LAST)
            self.assertEqual(branchdelete.delete("/r", "topic", detach_in="/w"), "could not detach /w: " + LAST)

    def test_closeguard_token_and_archive(self):
        self.assertEqual(self.raised(paradevws.Stop, closeguard.check_token, call, "/r", "t"),
                         "cannot read the address: " + WHOLE)
        self.assertEqual(closeguard.archive_failure(done(), "ws"), "workspaces archive failed: " + WHOLE)

    def test_closerun_address_and_roster(self):
        self.assertEqual(self.raised(closerun.Refused, closerun.read_address, call, "/r", None, {}, False),
                         "cannot read the address: " + WHOLE)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(tmp, "roster"), "w") as fh:
            fh.write("x\n")
        self.assertEqual(self.raised(closerun.Refused, closerun.read_roster, call, tmp),
                         "the roster file is not readable (%s)" % LAST)
        # stdout stands in when stderr is empty
        self.assertEqual(self.raised(closerun.Refused, closerun.read_roster,
                                     lambda *a: done(stdout=SAID, stderr=""), tmp),
                         "the roster file is not readable (%s)" % LAST)

    def test_launcher_timed_out_check(self):
        with mock.patch.object(launcher, "launcher_version", lambda *a: ((2, 0, 13), "2.0.13")), \
                mock.patch.object(launcher, "check_command", lambda launch: ["x"]), \
                mock.patch.object(launcher, "run", lambda *a, **k: done(124)):
            state, why = launcher.model_check("claude", "m", ["x"], "ws", 1)
        self.assertEqual(state, "cannot")
        self.assertIn("the check call %s, so a session" % WHOLE, why)

    def test_ownworkspace_locate_and_address(self):
        with mock.patch.object(paradevws, "run", call):
            self.assertEqual(self.raised(paradevws.Stop, ownworkspace.address_fields, "/r"),
                             "orch-inbox address get failed: " + WHOLE)
            note = ownworkspace.locate_prev({"state": "online", "session": "s", "prev_session": "p"}, "s")[1]
        self.assertIn("orch-roster locate exit 1: %s; " % LAST, note)
        # with no stderr the first line of stdout stands in, cleaned too
        with mock.patch.object(paradevws, "run", lambda *a: done(9, "odd\x07 out\n", "")):
            note = ownworkspace.locate_prev({"state": "online", "session": "s", "prev_session": "p"}, "s")[1]
        self.assertIn("orch-roster locate exit 9: odd out; ", note)
        # the reason an `unlocated` answer gives comes from the same stdout
        with mock.patch.object(paradevws, "run", lambda *a: done(1, "unlocated gone\x1b[31m\x07now\n", "")):
            note = ownworkspace.locate_prev({"state": "online", "session": "s", "prev_session": "p"}, "s")[1]
        self.assertTrue(note.endswith("(gone [31m now)"), note)

    def test_workspacemark_address_count_and_rename(self):
        with mock.patch.object(workspacemark, "run", call):
            self.assertEqual(self.raised(paradevws.Stop, workspacemark.holds, "/r", "t"),
                             "cannot read the address: " + WHOLE)
            self.assertEqual(self.raised(paradevws.Stop, workspacemark.count_by_hand, "/r"),
                             "cannot count the open questions: " + WHOLE)
            self.assertIn("was not changed: " + WHOLE,
                          self.raised(paradevws.Stop, workspacemark.rename, {"id": "w"}, "n"))

    def test_workspacemark_hook_sync(self):
        with mock.patch.object(workspacemark.subprocess, "run", lambda *a, **k: done(2)):
            self.assertIn("(exit 2: %s): update it" % LAST,
                          self.raised(paradevws.Stop, workspacemark.hook_sync, "/core", "{}", {}))

    def test_selfreseat_address(self):
        with mock.patch.object(selfreseat, "run", call):
            self.assertEqual(self.raised(paradevws.Stop, selfreseat.address_get, "/r"),
                             "cannot read the address: " + WHOLE)

    def test_shellprocs_failed_ps(self):
        self.assertEqual(shellprocs.read_table(call, ["ps"])[2], WHOLE)
        self.assertEqual(shellprocs.read_table(lambda *a: done(3, stderr=" \n"), ["ps"])[2], "ps exited 3")
        self.assertEqual(len(shellprocs.read_table(lambda *a: done(stderr="x\n" * 2000), ["ps"])[2]),
                         paradevws.FAILURE_LIMIT)

    def test_seatreseat_roster_and_lint(self):
        ctx = mock.Mock(records="/r", continuation="/c", call=call)
        self.assertEqual(self.raised(paradevws.Stop, seatreseat.seat_row, ctx), "orch-roster show failed: " + LAST)
        self.assertIn("the first: %s). Run" % WHOLE, self.raised(paradevws.Stop, seatreseat.check_lint, ctx))


if __name__ == "__main__":
    unittest.main()
