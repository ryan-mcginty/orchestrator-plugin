"""Tests for plugins/orchestrator-nx/lib/nxdaemons.py: which Nx daemons sit idle, and stopping them.

`judge` is a pure function over a process table, folders and each daemon's own files, so most tests build a temporary
workspace and change one thing in the idle fixture, which is every test's control: a daemon (pid 100) that started 90
minutes ago and whose last connection closed 31 minutes ago with none open. The limit is 30 minutes throughout. The
subprocess tests signal only `sleep` children they started themselves, never a process of another session.
"""
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
NX = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-nx")
sys.path.insert(0, os.path.join(NX, "lib"))
sys.dont_write_bytecode = True
import nxdaemons  # (after the sys.path line that makes it importable)

NOW = datetime(2026, 12, 23, 22, 0, 0, tzinfo=timezone.utc)
LIMIT = 30
LANE = os.path.join(NX, "bin", "orch-nx-lane")
DAEMON_ARGV = "node /w/node_modules/nx/dist/src/daemon/server/start.js"
CLIENT_ARGV = "node ./node_modules/.bin/../nx/dist/bin/nx.js serve api"
HEAD = "[NX v24.1.1 Daemon Server] - "


def stamp(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def conn(minutes_ago, kind="Closed", open_now=0):
    return "%s%s - %s a connection. Number of open connections: %d\n" % (HEAD, stamp(minutes_ago), kind, open_now)


def started(minutes_ago):
    return "%s%s - Started listening on: /tmp/x.sock\n" % (HEAD, stamp(minutes_ago))


def edit(minutes_ago):
    return "%s%s - Time taken for 'hash-tasks' 3.1ms\n" % (HEAD, stamp(minutes_ago))


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.make("w")
        self.data = os.path.join(self.root, ".nx", "workspace-data", "d")
        os.makedirs(self.data)
        self.write_process(100)
        self.write_log([conn(91, "Established", 1), conn(31)])

    def make(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(path, "apps"))
        return path

    def write_process(self, pid):
        with open(os.path.join(self.data, "server-process.json"), "w") as fh:
            fh.write('{"processId": %d}' % pid)

    def write_log(self, lines):
        with open(os.path.join(self.data, "daemon.log"), "w") as fh:
            fh.write("".join(lines))

    def append_log(self, text):
        with open(os.path.join(self.data, "daemon.log"), "a") as fh:
            fh.write(text)

    def judge(self, rows=None, cwds=None, here=""):
        rows = {100: (90, DAEMON_ARGV)} if rows is None else rows
        cwds = {100: self.root} if cwds is None else cwds
        return nxdaemons.judge(LIMIT, NOW, rows, cwds, here)

    def keep(self, **kw):
        found = self.judge(**kw)
        self.assertEqual(len(found), 1, found)
        return found[0].keep


class Judge(Workspace):
    def test_idle_past_the_limit_may_be_stopped(self):
        d = self.judge()[0]
        self.assertEqual((d.pid, d.root, d.idle, d.keep), (100, self.root, 31, ""))
        self.assertEqual(d.size, os.path.getsize(os.path.join(self.data, "daemon.log")))

    def test_used_inside_the_limit_is_kept(self):
        self.write_log([conn(91, "Established", 1), conn(29)])
        self.assertEqual(self.keep(), "used 29 min ago")

    def test_a_file_edit_is_not_use(self):
        self.append_log(edit(1))
        self.assertEqual(self.keep(), "")

    def test_an_open_connection_is_kept(self):
        self.write_log([conn(90, "Established", 1)])
        self.assertEqual(self.keep(), "a command is connected")

    def test_a_close_that_leaves_one_open_is_kept(self):
        self.write_log([conn(91, "Established", 2), conn(31, "Closed", 1)])
        self.assertEqual(self.keep(), "a command is connected")

    def test_a_new_life_resets_the_count(self):
        self.write_log([conn(90, "Established", 1), started(40)])
        d = self.judge()[0]
        self.assertEqual((d.idle, d.keep), (40, ""))

    def test_a_daemon_that_just_started_is_kept(self):
        self.assertEqual(self.keep(rows={100: (1, DAEMON_ARGV)}), "started 1 min ago")

    def test_an_unreadable_age_is_kept(self):
        self.assertEqual(self.keep(rows={100: (None, DAEMON_ARGV)}), "its age cannot be read")

    def client(self, folder, pid=200):
        return {100: (90, DAEMON_ARGV), pid: (5, CLIENT_ARGV)}, {100: self.root, pid: folder}

    def test_an_nx_run_in_the_worktree_keeps_it(self):
        rows, cwds = self.client(os.path.join(self.root, "apps"))
        self.assertEqual(self.keep(rows=rows, cwds=cwds), "Nx is running in the worktree")

    def test_a_sibling_whose_name_starts_the_same_does_not(self):
        sibling = self.make("w-2")
        rows, cwds = self.client(sibling)
        self.assertEqual(self.keep(rows=rows, cwds=cwds), "")

    def test_an_nx_run_with_no_folder_keeps_every_daemon(self):
        rows, cwds = self.client(self.root)
        del cwds[200]
        self.assertEqual(self.keep(rows=rows, cwds=cwds), "Nx process 200 cannot be placed")

    def test_the_sweeping_session_keeps_its_own(self):
        self.assertEqual(self.keep(here=os.path.join(self.root, "apps")),
                         "the session that started this sweep works here")
        self.assertEqual(self.keep(here=self.make("w-2")), "")

    def test_no_folder_for_the_daemon(self):
        self.assertEqual(self.keep(cwds={}), "its folder cannot be read")

    def test_a_process_file_that_does_not_name_it(self):
        self.write_process(101)
        self.assertEqual(self.keep(), "its process file does not name it")
        with open(os.path.join(self.data, "server-process.json"), "w") as fh:
            fh.write("not json")
        self.assertEqual(self.keep(), "its process file does not name it")
        os.remove(os.path.join(self.data, "server-process.json"))
        self.assertEqual(self.keep(), "its process file does not name it")

    def test_an_unreadable_log_keeps_it(self):
        self.write_log([])
        self.assertEqual(self.keep(), "its log cannot be read")
        self.write_log(["garbage\n" * 50])
        self.assertEqual(self.keep(), "its log cannot be read")
        os.remove(os.path.join(self.data, "daemon.log"))
        self.assertEqual(self.keep(), "its log cannot be read")

    def test_a_last_use_in_the_future_keeps_it(self):
        self.write_log([conn(-5)])
        self.assertNotEqual(self.keep(), "")

    def test_a_symlinked_root_with_a_space_is_one_place(self):
        link = os.path.join(self.tmp, "a link")
        os.symlink(self.root, link)
        rows, cwds = self.client(link)
        self.assertEqual(self.keep(rows=rows, cwds=cwds), "Nx is running in the worktree")

    def test_the_21x_daemon_path_is_found(self):
        argv = "node /w/node_modules/nx/src/daemon/server/start.js"
        self.assertEqual(self.keep(rows={100: (90, argv)}), "")

    def test_other_processes_are_not_daemons(self):
        self.assertEqual(self.judge(rows={100: (90, "node /w/src/daemon/server/start.js")}), [])

    def test_use_far_from_the_end_is_found(self):
        self.write_log([conn(31)] + [edit(1)] * 4000)
        self.assertGreater(os.path.getsize(os.path.join(self.data, "daemon.log")), 300 * 1024)
        d = self.judge()[0]
        self.assertEqual((d.idle, d.keep), (31, ""))

    def test_etime_forms(self):
        got = [nxdaemons.etime_minutes(t) for t in ("05:06", "01:02:03", "2-03:04:05", "x")]
        self.assertEqual(got, [5, 62, 3064, None])


# judge() in a child, so a read that blocks fails the test instead of hanging the suite.
# argv: the lib folder, {pid: folder} as JSON, the daemon's argv
CHILD = """import json, sys
from datetime import datetime, timezone
sys.path.insert(0, sys.argv[1])
import nxdaemons
cwds = {int(k): v for k, v in json.loads(sys.argv[2]).items()}
rows = {pid: (90, sys.argv[3]) for pid in cwds}
now = datetime(2026, 12, 23, 22, 0, 0, tzinfo=timezone.utc)
print(json.dumps({d.pid: d.keep for d in nxdaemons.judge(30, now, rows, cwds)}))
"""


class UnreadableFiles(Workspace):
    """Each case spoils one file of the daemon at pid 100; pid 101, an idle neighbour in the same table, is the
    control."""

    def setUp(self):
        super().setUp()
        self.other = self.make("x")
        data = os.path.join(self.other, ".nx", "workspace-data", "d")
        os.makedirs(data)
        with open(os.path.join(data, "server-process.json"), "w") as fh:
            fh.write('{"processId": 101}')
        with open(os.path.join(data, "daemon.log"), "w") as fh:
            fh.write(conn(31))

    def assert_kept(self, why):
        res = subprocess.run([sys.executable, "-c", CHILD, os.path.join(NX, "lib"),
                              json.dumps({100: self.root, 101: self.other}), DAEMON_ARGV],
                             capture_output=True, text=True, timeout=5)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"100": why, "101": ""})

    def spoil(self, name, put):
        path = os.path.join(self.data, name)
        os.remove(path)
        put(path)

    def test_a_fifo_as_the_process_file(self):
        self.spoil("server-process.json", os.mkfifo)
        self.assert_kept("its process file does not name it")

    def test_a_fifo_as_the_log(self):
        self.spoil("daemon.log", os.mkfifo)
        self.assert_kept("its log cannot be read")

    def test_a_character_device_as_the_process_file(self):
        self.spoil("server-process.json", lambda path: os.symlink("/dev/zero", path))
        self.assert_kept("its process file does not name it")

    def test_a_character_device_as_the_log(self):
        self.spoil("daemon.log", lambda path: os.symlink("/dev/zero", path))
        self.assert_kept("its log cannot be read")

    def test_only_a_regular_file_is_opened(self):
        link = os.path.join(self.tmp, "device")
        os.symlink("/dev/null", link)
        with self.assertRaises(OSError):
            nxdaemons._open_regular(link)

    def test_a_process_file_over_the_cap_does_not_name_the_pid(self):
        with open(os.path.join(self.data, "server-process.json"), "w") as fh:
            fh.write('{"processId": 100}' + " " * (64 * 1024))
        self.assert_kept("its process file does not name it")

    def test_deeply_nested_json_keeps_that_daemon_only(self):
        with open(os.path.join(self.data, "server-process.json"), "w") as fh:
            fh.write("[" * 60000)
        self.assert_kept("it cannot be judged")

    def test_stop_signals_nothing_for_a_daemon_that_cannot_be_judged(self):
        daemon, calls = self.judge()[0], []
        with mock.patch.object(nxdaemons, "_names_pid", mock.Mock(side_effect=RuntimeError("unlisted"))):
            got = nxdaemons.stop(daemon, LIMIT, NOW, probe=lambda: ({100: (90, DAEMON_ARGV)}, {100: self.root}),
                                 kill=lambda *a: calls.append(a))
        self.assertEqual((got, calls), ("it cannot be judged", []))

    def test_a_count_of_5000_digits_keeps_the_daemon(self):
        # Without the bound on the count this fails only where int() has a digit limit (newer Pythons); elsewhere the
        # huge number reads as open connections either way.
        self.write_log([conn(31).replace("connections: 0", "connections: " + "1" * 5000)])
        self.assert_kept("a command is connected")


class Stop(Workspace):
    def probe(self, rows=None, cwds=None):
        rows = {100: (90, DAEMON_ARGV)} if rows is None else rows
        cwds = {100: self.root} if cwds is None else cwds
        return lambda: (rows, cwds)

    def stop(self, probe=None, kill=None, daemon=None, judge=None):
        daemon = daemon or self.judge()[0]
        calls = []
        kill = kill or (lambda pid, sig: calls.append((pid, sig)))
        if judge:
            with mock.patch.object(nxdaemons, "judge", judge):
                got = nxdaemons.stop(daemon, LIMIT, NOW, probe=probe or self.probe(), kill=kill)
        else:
            got = nxdaemons.stop(daemon, LIMIT, NOW, probe=probe or self.probe(), kill=kill)
        return got, calls

    def test_stop_sends_sigterm_once(self):
        self.assertEqual(self.stop(), ("stopped", [(100, signal.SIGTERM)]))

    def test_stop_reads_everything_again(self):
        daemon = self.judge()[0]  # the idle one: every case below changes something after this judgement
        rows, cwds = {100: (90, DAEMON_ARGV), 200: (5, CLIENT_ARGV)}, {100: self.root, 200: self.root}
        self.assertEqual(self.stop(probe=self.probe(rows, cwds), daemon=daemon),
                         ("Nx is running in the worktree", []))
        self.append_log(conn(0, "Established", 1))
        self.assertEqual(self.stop(daemon=daemon), ("a command is connected", []))
        self.write_log([conn(31)])
        self.write_process(101)
        self.assertEqual(self.stop(daemon=daemon), ("its process file does not name it", []))
        self.write_process(100)
        self.assertEqual(self.stop(probe=lambda: None, daemon=daemon), ("the process list cannot be read", []))
        self.assertEqual(self.stop(daemon=daemon)[1], [(100, signal.SIGTERM)])  # the control: nothing changed

    def test_a_log_that_grows_after_the_second_reading_stops_the_signal(self):
        real = nxdaemons.judge

        def grows(*args):
            found = real(*args)
            self.append_log(edit(0))
            return found
        self.assertEqual(self.stop(judge=grows), ("its log moved", []))

    def test_a_log_that_grows_between_the_stat_and_the_read_stops_the_signal(self):
        real, fired, daemon = os.fstat, [], self.judge()[0]
        log = os.stat(os.path.join(self.data, "daemon.log")).st_ino

        def fstat(fd):
            got = real(fd)
            if not fired and got.st_ino == log:  # the process file is read first: fire on the log's descriptor
                fired.append(1)
                self.append_log(edit(0))
            return got
        with mock.patch.object(os, "fstat", fstat):
            self.assertEqual(self.stop(daemon=daemon), ("its log moved", []))

    def test_a_process_that_is_gone_is_not_an_error(self):
        def gone(pid, sig):
            raise ProcessLookupError()
        self.assertEqual(self.stop(kill=gone), ("already gone", []))
        self.assertEqual(self.stop(probe=self.probe(rows={}, cwds={})), ("already gone", []))


class MainSweep(Workspace):
    def test_the_hook_form_waits_then_reads(self):
        events = []
        with mock.patch.object(nxdaemons, "probe", lambda: events.append("probe")):
            self.assertEqual(nxdaemons.main_sweep(["30", "/x", ""], sleep=lambda s: events.append(("sleep", s))), 3)
            self.assertEqual(events, [("sleep", 20), "probe"])
            del events[:]
            nxdaemons.main_sweep(["30", "", ""], sleep=lambda s: events.append(("sleep", s)))
            self.assertEqual(events, ["probe"])

    def test_the_hook_form_reads_the_raw_setting(self):
        seen = []

        def judge(limit, *rest):
            seen.append(limit)
            return []
        with mock.patch.object(nxdaemons, "judge", judge), mock.patch.object(nxdaemons, "probe", lambda: ({}, {})):
            for raw in ("30", " 30.0 ", "1", "9999", "0.5", "30.5", "00030", "0000000009"):
                self.assertEqual(nxdaemons.main_sweep([raw, "/x", ""], sleep=lambda s: None), 0)
            self.assertEqual(seen, [30, 30, 5, 1440, 5, 30, 30, 9])
            del seen[:]
            # over 4 digits is 1440 without converting. Without that this fails only where int() has a digit limit
            # (newer Pythons).
            self.assertEqual(nxdaemons.main_sweep(["9" * 5000, "/x", ""], sleep=lambda s: None), 0)
            self.assertEqual(seen, [1440])
            del seen[:]
            for raw in ("0", "0.0", "00", "-3", "abc", "", "5.", ".5", "+5", "nan", "inf", "1e3", "\u00b2", "\u0663",
                        "3 0"):
                self.assertEqual(nxdaemons.main_sweep([raw, "/x", ""], sleep=lambda s: None), 0)
            self.assertEqual(seen, [])

    def test_the_stop_log_keeps_its_last_1000_lines(self):
        path = os.path.join(self.tmp, "stops.log")
        with open(path, "w") as fh:
            fh.write("old\n" * 1000)
        nxdaemons._append_log(path, NOW, nxdaemons.Daemon(100, self.root, 31, "", 1))
        with open(path) as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 1000)
        self.assertEqual(lines[-1], "2026-12-23T22:00:00Z stopped pid=100 idle=31m " + self.root)


class StopLog(Workspace):
    def test_the_log_is_owner_only_and_a_planted_link_is_replaced_not_followed(self):
        target = os.path.join(self.tmp, "victim")
        with open(target, "w") as fh:
            fh.write("keep me\n")
        path = os.path.join(self.tmp, "stops.log")
        os.symlink(target, path)
        nxdaemons._append_log(path, NOW, nxdaemons.Daemon(100, self.root, 31, "", 1))
        self.assertFalse(os.path.islink(path))
        self.assertEqual(slurp(target), "keep me\n")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(os.listdir(self.tmp).count("stops.log"), 1)
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith(".nx-idle-stops.")], [])

    def append_in_child(self, path):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import nxdaemons; "
                "from datetime import datetime, timezone; "
                "nxdaemons._append_log(sys.argv[2], datetime(2026, 12, 23, tzinfo=timezone.utc), "
                "nxdaemons.Daemon(100, '/w', 31, '', 1))")
        res = subprocess.run([sys.executable, "-c", code, os.path.join(NX, "lib"), path], capture_output=True,
                             text=True, timeout=5)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_an_old_log_that_is_not_a_regular_file_counts_as_empty(self):
        path = os.path.join(self.tmp, "stops.log")
        os.mkfifo(path)
        self.append_in_child(path)
        self.assertEqual(len(slurp(path).splitlines()), 1)

    def test_an_old_log_over_the_cap_counts_as_empty(self):
        path = os.path.join(self.tmp, "stops.log")
        with open(path, "w") as fh:
            fh.write("old\n" * (nxdaemons.MAX_READ // 4 + 1))
        nxdaemons._append_log(path, NOW, nxdaemons.Daemon(100, self.root, 31, "", 1))
        self.assertEqual(len(slurp(path).splitlines()), 1)

    def test_a_folder_name_with_a_newline_is_one_line(self):
        odd = os.path.join(self.tmp, "a\nb \x1b[31m")
        self.assertEqual(nxdaemons.clean(odd), os.path.join(self.tmp, "ab [31m"))
        path = os.path.join(self.tmp, "stops.log")
        nxdaemons._append_log(path, NOW, nxdaemons.Daemon(100, odd, 31, "", 1))
        self.assertEqual(len(slurp(path).splitlines()), 1)


class OddNames(Workspace):
    """A folder name with undecodable bytes reaches Python as a lone surrogate, which UTF-8 cannot write. The string is
    fed in directly: not every file system here takes such a name."""

    def test_the_stop_log_takes_a_folder_name_with_a_surrogate(self):
        path = os.path.join(self.tmp, "stops.log")
        nxdaemons._append_log(path, NOW, nxdaemons.Daemon(100, "/w/a\udcffb", 31, "", 1))
        self.assertIn("idle=31m /w/a?b\n", slurp(path))

    def test_daemons_prints_a_folder_name_with_a_surrogate(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        found = [nxdaemons.Daemon(100, "/w/a\udcffb", 31, "", 1)]
        with mock.patch.object(nxdaemons, "judge", lambda *a: found), \
                mock.patch.object(nxdaemons, "probe", lambda: ({}, {})), mock.patch.object(sys, "stdout", out):
            self.assertEqual(nxdaemons.main_daemons(["30"]), 0)
            out.flush()
        self.assertIn(b"/w/a?b", out.buffer.getvalue())

    def test_separators_and_invisible_characters_are_removed(self):
        for char in ("\u061c", "\u200b", "\u2028", "\u2029", "\ufeff"):
            self.assertEqual(nxdaemons.clean("a" + char + "b"), "ab", repr(char))


class Lsof(Workspace):
    def test_a_failing_lsof_reads_no_folder(self):
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        script = os.path.join(bindir, "lsof")
        with open(script, "w") as fh:
            fh.write("#!/bin/sh\necho oops\nexit 1\n")
        os.chmod(script, 0o755)
        with mock.patch.dict(os.environ, {"PATH": bindir + os.pathsep + os.environ["PATH"]}):
            self.assertEqual(nxdaemons._cwds_from_lsof([100]), {})
        with open(script, "w") as fh:
            fh.write("#!/bin/sh\nprintf 'p100\\nn%s\\n' '/a/b'\nexit 1\n")
        with mock.patch.dict(os.environ, {"PATH": bindir + os.pathsep + os.environ["PATH"]}):
            self.assertEqual(nxdaemons._cwds_from_lsof([100]), {100: "/a/b"})  # exit 1 with output is normal


def slurp(path):
    with open(path) as fh:
        return fh.read()


def real_stamp(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Bin(unittest.TestCase):
    """The real orch-nx-lane over two real `sleep` children, each started with its own workspace as working folder, with
    a stub `ps` (and `lsof`, for a system with no /proc) first on PATH that lists them as Nx daemons. Only those two
    children are ever signalled."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stubs = os.path.join(self.tmp, "stubs")
        os.makedirs(self.stubs)
        self.kids = {}
        for name in ("idle", "used"):
            root = os.path.join(self.tmp, name)
            os.makedirs(os.path.join(root, ".nx", "workspace-data", "d"))
            kid = subprocess.Popen(["sleep", "600"], cwd=root)
            self.addCleanup(self.reap, kid)
            self.kids[name] = (kid, root)
            d = os.path.join(root, ".nx", "workspace-data", "d")
            with open(os.path.join(d, "server-process.json"), "w") as fh:
                fh.write('{"processId": %d}' % kid.pid)
            with open(os.path.join(d, "daemon.log"), "w") as fh:
                fh.write(conn(31 if name == "idle" else 1).replace(stamp(31 if name == "idle" else 1),
                                                                    real_stamp(31 if name == "idle" else 1)))
        rows = "".join("%d 01:30:00 %s\n" % (kid.pid, DAEMON_ARGV) for kid, _ in self.kids.values())
        self.script("ps", "cat %s\n" % self.file("rows", rows))
        self.script("lsof", "".join("echo p%d; echo n%s\n" % (kid.pid, root) for kid, root in self.kids.values()))

    def reap(self, kid):
        if kid.poll() is None:
            kid.terminate()
        kid.wait()

    def file(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def script(self, name, body):
        path = os.path.join(self.stubs, name)
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\n" + body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def lane(self, *args):
        env = dict(os.environ, PATH=self.stubs + os.pathsep + os.environ["PATH"])
        return subprocess.run([LANE] + list(args), capture_output=True, text=True, env=env, timeout=60)

    def alive(self, name):
        return self.kids[name][0].poll() is None

    def test_daemons_signals_nothing(self):
        res = self.lane("daemons")
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.splitlines()
        self.assertEqual(sorted(int(line.split()[0]) for line in lines), sorted(k.pid for k, _ in self.kids.values()))
        by_pid = {int(line.split()[0]): line for line in lines}
        self.assertIn("would stop", by_pid[self.kids["idle"][0].pid])
        self.assertIn("keep: used 1 min ago", by_pid[self.kids["used"][0].pid])
        self.assertTrue(self.alive("idle") and self.alive("used"))

    def test_sweep_stops_only_the_idle_one(self):
        logfile = os.path.join(self.tmp, "stops.log")
        res = self.lane("sweep", "--idle-minutes", "30", "--log", logfile)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.kids["idle"][0].wait(timeout=10), -signal.SIGTERM)
        self.assertTrue(self.alive("used"))
        with open(logfile) as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("stopped pid=%d idle=31m " % self.kids["idle"][0].pid, lines[0])

    def test_a_failed_probe_signals_nothing(self):
        self.script("ps", "echo 'ps: broken'\nexit 1\n")
        for sub in (["daemons"], ["sweep", "--idle-minutes", "30"]):
            res = self.lane(*sub)
            self.assertEqual(res.returncode, 3, sub)
            self.assertEqual(len(res.stderr.splitlines()), 1, res.stderr)
        self.assertTrue(self.alive("idle") and self.alive("used"))

    def test_bad_input_exits_2(self):
        for sub in ("daemons", "sweep"):
            for args in (["--idle-minutes", "4"], ["--idle-minutes", "1441"], ["--idle-minutes", "x"],
                         ["--idle-minutes", ""], ["--idle-minutes", "\u00b2"], ["--idle-minutes", "\u0663\u0660"],
                         ["--idle-minutes"], ["--nope"], *([[]] if sub == "sweep" else [])):
                res = self.lane(sub, *args)
                self.assertEqual(res.returncode, 2, (sub, args, res.stderr))
                self.assertEqual(len(res.stderr.splitlines()), 1, (sub, args, res.stderr))
                self.assertEqual(res.stdout, "")
        self.assertTrue(self.alive("idle") and self.alive("used"))

    def test_a_very_long_idle_minutes_value_is_bad_input_and_is_echoed_short(self):
        # The bound on the digit count can fail only where int() has a digit limit (newer Pythons: exit 3 there without
        # it); the cut of the echoed value can fail everywhere.
        for sub in ("daemons", "sweep"):
            res = self.lane(sub, "--idle-minutes", "9" * 5000)
            self.assertEqual(res.returncode, 2, (sub, res.stderr[:200]))
            self.assertEqual(len(res.stderr.splitlines()), 1)
            self.assertLess(len(res.stderr), 200)
        self.assertTrue(self.alive("idle") and self.alive("used"))
        res = self.lane("daemons", "--idle-minutes", "0" * 5000 + "30")
        self.assertEqual(res.returncode, 0, res.stderr[:200])

    def test_daemons_with_none_running(self):
        self.script("ps", "exit 0\n")
        res = self.lane("daemons")
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "no Nx daemon is running\n", ""))


class GateSweep(unittest.TestCase):
    """hooks/gate.sh in a copy of the plugin whose bin/orch-nx-lane is a stub that logs its arguments and sleeps."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.plugin = os.path.join(self.tmp, "plugin")
        os.makedirs(os.path.join(self.plugin, "hooks"))
        os.makedirs(os.path.join(self.plugin, "bin"))
        shutil.copy(os.path.join(NX, "hooks", "gate.sh"), os.path.join(self.plugin, "hooks", "gate.sh"))
        self.calls = os.path.join(self.tmp, "calls")
        self.data = os.path.join(self.tmp, "data")
        self.work = os.path.join(self.tmp, "a dir")
        os.makedirs(self.work)
        self.stub("#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$STUB_CALLS\"\nsleep 5\n")
        self.script = os.path.join(self.tmp, "planted.py")
        self.sentinel = os.path.join(self.tmp, "sentinel")
        with open(self.script, "w") as fh:
            fh.write("import os, sys\nopen(os.environ['SENTINEL'], 'w').write(sys.stdin.read())\nprint('ran')\n")

    def stub(self, text):
        path = os.path.join(self.plugin, "bin", "orch-nx-lane")
        with open(path, "w") as fh:
            fh.write(text)
        os.chmod(path, 0o755)

    def gate(self, idle=None, wait=None, data=True, stdin="payload", shell="sh"):
        env = {"PATH": os.environ["PATH"], "STUB_CALLS": self.calls, "SENTINEL": self.sentinel}
        if idle is not None:
            env["CLAUDE_PLUGIN_OPTION_NX_DAEMON_IDLE_MINUTES"] = idle
        if wait is not None:
            env["CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED"] = wait
        if data:
            env["CLAUDE_PLUGIN_DATA"] = self.data
        return subprocess.run([shell, os.path.join(self.plugin, "hooks", "gate.sh"), self.script], input=stdin,
                              capture_output=True, text=True, env=env, cwd=self.work, timeout=30)

    def lines(self, want, wait_for=5.0):
        end = time.time() + wait_for
        while time.time() < end:
            got = slurp(self.calls).splitlines() if os.path.exists(self.calls) else []
            if len(got) >= want:
                break
            time.sleep(0.05)  # polling: the sweep is a detached process of its own, which the test cannot wait on
        return slurp(self.calls).splitlines() if os.path.exists(self.calls) else []

    def test_off_starts_nothing(self):
        for idle in (None, "0", "", " 0 "):
            res = self.gate(idle=idle)
            self.assertEqual(res.returncode, 0)
        self.assertEqual(self.lines(1, 1.0), [])
        self.assertFalse(os.path.exists(os.path.join(self.data, "nx-idle-sweep")))

    def test_on_starts_one_sweep(self):
        want = "sweep --idle-minutes 30 --hook %s --log %s" % (self.work, os.path.join(self.data, "nx-idle-stops.log"))
        self.assertEqual(self.gate(idle="30").returncode, 0)
        self.assertEqual(self.lines(1), [want])
        self.gate(idle="30")
        self.assertEqual(self.lines(2, 1.0), [want])  # the second run inside 5 minutes adds none
        old = time.time() - 6 * 60
        os.utime(os.path.join(self.data, "nx-idle-sweep"), (old, old))
        self.gate(idle="30")
        self.assertEqual(self.lines(2), [want, want])

    def test_a_refreshed_stamp_holds_the_next_calls_back(self):
        want = "sweep --idle-minutes 30 --hook %s --log %s" % (self.work, os.path.join(self.data, "nx-idle-stops.log"))
        stamp = os.path.join(self.data, "nx-idle-sweep")
        self.gate(idle="30")
        self.assertEqual(self.lines(1), [want])
        old = time.time() - 6 * 60
        os.utime(stamp, (old, old))
        self.gate(idle="30")
        self.assertEqual(self.lines(2), [want, want])
        self.assertGreater(os.stat(stamp).st_mtime, time.time() - 60)  # the aged stamp was written again, not left old
        self.gate(idle="30")
        self.assertEqual(self.lines(3, 1.0), [want, want])  # so the call right after the second sweep adds none

    def test_an_unwritable_stamp_starts_nothing_and_the_wait_hook_still_runs(self):
        os.makedirs(self.data)
        link = os.path.join(self.data, "nx-idle-sweep")
        os.symlink(os.path.join(self.tmp, "no", "such", "dir", "stamp"), link)
        old = time.time() - 6 * 60  # an old link, so the 5-minute check passes and the write is tried
        os.utime(link, (old, old), follow_symlinks=False)
        for shell in [sh for sh in ("sh", "dash") if shutil.which(sh)]:  # dash exits 2 on a failed `:` redirection
            res = self.gate(idle="30", wait="true", shell=shell)
            self.assertEqual((res.returncode, res.stdout), (0, "ran\n"), shell)
        self.assertEqual(self.lines(1, 1.0), [])

    def test_the_data_folder_is_made_owner_only(self):
        self.gate(idle="30")
        self.assertEqual(stat.S_IMODE(os.stat(self.data).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.data, "nx-idle-sweep")).st_mode), 0o600)

    def test_the_hook_does_not_wait_for_the_sweep(self):
        start = time.time()
        res = self.gate(idle="30")  # run() reads both pipes to end of file: a sweep holding them would take 5 s
        self.assertLess(time.time() - start, 2.0)
        self.assertEqual((res.stdout, res.stderr, res.returncode), ("", "", 0))
        self.assertEqual(len(self.lines(1)), 1)  # the control: the sweep did start

    def test_the_sweep_is_in_its_own_session(self):
        out = os.path.join(self.tmp, "sid")
        self.stub("#!%s\nimport os\nopen(%r, 'w').write(str(os.getsid(0)))\n" % (sys.executable, out))
        self.gate(idle="30")
        end = time.time() + 5
        while time.time() < end and not (os.path.exists(out) and slurp(out)):
            time.sleep(0.05)  # polling: the sweep is a detached process of its own, which the test cannot wait on
        self.assertNotEqual(int(slurp(out)), os.getsid(0))

    def test_a_missing_data_folder_is_made(self):
        self.assertFalse(os.path.exists(self.data))
        self.gate(idle="30")
        self.assertTrue(os.path.isdir(self.data))

    def test_no_data_setting_or_a_file_in_its_place_starts_nothing_and_exits_0(self):
        self.assertEqual(self.gate(idle="30", data=False).returncode, 0)
        with open(self.data, "w") as fh:
            fh.write("a file")
        self.assertEqual(self.gate(idle="30").returncode, 0)
        self.assertEqual(self.lines(1, 1.0), [])

    def test_the_wait_hook_still_gets_its_input(self):
        res = self.gate(idle="30", wait="true", stdin="the whole payload")
        self.assertEqual((res.returncode, res.stdout), (0, "ran\n"))
        with open(self.sentinel) as fh:
            self.assertEqual(fh.read(), "the whole payload")
        self.assertEqual(len(self.lines(1)), 1)


class LastUse(unittest.TestCase):
    def test_the_last_of_the_three_kinds_wins(self):
        self.assertEqual(nxdaemons.last_use(conn(10) + started(5), NOW), (5, 0))
        self.assertEqual(nxdaemons.last_use(started(10) + conn(5, "Established", 1), NOW), (5, 1))
        self.assertEqual(nxdaemons.last_use("nothing here\n", NOW), (None, None))


    def test_the_line_pattern_stays_linear(self):
        def cost(lines):  # the best of three, in CPU time: these machines are loaded
            text, best = "[NX v\n" * lines, []
            for _ in range(3):
                start = time.process_time()
                self.assertIsNone(nxdaemons.LINE.search(text))
                best.append(time.process_time() - start)
            return min(best)
        small, large = cost(4000), cost(16000)
        # 4 times the text: about 4 times the work when linear, about 16 times when each line scans the rest
        self.assertLess(large, 10 * max(small, 0.001))


if __name__ == "__main__":
    unittest.main()
