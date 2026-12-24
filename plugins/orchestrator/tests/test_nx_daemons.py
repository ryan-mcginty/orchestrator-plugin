"""Tests for plugins/orchestrator-nx/lib/nxdaemons.py: which Nx daemons sit idle, and stopping them.

`judge` is a pure function over a process table, folders and each daemon's own files, so most tests build a temporary
workspace and change one thing in the idle fixture, which is every test's control: a daemon (pid 100) that started 90
minutes ago and whose last connection closed 31 minutes ago with none open. The limit is 30 minutes throughout. The
subprocess tests signal only `sleep` children they started themselves, never a process of another session.
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
NX = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-nx")
sys.path.insert(0, os.path.join(NX, "lib"))
sys.dont_write_bytecode = True
import nxdaemons  # (after the sys.path line that makes it importable)

NOW = datetime(2026, 12, 23, 22, 0, 0, tzinfo=timezone.utc)
LIMIT = 30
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


class LastUse(unittest.TestCase):
    def test_the_last_of_the_three_kinds_wins(self):
        self.assertEqual(nxdaemons.last_use(conn(10) + started(5), NOW), (5, 0))
        self.assertEqual(nxdaemons.last_use(started(10) + conn(5, "Established", 1), NOW), (5, 1))
        self.assertEqual(nxdaemons.last_use("nothing here\n", NOW), (None, None))


if __name__ == "__main__":
    unittest.main()
