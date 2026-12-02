"""Tests for orch-workspace-mark (the orchestrator-paradev plugin's `?` on the orchestrator's own sidebar row).

`superset` is a stub on PATH that logs every call, serves `workspaces list` from a JSON file and answers `workspaces
update` the way the real CLI does (the entry's new name as JSON). `orch-inbox` and `orch-questions` are the real core
commands. Nothing here touches a real workspace.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
CORE_BIN = os.path.join(CORE, "bin")
PARADEV = os.path.join(os.path.dirname(CORE), "orchestrator-paradev")
MARK = os.environ.get("ORCH_WORKSPACE_MARK_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-workspace-mark")

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.environ["STUB_LOG"], "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
    args = sys.argv[1:]
    mode = os.environ.get("STUB_MODE", "")
    if args[:2] == ["workspaces", "list"]:
        if mode == "list-fails":
            sys.stderr.write("error: not signed in\n")
            sys.exit(1)
        with open(os.environ["STUB_WORKSPACES"]) as fh:
            sys.stdout.write(fh.read())
        sys.exit(0)
    if args[:2] == ["workspaces", "update"]:
        if mode == "update-fails":
            sys.stderr.write("error: update refused\n")
            sys.exit(1)
        name = args[args.index("--name") + 1]
        print(json.dumps({"id": args[2], "name": "stale" if mode == "readback-mismatch" else name}))
        sys.exit(0)
    sys.stderr.write("stub: unexpected call %r\n" % args)
    sys.exit(99)
''').lstrip()


class MarkCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "dom")
        os.makedirs(self.records)
        self.stubdir = os.path.join(self.tmp, "stub")
        os.makedirs(self.stubdir)
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write(STUB.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(stub, 0o755)
        self.log = os.path.join(self.tmp, "calls.jsonl")
        self.workspaces = os.path.join(self.tmp, "workspaces.json")
        self.wt = os.path.join(self.tmp, "wt")
        os.makedirs(self.wt)
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt}])
        self.inbox("address", "set", "--token", "tok", "--epoch", "0", "--state", "online", "--name", "orch-a")
        self.counter = 0

    def set_workspaces(self, entries):
        with open(self.workspaces, "w") as fh:
            json.dump(entries, fh)

    def set_name(self, name):
        self.set_workspaces([{"id": "ws1", "name": name, "worktreePath": self.wt}])

    def inbox(self, *args):
        n = 2 if args[0] == "address" else 1
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-inbox")] + list(args[:n])
                              + ["--dir", self.records] + list(args[n:]), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def ask(self, folder="open", n=1):
        d = os.path.join(self.records, "questions", folder)
        os.makedirs(d, exist_ok=True)
        for _ in range(n):
            self.counter += 1
            with open(os.path.join(d, "q-20261122T0000%02d.000001Z-1-%08x.json" % (self.counter, self.counter)),
                      "w") as fh:
                fh.write("{}")

    def env(self, **extra):
        env = dict(os.environ)
        for key in list(env):
            if key.startswith(("CLAUDE_PLUGIN_OPTION_", "SUPERSET_", "STUB_")):
                del env[key]
        env.update({
            "PATH": os.pathsep.join([self.stubdir, CORE_BIN] + [
                d for d in env.get("PATH", "").split(os.pathsep)
                if d and not os.path.exists(os.path.join(d, "superset"))]),
            "STUB_LOG": self.log, "STUB_WORKSPACES": self.workspaces, "HOME": self.tmp,
            "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"),
        })
        env.update(extra)
        return env

    def mark(self, *extra, token="tok", cwd=None, ws="ws1", **env):
        cmd = [sys.executable, MARK, "--dir", self.records]
        if token is not None:
            cmd += ["--token", token]
        cmd += list(extra)
        if ws is not None:
            env.setdefault("SUPERSET_WORKSPACE_ID", ws)
        return subprocess.run(cmd, capture_output=True, text=True, env=self.env(**env), cwd=cwd or self.wt,
                              timeout=60)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def updates(self):
        return [c for c in self.calls() if c[:2] == ["workspaces", "update"]]

    def assertRan(self, proc, code, out=None):
        self.assertEqual(proc.returncode, code, "stdout:%s\nstderr:%s" % (proc.stdout, proc.stderr))
        if out is not None:
            self.assertEqual(proc.stdout.strip(), out)


class MarkTests(MarkCase):
    def test_marks_when_questions_open(self):
        self.ask()
        proc = self.mark()
        self.assertRan(proc, 0, "marked: ? dom-orchestrator")
        self.assertEqual(self.updates(), [["workspaces", "update", "ws1", "--local", "--name",
                                           "? dom-orchestrator", "--json"]])
        self.assertNotIn("--tag", self.updates()[0])

    def test_unmarks_when_none_open(self):
        self.set_name("? dom-orchestrator")
        proc = self.mark()
        self.assertRan(proc, 0, "unmarked: dom-orchestrator")
        self.assertEqual(self.updates()[0][4:6], ["--name", "dom-orchestrator"])

    def test_unchanged_when_already_marked(self):
        self.ask()
        self.set_name("? dom-orchestrator")
        self.assertRan(self.mark(), 0, "unchanged: ? dom-orchestrator")
        self.assertEqual(self.updates(), [])

    def test_unchanged_when_unmarked_and_none_open(self):
        self.assertRan(self.mark(), 0, "unchanged: dom-orchestrator")
        self.assertEqual(self.updates(), [])

    def test_answered_and_withdrawn_do_not_count(self):
        self.ask("answered")
        self.ask("withdrawn")
        self.ask("acted")
        self.set_name("? dom-orchestrator")
        self.assertRan(self.mark(), 0, "unmarked: dom-orchestrator")
        self.set_name("dom-orchestrator")
        self.assertRan(self.mark(), 0, "unchanged: dom-orchestrator")

    def test_an_open_question_marks_where_the_answered_one_did_not(self):  # control for the test above
        self.ask("answered")
        self.ask("open")
        self.assertRan(self.mark(), 0, "marked: ? dom-orchestrator")

    def test_unreadable_question_file_counts_as_open(self):
        d = os.path.join(self.records, "questions", "open")
        os.makedirs(d)
        with open(os.path.join(d, "q-20261122T000001.000001Z-1-00000001.json"), "w") as fh:
            fh.write("{not json")
        self.assertRan(self.mark(), 0, "marked: ? dom-orchestrator")

    def test_only_strips_the_exact_prefix(self):
        for name, want in (("?? x", "unchanged: ?? x"), ("?x", "unchanged: ?x"), ("?  x", "unmarked:  x"),
                           ("? ? x", "unmarked: ? x")):
            with self.subTest(name):
                self.set_name(name)
                self.assertRan(self.mark(), 0, want)
        self.assertEqual([u[5] for u in self.updates()], [" x", "? x"])

    def test_only_adds_one_prefix_to_a_name_that_is_not_the_usual_shape(self):
        self.ask()
        self.set_name("my own name")
        self.assertRan(self.mark(), 0, "marked: ? my own name")


class FindTests(MarkCase):
    def other(self, ws_id="ws2", name="seat-1", path=None):
        return {"id": ws_id, "name": name, "worktreePath": path or os.path.join(self.tmp, "seatwt")}

    def test_cwd_in_another_workspace_marks_only_the_env_workspace(self):
        seat = os.path.join(self.tmp, "seatwt")
        os.makedirs(seat)
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt}, self.other()])
        self.ask()
        self.assertRan(self.mark(cwd=seat), 0, "marked: ? dom-orchestrator")
        self.assertEqual([u[2] for u in self.updates()], ["ws1"])

    def test_workspace_flag_beats_the_environment(self):
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt}, self.other("ws2", "b")])
        self.ask()
        self.assertRan(self.mark("--workspace", "ws2"), 0, "marked: ? b")
        self.assertEqual([u[2] for u in self.updates()], ["ws2"])

    def test_env_workspace_missing_from_the_list_exits_1(self):
        self.ask()
        self.assertRan(self.mark(ws="nope"), 1)
        self.assertEqual(self.updates(), [])

    def test_non_holder_is_refused_and_renames_nothing(self):
        self.ask()
        proc = self.mark(token="not-the-token")
        self.assertRan(proc, 3)
        self.assertEqual(self.updates(), [])
        self.assertRan(self.mark(token="tok"), 0)  # control: the holder passes the same gate

    def test_a_smuggled_holder_line_does_not_pass_the_gate(self):
        with open(os.path.join(self.records, "ORCHESTRATOR"), "a") as fh:
            fh.write("holder: yes\n")
        self.ask()
        self.assertRan(self.mark(token="not-the-token"), 3)
        self.assertEqual(self.updates(), [])
        self.assertRan(self.mark(token="tok"), 0)  # control: the real holder still passes

    def test_a_reseating_holder_is_refused(self):
        self.ask()
        self.inbox("address", "set", "--token", "tok", "--epoch", "1", "--state", "reseating", "--bound-minutes", "5",
                   "--prev-terminal", "t1")
        self.assertRan(self.mark(), 3)
        self.assertEqual(self.updates(), [])

    def test_a_closed_address_is_refused(self):
        self.ask()
        self.inbox("address", "set", "--token", "tok", "--epoch", "1", "--state", "closed")
        self.assertRan(self.mark(), 3)
        self.assertEqual(self.updates(), [])

    def test_no_address_refuses(self):
        os.unlink(os.path.join(self.records, "ORCHESTRATOR"))
        self.ask()
        self.assertRan(self.mark(), 3)
        self.assertEqual(self.updates(), [])

    def test_token_is_required(self):
        self.assertRan(self.mark(token=None), 2)

    def test_entry_without_worktreePath_is_skipped(self):
        self.set_workspaces([{"id": "wsx", "name": "no path"}, {"id": "ws1", "name": "dom-orchestrator",
                                                                  "worktreePath": self.wt}])
        self.ask()
        self.assertRan(self.mark(ws=None), 0, "marked: ? dom-orchestrator")
        self.assertEqual([u[2] for u in self.updates()], ["ws1"])

    def test_cwd_match_when_no_id_is_given(self):
        self.ask()
        self.assertRan(self.mark(ws=None), 0, "marked: ? dom-orchestrator")

    def test_symlinked_cwd_matches(self):
        link = os.path.join(self.tmp, "link")
        os.symlink(self.wt, link)
        # getcwd() resolves symlinks, so the entry holds the link and the process stands in the real directory
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": link}])
        self.ask()
        self.assertRan(self.mark(ws=None, cwd=self.wt), 0, "marked: ? dom-orchestrator")

    def test_no_matching_workspace_exits_1(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        self.ask()
        self.assertRan(self.mark(ws=None, cwd=elsewhere), 1)
        self.assertEqual(self.updates(), [])

    def test_two_matching_workspaces_exits_1(self):
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt},
                             {"id": "ws2", "name": "b", "worktreePath": self.wt}])
        self.ask()
        self.assertRan(self.mark(ws=None), 1)
        self.assertEqual(self.updates(), [])


class FailureTests(MarkCase):
    def test_superset_missing_exits_1(self):
        os.unlink(os.path.join(self.stubdir, "superset"))
        self.ask()
        self.assertRan(self.mark(), 1)

    def test_superset_fails_exits_1(self):
        self.ask()
        proc = self.mark(STUB_MODE="list-fails")
        self.assertRan(proc, 1)
        self.assertNotIn("marked", proc.stdout)
        self.assertEqual(self.updates(), [])

    def test_update_failing_after_good_list_exits_1(self):
        self.ask()
        proc = self.mark(STUB_MODE="update-fails")
        self.assertRan(proc, 1)
        self.assertIn("name was not changed", proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(self.updates()), 1)  # control: the update was attempted

    def test_a_name_that_is_only_the_prefix_is_not_emptied(self):
        self.set_name("? ")
        proc = self.mark()
        self.assertRan(proc, 1)
        self.assertEqual(self.updates(), [])

    def test_non_list_json_exits_1(self):
        with open(self.workspaces, "w") as fh:
            fh.write('{"id": "ws1"}')
        self.ask()
        proc = self.mark()
        self.assertRan(proc, 1)
        self.assertIn("not a list", proc.stderr)
        self.assertEqual(self.updates(), [])

    def test_unparseable_json_exits_1(self):
        with open(self.workspaces, "w") as fh:
            fh.write("not json")
        self.ask()
        self.assertRan(self.mark(), 1)

    def test_readback_mismatch_exits_1(self):
        self.ask()
        proc = self.mark(STUB_MODE="readback-mismatch")
        self.assertRan(proc, 1)
        self.assertEqual(proc.stdout, "")

    def test_count_failure_exits_1_and_renames_nothing(self):
        os.makedirs(os.path.join(self.records, "questions"))
        with open(os.path.join(self.records, "questions", "open"), "w") as fh:  # a file where the folder belongs
            fh.write("x")
        self.set_name("? dom-orchestrator")
        self.assertRan(self.mark(), 1)
        self.assertEqual(self.updates(), [])


if __name__ == "__main__":
    unittest.main()
