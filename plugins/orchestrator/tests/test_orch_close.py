"""Tests for `orch-close` (the orchestrator-paradev plugin's checked close and archive), as a subprocess.

`superset` is a stateful stub on PATH (the `test_reseat.py` pattern): it logs every call as a JSON line and keeps the
workspaces, terminals and panes in `state.json`; `panes close` ends the pane's terminal unless `--keep-terminal`,
`terminals close` disposes one, `workspaces archive` reports `deleted`/`failed`, `workspaces update --clear-tags` clears
the tags. `STUB_FAIL=<op>` makes an operation exit 1; `STUB_DISPOSE=<status>` changes what `terminals close` reports;
`STUB_ARCHIVE=failed` makes the archive report a failure; `STUB_BAD_JSON=<op>` prints garbage for an operation.
`orch-roster` and `orch-inbox` are the real core commands, run against a temp records folder. Nothing here touches a
real workspace.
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
ORCH_CLOSE = os.environ.get("ORCH_CLOSE_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-close")

WS_OWN, WS_SEAT, WS_OTHER, WS_SWEPT = "ws-own", "ws-seat", "ws-other", "ws-swept"
T_OWN, T_SEAT, T_UNSHOWN, T_OTHER = "t-own", "t-seat", "t-unshown", "t-other"
TOKEN = "t" * 32

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    d = os.environ["STUB_DIR"]
    args = sys.argv[1:]
    with open(os.path.join(d, "calls.log"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    def opt(name):
        return args[args.index(name) + 1] if name in args else None
    def load():
        with open(os.path.join(d, "state.json")) as fh:
            return json.load(fh)
    def save(state):
        with open(os.path.join(d, "state.json"), "w") as fh:
            json.dump(state, fh)
    op = " ".join(args[:2])
    if os.environ.get("STUB_FAIL") == op:
        sys.stderr.write("error: %s failed\n" % op)
        sys.exit(1)
    if os.environ.get("STUB_BAD_JSON") == op:
        sys.stdout.write("not json{")
        sys.exit(0)
    st = load()
    if op == "workspaces list":
        print(json.dumps(st["workspaces"]))
    elif op == "terminals list":
        print(json.dumps({"sessions": [dict(v, terminalId=k) for k, v in st["terminals"].items()]}))
    elif op == "panes list":
        panes = [{"id": p["id"], "kind": p.get("kind", "terminal"), "terminalId": p.get("terminalId")} for p in st["panes"]]
        print(json.dumps({"activeTabId": None, "tabs": [{"id": "tab-1", "panes": panes}], "sidebar": {"tabs": []}}))
    elif op == "panes close":
        pid = opt("--pane")
        pane = [p for p in st["panes"] if p["id"] == pid]
        st["panes"] = [p for p in st["panes"] if p["id"] != pid]
        if pane and pane[0].get("terminalId") and "--keep-terminal" not in args:
            st["terminals"].pop(pane[0]["terminalId"], None)
        save(st)
        print(json.dumps({"closed": pid}))
    elif op == "terminals close":
        st["terminals"].pop(opt("--terminal"), None)
        save(st)
        print(json.dumps({"status": os.environ.get("STUB_DISPOSE", "disposed")}))
    elif op == "workspaces archive":
        wid = args[2]
        if os.environ.get("STUB_ARCHIVE") == "failed":
            print(json.dumps({"deleted": [], "failed": [{"id": wid, "error": "busy"}]}))
        else:
            st["archived"].append(wid)
            save(st)
            print(json.dumps({"deleted": [{"id": wid}], "failed": []}))
    elif op == "workspaces update":
        for w in st["workspaces"]:
            if w["id"] == args[2] and "--clear-tags" in args:
                w["tags"] = []
        save(st)
        print(json.dumps({"ok": True}))
    elif op == "terminals read":
        print(json.dumps({"text": ""}))
    else:
        sys.stderr.write("stub: unexpected call %r\n" % args)
        sys.exit(99)
''').lstrip()


class CloseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub = os.path.join(self.tmp, "stub")
        os.mkdir(self.stub)
        path = os.path.join(self.stub, "superset")
        with open(path, "w") as fh:
            fh.write(STUB)
        os.chmod(path, 0o755)
        self.dir = os.path.join(self.tmp, "records")
        os.mkdir(self.dir)
        self.env = dict(os.environ, HOME=self.tmp, CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "cfg"), STUB_DIR=self.stub,
                        PATH=os.pathsep.join([self.stub, CORE_BIN, os.environ.get("PATH", "")]),
                        SUPERSET_WORKSPACE_ID=WS_OWN, SUPERSET_TERMINAL_ID=T_OWN)
        for key in ("CLAUDE_CODE_SESSION_ID", "STUB_FAIL", "STUB_DISPOSE", "STUB_ARCHIVE", "STUB_BAD_JSON"):
            self.env.pop(key, None)
        self.trees = {}
        for name in (WS_SEAT, WS_SWEPT, WS_OTHER, WS_OWN):
            tree = os.path.join(self.tmp, "tree-" + name)
            os.mkdir(tree)
            subprocess.run(["git", "init", "-q", tree], check=True, capture_output=True)
            self.trees[name] = tree
        self.state = {
            "workspaces": [
                {"id": WS_OWN, "name": "dom-orchestrator", "tags": ["dom"], "worktreePath": self.trees[WS_OWN]},
                {"id": WS_SEAT, "name": "dom-seat", "tags": ["dom"], "worktreePath": self.trees[WS_SEAT]},
                {"id": WS_SWEPT, "name": "dom-swept", "tags": ["dom"], "worktreePath": self.trees[WS_SWEPT]},
                {"id": WS_OTHER, "name": "else-seat", "tags": ["else"], "worktreePath": self.trees[WS_OTHER]}],
            "terminals": {T_OWN: {"exited": False}, T_SEAT: {"exited": False}, T_UNSHOWN: {"exited": False},
                          T_OTHER: {"exited": False}},
            "panes": [{"id": "pane-seat", "terminalId": T_SEAT, "kind": "terminal"}],
            "archived": []}
        self.save_state()
        self.core("orch-inbox", "address", "set", "--dir", self.dir, "--token", TOKEN, "--epoch", "0", "--state",
                  "online", "--name", "orch")
        self.core("orch-roster", "--dir", self.dir, "me", "--name", "orch", "--terminal", T_OWN, "--workspace", WS_OWN)
        self.core("orch-roster", "--dir", self.dir, "add", "seat-x", "from=orch", "workspace=" + WS_SEAT,
                  "terminal=" + T_SEAT)

    def core(self, name, *args):
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, name)] + list(args), capture_output=True,
                              text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, "%s %s: %s" % (name, args, proc.stderr))
        return proc

    def save_state(self):
        with open(os.path.join(self.stub, "state.json"), "w") as fh:
            json.dump(self.state, fh)

    def load_state(self):
        with open(os.path.join(self.stub, "state.json")) as fh:
            return json.load(fh)

    def close_address(self):
        self.core("orch-inbox", "address", "set", "--dir", self.dir, "--token", TOKEN, "--epoch", "1", "--state",
                  "closed")

    def close(self, *args, token=True, env=None):
        argv = [sys.executable, ORCH_CLOSE, "--dir", self.dir] + (["--token", TOKEN] if token else []) + list(args)
        return subprocess.run(argv, capture_output=True, text=True, env=env or self.env, timeout=120)

    def calls(self):
        path = os.path.join(self.stub, "calls.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def mutating(self):
        """The calls that close, archive or update, in order."""
        return [c for c in self.calls() if c[:2] in (["panes", "close"], ["terminals", "close"],
                                                     ["workspaces", "archive"], ["workspaces", "update"])]

    def assertNoTraceback(self, proc):
        self.assertNotIn("Traceback", proc.stderr + proc.stdout)


class TerminalCloseTests(CloseCase):
    def test_a_seat_terminal_shown_in_a_pane_closes_by_the_pane_and_is_re_listed(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("closed: %s (pane pane-seat)" % T_SEAT, proc.stdout)
        self.assertEqual([c[:2] for c in self.mutating()], [["panes", "close"]])
        self.assertNotIn(T_SEAT, self.load_state()["terminals"])
        self.assertIn(["terminals", "list", "--workspace", WS_SEAT, "--local", "--json"], self.calls())

    def test_a_terminal_shown_only_by_a_chat_pane_is_closed_by_terminals_close_never_the_chat_pane(self):
        self.state["panes"] = [{"id": "pane-chat", "terminalId": T_SEAT, "kind": "chat"}]
        self.save_state()
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # the terminal is ended first; only the pane its close left dead is cleaned up after
        self.assertEqual([c[:2] for c in self.mutating()][0], ["terminals", "close"])

    def test_the_pane_form_closes_the_pane_and_its_terminal(self):
        proc = self.close("--workspace", WS_SEAT, "--pane", "pane-seat")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["panes", "close"]])

    def test_a_terminal_no_pane_shows_closes_with_terminals_close_and_disposed_is_checked(self):
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "terminal=" + T_UNSHOWN)
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_UNSHOWN)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["terminals", "close"]])
        self.assertIn("closed: %s (terminal close)" % T_UNSHOWN, proc.stdout)

    def test_a_status_that_is_not_disposed_is_exit_6(self):
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "terminal=" + T_UNSHOWN)
        env = dict(self.env, STUB_DISPOSE="pending")
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_UNSHOWN, env=env)
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertIn("not disposed", proc.stderr)

    def test_a_close_that_fails_is_exit_1_in_one_line(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, env=dict(self.env, STUB_FAIL="panes close"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)
        self.assertNoTraceback(proc)

    def test_malformed_json_from_a_listing_is_exit_1_with_no_traceback(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, env=dict(self.env, STUB_BAD_JSON="panes list"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)
        self.assertEqual(self.mutating(), [])

    def test_another_efforts_terminal_with_a_valid_token_is_refused_and_nothing_runs(self):
        proc = self.close("--workspace", WS_OTHER, "--terminal", T_OTHER)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("refused: ", proc.stdout)
        self.assertIn("partner: ! superset terminals close --workspace %s --local --terminal %s --json" % (
            WS_OTHER, T_OTHER), proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_the_own_terminal_is_refused(self):
        proc = self.close("--workspace", WS_OWN, "--terminal", T_OWN)
        self.assertEqual(proc.returncode, 3, proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_a_missing_or_wrong_token_is_refused(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, token=False)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        argv = [sys.executable, ORCH_CLOSE, "--dir", self.dir, "--token", "w" * 32, "--workspace", WS_SEAT,
                "--terminal", T_SEAT]
        proc = subprocess.run(argv, capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_a_reseating_address_refuses(self):
        self.core("orch-inbox", "address", "set", "--dir", self.dir, "--token", TOKEN, "--epoch", "1", "--state",
                  "reseating", "--bound-minutes", "20")
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_dry_run_prints_the_verdict_and_closes_nothing(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("allowed: ", proc.stdout)
        self.assertEqual(self.mutating(), [])
        proc = self.close("--workspace", WS_OTHER, "--terminal", T_OTHER, "--dry-run")
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(self.mutating(), [])

    def test_a_launch_row_makes_its_one_terminal_closable_in_the_workspace_it_names(self):
        self.state["terminals"]["t-launched"] = {"exited": False}
        self.state["terminals"]["t-launched-2"] = {"exited": False}
        self.save_state()
        self.core("orch-roster", "--dir", self.dir, "launched", "t-launched", "of=orch", "workspace=" + WS_OTHER)
        proc = self.close("--workspace", WS_OTHER, "--terminal", "t-launched")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        proc = self.close("--workspace", WS_OTHER, "--terminal", "t-launched-2")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)

    def test_bad_input_is_exit_2_in_one_line(self):
        for args in (["--terminal", T_SEAT], ["--workspace", WS_SEAT, "--terminal", "a b"],
                     ["--archive", WS_SEAT, "--workspace", WS_SEAT], ["--workspace", WS_SEAT, "--pane", "p", "--own"]):
            proc = self.close(*args)
            self.assertEqual(proc.returncode, 2, (args, proc.stdout, proc.stderr))
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, args)
            self.assertNoTraceback(proc)


class ArchiveTests(CloseCase):
    def test_an_online_archive_of_a_roster_workspace_runs_and_clears_no_tags(self):
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("archived: %s" % WS_SEAT, proc.stdout)
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "archive"]])
        ws = [w for w in self.load_state()["workspaces"] if w["id"] == WS_SEAT][0]
        self.assertEqual(ws["tags"], ["dom"])

    def test_an_archive_that_reports_failed_is_exit_6(self):
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_ARCHIVE="failed"))
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)

    def test_a_dirty_worktree_is_refused(self):
        with open(os.path.join(self.trees[WS_SEAT], "unsaved.txt"), "w") as fh:
            fh.write("work")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("uncommitted", proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_another_efforts_workspace_is_refused(self):
        proc = self.close("--archive", WS_OTHER)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_a_swept_workspace_on_no_row_is_refused_online_and_allowed_closed_with_no_token_and_tags_cleared_after(self):
        proc = self.close("--archive", WS_SWEPT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.close_address()
        proc = self.close("--archive", WS_SWEPT, token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "archive"], ["workspaces", "update"]])
        self.assertIn("--clear-tags", self.mutating()[1])

    def test_a_closed_folder_that_is_not_the_callers_refuses_the_tokenless_paths(self):
        self.close_address()
        env = dict(self.env, SUPERSET_WORKSPACE_ID="ws-someone-else")
        proc = self.close("--archive", WS_SWEPT, token=False, env=env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        env = dict(self.env)
        env.pop("SUPERSET_WORKSPACE_ID")
        proc = self.close("--archive", WS_SWEPT, token=False, env=env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_own_clears_the_tags_before_the_archive_and_a_retry_after_cleared_tags_works(self):
        self.close_address()
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "update"], ["workspaces", "archive"]])
        # the retry: tags already cleared, the workspace still listed
        self.state = self.load_state()
        self.state["archived"] = []
        self.save_state()
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_own_on_an_online_address_is_refused(self):
        proc = self.close("--archive", WS_OWN, "--own")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])


if __name__ == "__main__":
    unittest.main()
