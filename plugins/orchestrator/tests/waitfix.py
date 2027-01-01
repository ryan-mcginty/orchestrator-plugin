"""A records folder, a data dir and a session registry for the wait tests: one seat row, its session state and the
registry entry that says it waits. Nothing is read from the real registry."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CORE_BIN = os.path.join(PLUGIN, "bin")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

import envfix
from orchlib import procs

SID = "11111111-2222-3333-4444-555555555555"
START = "Fri Dec 18 22:38:41 2026"
NOW = 1798000000.0
PID = 4242
TOKEN = "tok"


def iso(ts):
    import datetime
    return datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def start_child(case):
    """(pid, start) of a live child of `case`, which stands in for a Claude process."""
    # the child only has to stay alive while the test reads it; the cleanup kills it, so nothing waits the minute
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    case.addCleanup(child.wait)
    case.addCleanup(child.kill)
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(child.pid)], capture_output=True, text=True,
                         env=dict(os.environ, **procs.PS_ENV)).stdout
    return child.pid, " ".join(out.split())


class WaitFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = envfix.isolate(self, self.tmp)
        self.records = os.path.join(self.tmp, "records")
        self.data = os.path.join(self.tmp, "data")
        self.registry = os.path.join(self.config, "sessions")
        os.makedirs(self.records)
        os.makedirs(os.path.join(self.data, "sessions"))
        os.makedirs(self.registry)
        self.inbox("address", "set", "--dir", self.records, "--token", TOKEN, "--epoch", "0", "--state", "online",
                   "--name", "orch-a")
        self.rows = []
        self.alive = [(PID, START)]
        self.now = NOW

    def inbox(self, *args):
        n = 2 if args[0] == "address" else 1
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-inbox")] + list(args[:n]) + list(args[n:]),
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def roster(self, *seats):
        """Seat rows: `(name, from, terminal, workspace)`."""
        self.rows = ["seat name=%s from=%s terminal=%s workspace=%s worktree=%s dispatched=%s"
                     % (name, from_, terminal, workspace, self.tmp, iso(NOW - 7200))
                     for name, from_, terminal, workspace in seats]
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("".join(row + "\n" for row in self.rows))

    def seat(self):
        self.roster(("slice-1", "seat-1", "T-1", "ws1"))
        self.state()

    def state(self, session=SID, terminal="T-1", pid=PID, **fields):
        body = {"session": session, "terminal": terminal, "pid": pid, "pid_start": START, "at": iso(NOW - 600),
                "event": "prompt", "cwd": self.tmp}
        body.update(fields)
        with open(os.path.join(self.data, "sessions", session + ".json"), "w") as fh:
            json.dump(body, fh)

    def reg(self, pid=PID, stamp_age=600, reason="permission prompt", session=SID, **fields):
        body = {"pid": pid, "sessionId": session, "procStart": START, "pidDomain": sys.platform,
                "startedAt": int((NOW - 3600) * 1000), "status": "waiting",
                "statusUpdatedAt": int((self.now - stamp_age) * 1000), "waitingFor": reason}
        body.update(fields)
        with open(os.path.join(self.registry, "%d.json" % pid), "w") as fh:
            json.dump(body, fh)
        return body["statusUpdatedAt"]

    def snap(self, ok=True):
        return procs.Snapshot([{"pid": pid, "ppid": 1, "etime_s": 5, "start": start, "argv": "claude", "cwd": None}
                               for pid, start in self.alive], False, ok)
