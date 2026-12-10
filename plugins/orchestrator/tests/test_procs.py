"""Tests for orchlib.procs: the batched cwd/age/argv probe and the classification of processes by ancestry.

Fixtures: tests/fixtures/procs/seat.{ps,lsof} are HAND-BUILT with invented pids, names and paths (`/w/wt`, `/w/cfg`,
`/opt/bin`), shaped on a capture of a live Claude session on macOS. The shapes taken from that capture:
  - the `lsof -a -d cwd -Fpn` record layout (`p<pid>` / `fcwd` / `n<path>`);
  - the `ps -A -o pid=,ppid=,etime=,lstart=,args=` row layout under `LC_ALL=C TZ=UTC`, including the double space
    in a one-digit day of `lstart`;
  - the Bash tool's wrapper argv (`<shell> -c source <config>/shell-snapshots/<snapshot>.sh 2>/dev/null || true &&
    ... && eval '<command>' < /dev/null && pwd -P >| <file>`), and a wrapper under a wrapper;
  - the Claude process's children: a `<defunct>` child, `caffeinate`, two `node ... pnpm dlx <server>` MCP launchers
    each with a node child and a server grandchild, and the parent login shell (`zsh -l`);
  - a status line script (`bash <path>`) and a detached daemon (ppid 1) whose cwd is the worktree.
Every pid, path and name in the files is invented. The rows built inside the tests are synthetic. Every fake `ps` prints
the caller's own pid row, as a real one does.
"""
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
FIX = os.path.join(HERE, "fixtures", "procs")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import procs

WT = "/w/wt"
SEAT = 300
SEAT_AGE = 11306
WRAP = ("/bin/zsh -c source /w/cfg/shell-snapshots/snapshot-zsh-1700000000000-abc123.sh 2>/dev/null || true && "
        "\\builtin setopt NO_EXTENDED_GLOB NO_EQUALS 2>/dev/null || true && "
        "{ \\builtin unalias -- 'which'; \\builtin unset -f -- 'which'; } >/dev/null 2>&1 || true && "
        "eval '%s' < /dev/null && pwd -P >| /tmp/claude-ab12-cwd")


def row(pid, ppid, age, argv, cwd=WT, start=None):
    return {"pid": pid, "ppid": ppid, "etime_s": age, "start": start or "Thu Dec  3 10:00:00 2026", "argv": argv,
            "cwd": cwd}


def snap(*rows):
    return procs.Snapshot(list(rows), True, True)


def seat_row():
    return row(SEAT, 210, SEAT_AGE, "/opt/bin/claude --permission-mode acceptEdits")


def pids(items):
    return [p["pid"] for p in items]


def classify(rows, own=900, seat=SEAT):
    return procs.classify(snap(*rows), WT, own, seat)


class FakeBin(object):
    """A directory that is the whole PATH: a fake `ps` and (optionally) a fake `lsof`."""

    def __init__(self, test):
        self.dir = tempfile.mkdtemp()
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.env_file = os.path.join(self.dir, "ps-env.txt")
        self.lsof_called = os.path.join(self.dir, "lsof-called")

    def _script(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n" + body)
        os.chmod(path, stat.S_IRWXU)

    def ps(self, fixture=None, text=None, rc=0):
        if text is not None:
            fixture = os.path.join(self.dir, "ps.txt")
            with open(fixture, "wb") as handle:
                handle.write(text if isinstance(text, bytes) else text.encode("utf-8"))
        self._script("ps", "printf 'LC_ALL=%%s TZ=%%s\\n' \"$LC_ALL\" \"$TZ\" > '%s'\n/bin/cat '%s'\nexit %d\n"
                     % (self.env_file, fixture, rc))

    def lsof(self, fixture=None, text=None, rc=0):
        if text is not None:
            fixture = os.path.join(self.dir, "lsof.txt")
            with open(fixture, "wb") as handle:
                handle.write(text if isinstance(text, bytes) else text.encode("utf-8"))
        self._script("lsof", ": > '%s'\n/bin/cat '%s'\nexit %d\n" % (self.lsof_called, fixture, rc))


def ps_text(rows):
    lines = []
    for r in rows:
        age = r["etime_s"]
        lines.append("%5d %5d %02d:%02d:%02d %s %s" % (r["pid"], r["ppid"], age // 3600, age % 3600 // 60, age % 60,
                                                       r["start"], r["argv"]))
    return "\n".join(lines) + "\n"


class ProbeCase(unittest.TestCase):
    def probe(self, fake, proc_root="/nonexistent-proc", own=900):
        with mock.patch.dict(os.environ, {"PATH": fake.dir}):
            return procs.snapshot(proc_root=proc_root, own_pid=own)

    def own_row_text(self, pid=900):
        return ps_text([row(pid, 1, 5, "python3 -I check-in.py")])


class TestParsing(unittest.TestCase):
    def test_parse_etime_forms(self):
        self.assertEqual(procs.parse_etime("05:07"), 307)
        self.assertEqual(procs.parse_etime("01:02:03"), 3723)
        self.assertEqual(procs.parse_etime("2-01:02:03"), 176523)
        for bad in ("x", "", "5", "1:2:3:4", "2-05:07", "01:2"):
            with self.assertRaises(ValueError):
                procs.parse_etime(bad)

    def test_in_tree_components(self):
        self.assertTrue(procs.in_tree("/a/wt", "/a/wt"))
        self.assertTrue(procs.in_tree("/a/wt/x", "/a/wt"))
        self.assertFalse(procs.in_tree("/a/wt2", "/a/wt"))
        self.assertFalse(procs.in_tree("/a", "/a/wt"))
        self.assertFalse(procs.in_tree(None, "/a/wt"))

    def test_in_tree_symlinked_root(self):
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        os.mkdir(os.path.join(base, "real"))
        os.mkdir(os.path.join(base, "real", "sub"))
        os.symlink(os.path.join(base, "real"), os.path.join(base, "link"))
        self.assertTrue(procs.in_tree(os.path.join(base, "real", "sub"), os.path.join(base, "link")))
        self.assertTrue(procs.in_tree(os.path.join(base, "link", "sub"), os.path.join(base, "real")))

    def test_tool_argv_strips_snapshot_preamble(self):
        self.assertEqual(procs.tool_argv(WRAP % "while true; do sleep 60; done"), "while true; do sleep 60; done")
        self.assertEqual(procs.tool_argv(WRAP % "echo it'\"'\"'s"), "echo it's")
        for unmatched in ("/bin/zsh -c echo hi", "sleep 60", "/bin/zsh -c source /w/cfg/shell-snapshots/s.sh && ls",
                          "node server.js"):
            self.assertEqual(procs.tool_argv(unmatched), unmatched)


class TestClassify(unittest.TestCase):
    def test_own_ancestry_dropped(self):
        # the check-in runs under a tool call of the seat: the wrapper is its ancestor and is dropped
        out = classify([seat_row(), row(350, SEAT, 60, WRAP % "orch-check-in"), row(900, 350, 1, "python3 check-in")])
        self.assertEqual(out["tools"], [])
        self.assertEqual((out["infra"], out["misc"], out["other_session"]), (0, 0, 0))
        # run from outside the seat: its own chain, cwd in the tree, is neither detached nor another session
        out = classify([seat_row(), row(880, 1, 50, "/opt/bin/desktop-app"), row(890, 880, 40, "-zsh"),
                        row(900, 890, 1, "python3 check-in")])
        self.assertEqual(out["detached"], [])
        self.assertEqual(out["other_session"], 0)

    def test_mcp_children_are_infra(self):
        rows = [seat_row()]
        for base, name in ((310, "one"), (320, "two")):
            rows += [row(base, SEAT, SEAT_AGE, "node /opt/bin/pnpm dlx @example/mcp-" + name),
                     row(base + 1, base, SEAT_AGE, "node /w/cfg/dlx/server.js"),
                     row(base + 2, base + 1, SEAT_AGE, "mcp-" + name + " serve")]
        out = classify(rows)
        self.assertEqual(out["infra"], 6)
        self.assertEqual(out["tools"], [])
        self.assertEqual(out["misc"], 0)
        rows.append(row(330, SEAT, SEAT_AGE - 2, "/bin/sh -c mcp-three-server --stdio"))
        out = classify(rows)
        self.assertEqual(out["infra"], 7)
        self.assertEqual(out["tools"], [])

    def test_shell_c_without_preamble_late_is_tool_call_unchanged(self):
        launcher = row(330, SEAT, SEAT_AGE - 600, "/bin/sh -c mcp-three-server --stdio")
        out = classify([seat_row(), launcher])
        self.assertEqual(pids(out["tools"]), [330])
        self.assertEqual(out["infra"], 0)
        self.assertEqual(procs.tool_argv(out["tools"][0]["argv"]), "/bin/sh -c mcp-three-server --stdio")

    def test_caffeinate_and_claude_children_dropped_before_infra(self):
        rows = [seat_row(), row(301, SEAT, 500, "caffeinate -dis -t 14400"), row(302, SEAT, SEAT_AGE, "<defunct>"),
                row(303, SEAT, 500, "/opt/bin/claude --print x"), row(304, 303, 400, "node helper.js"),
                row(305, 301, 400, "sleep 5")]
        out = classify(rows)
        self.assertEqual(out["infra"], 1)  # only the defunct child
        self.assertEqual((out["misc"], out["tools"], out["other_session"]), (0, [], 0))

    def test_tool_call_is_direct_shell_child_only(self):
        out = classify([seat_row(), row(350, SEAT, 700, WRAP % "loop"), row(352, 350, 690, WRAP % "sleep 60"),
                        row(353, 352, 40, "sleep 60")])
        self.assertEqual(pids(out["tools"]), [350])
        self.assertEqual((out["infra"], out["misc"]), (0, 0))

    def test_tool_call_with_cwd_outside_tree_is_in_tools(self):
        out = classify([seat_row(), row(350, SEAT, 90, WRAP % "git status", cwd="/w/elsewhere"),
                        row(351, SEAT, 80, WRAP % "ls", cwd=None)])
        self.assertEqual(pids(out["tools"]), [350, 351])

    def test_misc_catch_all(self):
        out = classify([seat_row(), row(340, SEAT, 3, "bash /w/cfg/statusline.sh")])
        self.assertEqual(out["misc"], 1)
        self.assertEqual((out["tools"], out["infra"]), ([], 0))

    def test_login_shell_forms_dropped(self):
        rows = [seat_row(), row(400, 1, 100, "-zsh"), row(401, 1, 100, "zsh -l"), row(402, 1, 100, "bash -l"),
                row(403, SEAT, 100, "-zsh"), row(404, SEAT, 100, "bash -l")]
        out = classify(rows)
        self.assertEqual((out["detached"], out["other_session"], out["misc"], out["tools"]), ([], 0, 0, []))
        # `zsh -c` is not a login shell
        out = classify([seat_row(), row(405, 1, 100, "zsh -c sleep 99")])
        self.assertEqual(pids(out["detached"]), [405])

    def test_seat_and_its_login_shell_are_dropped(self):
        for parent_of_login in (1, 200):
            out = classify([row(200, 1, 20000, "/opt/bin/desktop-app", cwd="/"),
                            row(210, parent_of_login, SEAT_AGE + 5, "/bin/zsh -l"), seat_row()])
            self.assertEqual(out["detached"], [])
            self.assertEqual(out["other_session"], 0)

    def test_other_seats_watcher_is_not_this_seats(self):
        watcher = "python3 /opt/bin/orch-pr-watch --watch --pr 7"
        out = classify([seat_row(), row(600, 1, 900, watcher, cwd="/w/other")])
        self.assertEqual(out["watch"], [])
        out = classify([seat_row(), row(610, 350, 900, watcher, cwd="/w/other"), row(350, SEAT, 950, WRAP % "loop")])
        self.assertEqual(pids(out["watch"]), [610])
        out = classify([seat_row(), row(620, 1, 900, watcher, cwd=WT)])
        self.assertEqual(pids(out["watch"]), [620])
        self.assertEqual(out["detached"], [])

    def test_watcher_goes_to_watch(self):
        out = classify([seat_row(), row(350, SEAT, 900, "python3 /opt/bin/orch-pr-watch --watch --pr 1")])
        self.assertEqual(pids(out["watch"]), [350])
        self.assertEqual((out["tools"], out["infra"], out["misc"]), ([], 0, 0))
        # an argv element whose basename is orch-pr-watch must come before --watch
        out = classify([seat_row(), row(352, SEAT, 900, "python3 /opt/bin/orch-pr-watch --once")])
        self.assertEqual(out["watch"], [])
        # without --watch it is an ordinary child
        out = classify([seat_row(), row(351, SEAT, 900, "python3 /opt/bin/orch-pr-watch --once")])
        self.assertEqual(out["watch"], [])
        self.assertEqual(out["infra"], 1)

    def test_the_orc_alias_of_the_watcher_is_a_watcher(self):
        out = classify([seat_row(), row(350, SEAT, 900, "python3 /opt/bin/orc-pr-watch --watch --pr 1")])
        self.assertEqual(pids(out["watch"]), [350])
        out = classify([seat_row(), row(351, SEAT, 900, "python3 /opt/bin/orc-pr-watch --once")])  # control
        self.assertEqual(out["watch"], [])

    def test_zsh_c_is_tool_call_with_run_age(self):
        out = classify([seat_row(), row(350, SEAT, 720, WRAP % "while true; do sleep 60; done"),
                        row(351, 350, 40, "sleep 60")])
        self.assertEqual(pids(out["tools"]), [350])
        self.assertEqual(out["tools"][0]["etime_s"], 720)

    def test_detached_job_class(self):
        out = classify([seat_row(), row(400, 1, 2700, "node /w/wt/tools/devserver.js")])
        self.assertEqual(pids(out["detached"]), [400])
        out = classify([seat_row(), row(401, 1, 2700, "node /w/wt2/devserver.js", cwd="/w/wt2")])
        self.assertEqual(out["detached"], [])

    def test_other_session_counted(self):
        out = classify([seat_row(), row(450, 1, 100, "-zsh"), row(500, 450, 100, "/opt/bin/claude --model other"),
                        row(501, 500, 60, WRAP % "ls")])
        self.assertEqual(out["other_session"], 2)
        self.assertEqual((out["tools"], out["detached"]), ([], []))

    def test_no_seat_pid_is_unclassified(self):
        out = procs.classify(snap(seat_row(), row(400, 1, 100, "node d.js")), WT, 900, None)
        self.assertTrue(out["unclassified"])
        self.assertEqual((out["tools"], out["detached"], out["watch"]), ([], [], []))
        self.assertNotIn("unclassified", classify([seat_row()]))
        self.assertEqual((out["infra"], out["other_session"], out["misc"]), (0, 0, 0))

    def test_longest_first(self):
        out = classify([seat_row(), row(350, SEAT, 60, WRAP % "a"), row(351, SEAT, 900, WRAP % "b"),
                        row(352, SEAT, 300, WRAP % "c"), row(400, 1, 50, "node a.js"), row(401, 1, 5000, "node b.js")])
        self.assertEqual(pids(out["tools"]), [351, 352, 350])
        self.assertEqual(pids(out["detached"]), [401, 400])

    def test_full_scenario_from_fixture(self):
        fake = FakeBin(self)
        fake.ps(os.path.join(FIX, "seat.ps"))
        fake.lsof(os.path.join(FIX, "seat.lsof"))
        with mock.patch.dict(os.environ, {"PATH": fake.dir}):
            snapshot = procs.snapshot(proc_root="/nonexistent-proc", own_pid=900)
        self.assertTrue(snapshot.ps_ok and snapshot.cwd_ok)
        out = procs.classify(snapshot, WT, 900, SEAT)
        self.assertEqual(pids(out["tools"]), [350, 360])
        self.assertEqual(procs.tool_argv(out["tools"][0]["argv"]), "while true; do sleep 60; done")
        self.assertEqual(pids(out["detached"]), [400])
        self.assertEqual(pids(out["watch"]), [610])
        self.assertEqual(out["infra"], 9)  # defunct, two launchers with two descendants each, the sh -c launcher pair
        self.assertEqual(out["misc"], 1)
        self.assertEqual(out["other_session"], 2)


class TestSnapshot(ProbeCase):
    def test_lsof_failure_is_cwd_not_ok(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text())
        snapshot = self.probe(fake)  # no lsof on PATH
        self.assertFalse(snapshot.cwd_ok)
        self.assertTrue(snapshot.ps_ok)
        fake.lsof(text="", rc=2)  # non-zero with no output
        self.assertFalse(self.probe(fake).cwd_ok)

    def test_lsof_exit_1_with_output_is_ok(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text())
        fake.lsof(text="p900\nfcwd\nn/w/wt\n", rc=1)
        snapshot = self.probe(fake)
        self.assertTrue(snapshot.cwd_ok)
        self.assertEqual(snapshot.procs[0]["cwd"], "/w/wt")

    def test_linux_proc_cwd_path(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text())
        fake.lsof(text="p900\nfcwd\nn/from/lsof\n")
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.mkdir(os.path.join(root, "900"))
        os.symlink("/w/wt/pkg", os.path.join(root, "900", "cwd"))
        os.mkdir(os.path.join(root, "self"))  # not a pid
        os.mkdir(os.path.join(root, "901"))  # unreadable cwd: skipped
        snapshot = self.probe(fake, proc_root=root)
        self.assertTrue(snapshot.cwd_ok)
        self.assertEqual(snapshot.procs[0]["cwd"], "/w/wt/pkg")
        self.assertFalse(os.path.exists(fake.lsof_called))

    def test_missing_ps_is_ps_not_ok(self):
        fake = FakeBin(self)
        fake.lsof(text="p900\nfcwd\nn/w/wt\n")
        snapshot = self.probe(fake)
        self.assertFalse(snapshot.ps_ok)
        self.assertEqual(snapshot.procs, [])

    def test_failed_ps_is_ps_not_ok(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text(), rc=1)
        fake.lsof(text="p900\nfcwd\nn/w/wt\n")
        self.assertFalse(self.probe(fake).ps_ok)

    def test_ps_runs_under_c_utc_env(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text())
        fake.lsof(text="")
        with mock.patch.dict(os.environ, {"LC_ALL": "de_DE.UTF-8", "TZ": "Asia/Tokyo"}):
            self.probe(fake)
        with open(fake.env_file) as handle:
            self.assertEqual(handle.read().strip(), "LC_ALL=C TZ=UTC")

    def test_ps_without_own_pid_is_ps_not_ok(self):
        fake = FakeBin(self)
        fake.ps(text=ps_text([row(500, 1, 9, "something")]))
        fake.lsof(text="")
        snapshot = self.probe(fake)
        self.assertFalse(snapshot.ps_ok)
        self.assertEqual(procs.proc_state(snapshot, 500, "Thu Dec  3 10:00:00 2026"), "unknown")

    def test_ps_rows_parse_with_lstart_and_cwd(self):
        fake = FakeBin(self)
        fake.ps(os.path.join(FIX, "seat.ps"))
        fake.lsof(os.path.join(FIX, "seat.lsof"))
        snapshot = self.probe(fake)
        by_pid = {p["pid"]: p for p in snapshot.procs}
        self.assertEqual(by_pid[300]["start"], "Thu Dec  3 09:04:54 2026")
        self.assertEqual(by_pid[300]["etime_s"], SEAT_AGE)
        self.assertEqual(by_pid[350]["cwd"], "/w/wt/pkg")
        self.assertIsNone(by_pid[302]["cwd"])
        # a two-digit day in lstart and the `d-hh:mm:ss` etime form
        self.assertEqual(by_pid[700]["start"], "Sun Nov 29 08:15:30 2026")
        self.assertEqual(by_pid[700]["etime_s"], 176523)

    def test_proc_state_alive_gone_unknown(self):
        good = procs.Snapshot([row(500, 1, 9, "x", start="Thu Dec  3 10:00:00 2026")], True, True)
        self.assertEqual(procs.proc_state(good, 500, "Thu Dec  3 10:00:00 2026"), "alive")
        self.assertEqual(procs.proc_state(good, 500, "Thu Dec  3 10:00:01 2026"), "gone")
        self.assertEqual(procs.proc_state(good, 501, "Thu Dec  3 10:00:00 2026"), "gone")
        self.assertEqual(procs.proc_state(good, None, "Thu Dec  3 10:00:00 2026"), "unknown")
        bad = procs.Snapshot([], True, False)
        self.assertEqual(procs.proc_state(bad, 500, "Thu Dec  3 10:00:00 2026"), "unknown")


class TestReviewFixes(ProbeCase):
    """Fixes from the Task 3 reviews. Rows are synthetic."""

    def test_undecodable_byte_in_ps_row_does_not_crash(self):
        fake = FakeBin(self)
        fake.ps(text=ps_text([row(900, 1, 5, "python3 check-in")]).encode() + b"  901     1 00:01 Thu Dec  3 10:00:00 "
                b"2026 node bad\xffarg\n")
        fake.lsof(text="")
        snapshot = self.probe(fake)
        self.assertTrue(snapshot.ps_ok)
        self.assertEqual(sorted(pids(snapshot.procs)), [900, 901])

    def test_long_nonmatching_argv_is_fast(self):
        import time
        argv = "/bin/zsh -c source /w/cfg/shell-snapshots/s.sh " + "&& eval 'x' " * 20000
        self.assertGreater(len(argv), 200000)
        began = time.time()
        self.assertEqual(procs.tool_argv(argv), argv)
        self.assertLess(time.time() - began, 2)

    def test_tool_argv_command_containing_eval_text(self):
        self.assertEqual(procs.tool_argv(WRAP % "echo '\"'\"'&& eval '\"'\"'x'\"'\"''"), "echo '&& eval 'x''")

    def test_wrapper_running_a_watcher_counts_once(self):
        wrapper = row(350, SEAT, 900, WRAP % "python3 /opt/bin/orch-pr-watch --watch --pr 1")
        child = row(351, 350, 899, "python3 /opt/bin/orch-pr-watch --watch --pr 1")
        out = classify([seat_row(), wrapper, child])
        self.assertEqual(pids(out["watch"]), [351])
        self.assertEqual(pids(out["tools"]), [350])

    def test_cwd_values_must_be_absolute_paths(self):
        cwds = procs.parse_lsof("p5\nfcwd\nn(readlink: Permission denied)\np6\nfcwd\nnrelative/dir\n"
                                "p7\nfcwd\nn/proc/7/cwd (readlink: Permission denied)\np8\nfcwd\nn/w/wt (deleted)\n"
                                "p9\nfcwd\nn/w/wt\nn/w/other\npx\nn/w/stray\n")
        self.assertEqual(cwds.get(9), "/w/wt")
        for gone in (5, 6, 7, 8):
            self.assertIsNone(cwds.get(gone))
        self.assertNotIn("/w/stray", cwds.values())

    def test_duplicate_pid_rows_rejected(self):
        text = ps_text([row(10, 1, 5, "real one"), row(10, 1, 5, "forged"), row(11, 1, 5, "other")])
        parsed = procs.parse_ps(text)
        self.assertEqual([(p["pid"], p["argv"]) for p in parsed], [(10, "real one"), (11, "other")])

    def test_cwd_applies_only_to_pids_in_ps(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text())
        fake.lsof(text="p900\nfcwd\nn/w/wt\np4242\nfcwd\nn/w/wt\n")
        snapshot = self.probe(fake)
        self.assertEqual(pids(snapshot.procs), [900])
        self.assertEqual(snapshot.procs[0]["cwd"], "/w/wt")

    def test_ps_runs_before_cwd_probe_with_safe_flags(self):
        calls = []

        class Done(object):
            returncode = 0

            def __init__(self, out):
                self.stdout = out

        def run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if cmd[0] == "ps":
                return Done(ps_text([row(900, 1, 5, "x")]).encode())
            return Done(b"p900\nfcwd\nn/w/wt\n")

        procs.snapshot(run=run, proc_root="/nonexistent-proc", own_pid=900)
        self.assertEqual([c[0][0] for c in calls], ["ps", "lsof"])
        self.assertIn("-b", calls[1][0])
        self.assertIn("-w", calls[1][0])
        for _, kwargs in calls:
            self.assertEqual(kwargs.get("stdin"), procs.subprocess.DEVNULL)

    def test_timeout_from_run_is_not_ok(self):
        def run(cmd, **kwargs):
            raise procs.subprocess.TimeoutExpired(cmd, 1)

        snapshot = procs.snapshot(run=run, proc_root="/nonexistent-proc", own_pid=900)
        self.assertFalse(snapshot.ps_ok)
        self.assertFalse(snapshot.cwd_ok)

    def test_control_and_ansi_removed_from_argv_and_cwd(self):
        text = ps_text([row(900, 1, 5, "node \x1b[31mred\x1b[0m\x07bell \u202eflip")])
        parsed = procs.parse_ps(text, {900: "/w/\x1b[1mwt\x01"})
        self.assertEqual(parsed[0]["argv"], "node redbell flip")
        self.assertEqual(parsed[0]["cwd"], "/w/wt")

    def test_row_with_empty_args_parses(self):
        parsed = procs.parse_ps("   10     1 01:00 Thu Dec  3 10:00:00 2026\n")
        self.assertEqual((parsed[0]["pid"], parsed[0]["argv"]), (10, ""))

    def test_many_skipped_rows_make_ps_not_ok(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text() + "garbage one\ngarbage two\n")
        fake.lsof(text="")
        self.assertFalse(self.probe(fake).ps_ok)  # 2 of 3 lines skipped
        fake.ps(text=ps_text([row(900, 1, 5, "x")] + [row(1000 + i, 1, 5, "y") for i in range(9)]) + "garbage\n")
        self.assertTrue(self.probe(fake).ps_ok)  # 1 of 11 lines skipped

    def test_ppid_cycles_and_self_parent_do_not_hang(self):
        out = classify([seat_row(), row(10, 11, 5, "a", cwd="/"), row(11, 10, 5, "b", cwd="/"),
                        row(12, 12, 5, "c", cwd="/"), row(SEAT + 1, SEAT, 5, "node x.js")])
        self.assertEqual(out["infra"], 1)
        out = classify([row(SEAT, 301, 5, "/opt/bin/claude"), row(301, SEAT, 5, "node x.js")])
        self.assertIn("tools", out)

    def test_option_arguments_do_not_hide_dash_c(self):
        out = classify([seat_row(), row(350, SEAT, 100, "bash -O extglob -c ls"),
                        row(351, SEAT, 100, "zsh -o errexit -c ls"), row(352, SEAT, 100, "bash -lc ls"),
                        row(353, SEAT, 100, "zsh -il")])
        self.assertEqual(pids(out["tools"]), [350, 351, 352])
        self.assertEqual((out["misc"], out["infra"]), (0, 0))

    def test_seats_non_login_ancestor_with_cwd_in_tree_is_dropped(self):
        for grand in (1, 5):
            out = classify([row(5, 1, 30000, "/opt/bin/launcher", cwd="/"),
                            row(210, grand, SEAT_AGE + 5, "/opt/bin/desktop-app --type=main"), seat_row()])
            self.assertEqual(out["detached"], [])
            self.assertEqual(out["other_session"], 0)

    def test_login_and_caffeinate_dropped_wherever_they_are(self):
        out = classify([seat_row(), row(400, 1, 100, "caffeinate -dis"), row(401, 1, 100, "/usr/bin/login -pf x"),
                        row(350, SEAT, 100, WRAP % "loop"), row(351, 350, 90, "caffeinate -i -t 300"),
                        row(352, 350, 90, "/usr/bin/login -pf x")])
        self.assertEqual((out["detached"], out["other_session"], out["misc"], out["infra"]), ([], 0, 0, 0))
        self.assertEqual(pids(out["tools"]), [350])

    def test_preamble_wrapper_started_with_the_session_is_a_tool_call(self):
        out = classify([seat_row(), row(350, SEAT, SEAT_AGE - 2, WRAP % "ls")])
        self.assertEqual(pids(out["tools"]), [350])
        self.assertEqual(out["infra"], 0)

    def test_valid_self_link_in_proc_is_skipped(self):
        fake = FakeBin(self)
        fake.ps(text=self.own_row_text())
        fake.lsof(text="")
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.mkdir(os.path.join(root, "self"))
        os.symlink("/w/wt", os.path.join(root, "self", "cwd"))
        os.mkdir(os.path.join(root, "900"))
        os.symlink("/w/wt/pkg", os.path.join(root, "900", "cwd"))
        os.mkdir(os.path.join(root, "901"))
        os.symlink("/w/gone (deleted)", os.path.join(root, "901", "cwd"))
        snapshot = self.probe(fake, proc_root=root)
        self.assertEqual(snapshot.procs[0]["cwd"], "/w/wt/pkg")
        self.assertTrue(snapshot.cwd_ok)


if __name__ == "__main__":
    unittest.main()
