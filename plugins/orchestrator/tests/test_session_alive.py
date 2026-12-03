"""Tests for orch-session-alive (the orchestrator-paradev plugin's backend liveness command).

`superset` is a stub on PATH that logs every call and serves `workspaces list`, `panes list` and `terminals list` from
JSON files. Nothing here touches a real workspace.

FIXTURES: the `real-*.json` files in `fixtures/alive/` ARE REAL CAPTURES (Claude Code 2.1.336, Superset CLI 2.0.13, one
own workspace, one scratch terminal at a time), with every id and title replaced by an invented one and nothing else
edited. They are the own live session, a bare shell (shown and not shown), a Claude starting in a shown terminal, and the
shell Claude exited back to (`/exit`). Every other fixture is SYNTHETIC (the ids, titles and paths are invented; the
shapes follow the same commands). Captures (c) `agents create` and (e) `--resume` were not taken: (c) is a ruled live
check after install; (e) a resumed session could not be produced in the time allowed, so its test is synthetic and
says so. The real shapes are `superset terminals list --workspace <id> --local --json`
(`{"sessions": [{terminalId, workspaceId, createdAt (ms), exited, exitCode, attached, title, customTitle}]}`) and
`panes list --json` (`tabs[].panes[]` with `terminalId`, `terminalTitle`, `agent`).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
PARADEV = os.path.join(os.path.dirname(CORE), "orchestrator-paradev")
ALIVE = os.environ.get("ORCH_SESSION_ALIVE_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-session-alive")
FIX = os.path.join(HERE, "fixtures", "alive")

WS = "11111111-aaaa-4aaa-8aaa-0000000000a1"
T1 = "cccccccc-0000-4000-8000-0000000000a1"
T2 = "cccccccc-0000-4000-8000-0000000000a2"

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys, time
    d = os.environ["STUB_DIR"]
    args = sys.argv[1:]
    with open(os.path.join(d, "calls.log"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    mode = os.environ.get("STUB_MODE", "")
    key = " ".join(args[:2])
    if mode.startswith("fail:") and mode[5:] == key:
        sys.stderr.write("error: not signed in\n")
        sys.exit(1)
    if mode.startswith("nonjson:") and mode[8:] == key:
        sys.stdout.write("<html>nope</html>\n")
        sys.exit(0)
    if mode.startswith("sleep:") and mode[6:] == key:
        time.sleep(30)
    names = {"workspaces list": "workspaces.json", "panes list": "panes.json", "terminals list": "terminals.json"}
    if key in names:
        path = os.path.join(d, names[key])
        if not os.path.exists(path):
            sys.stderr.write("stub: no fixture for %s\n" % key)
            sys.exit(1)
        sys.stdout.write(open(path).read())
        sys.exit(0)
    sys.stderr.write("stub: unexpected call %r\n" % args)
    sys.exit(99)
''').lstrip()


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


class AliveCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub = os.path.join(self.tmp, "stub")
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.stub)
        os.mkdir(self.bin)
        path = os.path.join(self.bin, "superset")
        with open(path, "w") as fh:
            fh.write(STUB)
        os.chmod(path, 0o755)

    def serve(self, workspaces="workspaces.json", panes=None, terminals=None):
        for name, src in (("workspaces.json", workspaces), ("panes.json", panes), ("terminals.json", terminals)):
            if src is not None:
                with open(os.path.join(self.stub, name), "w") as fh:
                    fh.write(fixture(src))

    def calls(self):
        path = os.path.join(self.stub, "calls.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(l) for l in fh.read().splitlines()]

    def run_alive(self, args=None, mode="", timeout=None):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], STUB_DIR=self.stub, STUB_MODE=mode)
        if timeout is not None:
            env["ORCH_SESSION_ALIVE_TIMEOUT"] = str(timeout)
        argv = [sys.executable, ALIVE] + (["--workspace", WS, "--terminal", T1] if args is None else list(args))
        proc = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=60)
        return proc

    def line(self, **kw):
        proc = self.run_alive(**kw)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertTrue(proc.stdout.endswith("\n"))
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1, proc.stdout)
        return lines[0]


class RuleTests(AliveCase):
    def test_workspace_gone(self):
        self.serve(workspaces="workspaces.json", panes="panes-empty.json", terminals="terminals-unattached.json")
        proc = self.run_alive(args=["--workspace", "11111111-aaaa-4aaa-8aaa-0000000000ff", "--terminal", T1])
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "no-session workspace gone\n")
        self.assertEqual([c[:2] for c in self.calls()], [["workspaces", "list"]])

    def test_pane_claude_alive_with_state(self):
        self.serve(panes="panes-claude-working.json", terminals="terminals-attached.json")
        self.assertEqual(self.line(), "alive agent=working")
        self.serve(panes="panes-claude-idle.json")
        self.assertEqual(self.line(), "alive agent=idle")

    def test_pane_claude_without_state_is_dash(self):
        panes = json.loads(fixture("panes-claude-working.json"))
        panes["tabs"][0]["panes"][0]["agent"] = {"id": "claude"}
        self.serve(terminals="terminals-attached.json")
        with open(os.path.join(self.stub, "panes.json"), "w") as fh:
            json.dump(panes, fh)
        self.assertEqual(self.line(), "alive agent=-")

    def test_pane_state_is_sanitised(self):
        panes = json.loads(fixture("panes-claude-working.json"))
        panes["tabs"][0]["panes"][0]["agent"] = {"id": "claude", "state": "wor\x1b[31mking\nextra line"}
        self.serve(terminals="terminals-attached.json")
        with open(os.path.join(self.stub, "panes.json"), "w") as fh:
            json.dump(panes, fh)
        self.assertEqual(self.line(), "alive agent=-")

    def test_pane_in_sidebar_counts(self):
        panes = json.loads(fixture("panes-claude-working.json"))
        panes["sidebar"] = {"tabs": panes["tabs"]}
        panes["tabs"] = []
        self.serve(terminals="terminals-attached.json")
        with open(os.path.join(self.stub, "panes.json"), "w") as fh:
            json.dump(panes, fh)
        self.assertEqual(self.line(), "alive agent=working")

    def test_pane_shows_no_claude(self):
        for name in ("panes-shell.json", "panes-other-agent.json"):
            self.serve(panes=name, terminals="terminals-attached.json")
            self.assertEqual(self.line(), "no-session terminal shows no Claude session", name)

    def test_pane_without_agent_key_shows_no_claude(self):
        panes = json.loads(fixture("panes-shell.json"))
        del panes["tabs"][0]["panes"][0]["agent"]
        self.serve(terminals="terminals-attached.json")
        with open(os.path.join(self.stub, "panes.json"), "w") as fh:
            json.dump(panes, fh)
        self.assertEqual(self.line(), "no-session terminal shows no Claude session")

    def test_unshown_present_is_alive_unshown_naming_rule(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        self.assertEqual(self.line(), "alive-unshown terminal present, not exited (no pane shows it)")

    def test_unshown_other_terminal_pane_is_unshown(self):
        self.serve(panes="panes-other-terminal.json", terminals="terminals-unattached.json")
        self.assertTrue(self.line().startswith("alive-unshown "))

    def test_unshown_absent_is_no_session(self):
        self.serve(panes="panes-empty.json", terminals="terminals-other-only.json")
        self.assertEqual(self.line(), "no-session terminal gone")

    def test_unshown_exited_is_no_session(self):
        self.serve(panes="panes-empty.json", terminals="terminals-exited.json")
        self.assertEqual(self.line(), "no-session terminal exited")

    def test_superset_failure_is_unknown(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        for key in ("workspaces list", "panes list", "terminals list"):
            for mode in ("fail:", "nonjson:"):
                self.assertEqual(self.line(mode=mode + key), "unknown superset %s failed" % key, mode + key)

    def test_wrong_json_shape_is_unknown(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        with open(os.path.join(self.stub, "terminals.json"), "w") as fh:
            fh.write('{"sessions": "nope"}')
        self.assertEqual(self.line(), "unknown superset terminals list failed")
        with open(os.path.join(self.stub, "panes.json"), "w") as fh:
            fh.write("[]")
        self.assertEqual(self.line(), "unknown superset panes list failed")

    def test_timeout_is_unknown(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        self.assertEqual(self.line(mode="sleep:panes list", timeout=1), "unknown superset panes list failed")

    def test_timeout_on_workspaces_and_terminals_is_unknown(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        for key in ("workspaces list", "terminals list"):
            self.assertEqual(self.line(mode="sleep:" + key, timeout=1), "unknown superset %s failed" % key)

    def test_bad_timeout_env_falls_back_to_default(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        for bad in ("0", "-3", "nan", "inf", "abc", ""):
            self.assertEqual(self.line(timeout=bad), "alive-unshown terminal present, not exited (no pane shows it)",
                             bad)

    def test_duplicate_terminal_prefers_not_exited(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        data = json.loads(fixture("terminals-unattached.json"))
        dead = dict(data["sessions"][0], exited=True, exitCode=0)
        for order in ([dead, data["sessions"][0]], [data["sessions"][0], dead]):
            with open(os.path.join(self.stub, "terminals.json"), "w") as fh:
                json.dump({"sessions": order}, fh)
            self.assertTrue(self.line().startswith("alive-unshown "))

    def test_abbreviated_flags_are_usage(self):
        proc = self.run_alive(args=["--work", WS, "--term", T1])
        self.assertEqual(proc.returncode, 2)

    def test_long_state_prints_dash_and_mixed_case_passes(self):
        for state, want in (("a" * 31, "-"), ("a" * 30, "a" * 30), ("Working_2-x", "Working_2-x")):
            panes = json.loads(fixture("panes-claude-working.json"))
            panes["tabs"][0]["panes"][0]["agent"] = {"id": "claude", "state": state}
            self.serve(terminals="terminals-attached.json")
            with open(os.path.join(self.stub, "panes.json"), "w") as fh:
                json.dump(panes, fh)
            self.assertEqual(self.line(), "alive agent=" + want)

    def test_every_call_passes_the_cli_flags(self):
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        self.line()
        calls = self.calls()
        self.assertEqual(calls[0], ["workspaces", "list", "--local", "--json"])
        self.assertEqual(calls[1], ["panes", "list", "--workspace", WS, "--json"])
        self.assertEqual(calls[2], ["terminals", "list", "--workspace", WS, "--local", "--json"])


OWN = "dddddddd-0000-4000-8000-0000000000d1"      # the capturing session's own terminal (real capture, id invented)
SCRATCH = "dddddddd-0000-4000-8000-0000000000d2"  # the scratch terminal (real capture, id invented)


class CaptureTests(AliveCase):
    """REAL captures unless a docstring says SYNTHETIC (see the module docstring)."""

    def alive_for(self, terminal):
        return self.line(args=["--workspace", WS, "--terminal", terminal])

    def test_capture_a_own_session_unshown(self):
        """REAL. The own session's terminal exists, is not exited, and no pane shows it (a CLI-launched terminal)."""
        self.serve(panes="real-own-and-shell-panes.json", terminals="real-own-and-shell-terminals.json")
        self.assertEqual(self.alive_for(OWN), "alive-unshown terminal present, not exited (no pane shows it)")

    def test_capture_b_bare_shell(self):
        """REAL. A scratch terminal from `terminals create` running a bare shell: not shown it is alive-unshown;
        shown in a pane (`panes new-tab`) its `agent` is null, so it shows no Claude session."""
        self.serve(panes="real-own-and-shell-panes.json", terminals="real-own-and-shell-terminals.json")
        self.assertEqual(self.alive_for(SCRATCH), "alive-unshown terminal present, not exited (no pane shows it)")
        self.serve(panes="real-shell-shown-panes.json", terminals="real-shell-shown-terminals.json")
        self.assertEqual(self.alive_for(SCRATCH), "no-session terminal shows no Claude session")

    def test_capture_claude_starting_is_alive_with_state(self):
        """REAL. `claude` started in the shown terminal: the badge reads `starting` while the banner draws."""
        self.serve(panes="real-claude-starting-panes.json", terminals="real-claude-starting-terminals.json")
        self.assertEqual(self.alive_for(SCRATCH), "alive agent=starting")
        self.assertEqual(self.alive_for(OWN), "alive agent=working")

    def test_capture_c_unshown_agents_create(self):
        """SYNTHETIC (a ruled live check after install, not captured). A seat made by `agents create` and not
        shown: `terminals list` has it, `attached: false`, and `panes list` has no pane for it. Falls under the
        unshown rule: alive-unshown, never a flag by itself."""
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        self.assertEqual(self.line(), "alive-unshown terminal present, not exited (no pane shows it)")

    def test_capture_d_exited_to_shell(self):
        """REAL. `claude --model haiku` ran in a shown terminal and exited (`/exit`) back to the shell: the terminal is
        not exited, the pane stays and its `agent` is null (no stale badge; the title stays `Claude Code`), so it
        falls under 'shows no Claude session'. Never `alive agent=` (NL9 does not occur on this build)."""
        self.serve(panes="real-exited-to-shell-panes.json", terminals="real-exited-to-shell-terminals.json")
        shown = self.alive_for(SCRATCH)
        self.assertEqual(shown, "no-session terminal shows no Claude session")
        self.assertFalse(shown.startswith("alive agent="))
        self.assertEqual(self.alive_for(OWN), "alive agent=working")

    def test_capture_d_unshown_exited_to_shell(self):
        """SYNTHETIC. The same shell with no pane shows nothing of Claude: the unshown rule, so alive-unshown, which
        cannot tell it from a live session (`proc=` is primary)."""
        self.serve(panes="panes-empty.json", terminals="terminals-unattached.json")
        self.assertTrue(self.line().startswith("alive-unshown "))

    def test_capture_e_resumed(self):
        """SYNTHETIC (no real capture: a resumed scratch session could not be produced in time). A session resumed
        with `--resume` in a shown terminal: an ordinary claude pane."""
        self.serve(panes="panes-claude-idle.json", terminals="terminals-attached.json")
        self.assertEqual(self.line(), "alive agent=idle")


class OneLineTests(AliveCase):
    def test_one_line_always(self):
        cases = [("panes-empty.json", "terminals-unattached.json", ""),
                 ("panes-empty.json", "terminals-exited.json", ""),
                 ("panes-empty.json", "terminals-other-only.json", ""),
                 ("panes-shell.json", "terminals-attached.json", ""),
                 ("panes-claude-working.json", "terminals-attached.json", ""),
                 ("panes-claude-idle.json", "terminals-attached.json", "fail:panes list"),
                 ("panes-claude-idle.json", "terminals-attached.json", "nonjson:workspaces list"),
                 ("panes-empty.json", "terminals-attached.json", "fail:terminals list")]
        for panes, terminals, mode in cases:
            self.serve(panes=panes, terminals=terminals)
            self.line(mode=mode)

    def test_usage_exits_2_with_one_line(self):
        for args in ([], ["--workspace", WS], ["--terminal", T1], ["--bogus"]):
            proc = self.run_alive(args=args)
            self.assertEqual(proc.returncode, 2, args)
            self.assertEqual(proc.stdout.count("\n"), 1, args)
            self.assertEqual(proc.stderr, "")

    def test_no_superset_on_path_is_unknown(self):
        os.remove(os.path.join(self.bin, "superset"))
        env = dict(os.environ, PATH=self.bin)
        proc = subprocess.run([sys.executable, ALIVE, "--workspace", WS, "--terminal", T1], capture_output=True,
                              text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "unknown superset workspaces list failed\n")


class ParadevwsTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(PARADEV, "lib"))
        self.addCleanup(sys.path.remove, os.path.join(PARADEV, "lib"))
        import paradevws
        self.paradevws = paradevws

    def test_paradevws_run_timeout_default_unchanged(self):
        with mock.patch.object(self.paradevws.subprocess, "run") as fake:
            self.paradevws.run(["x"])
            self.assertEqual(fake.call_args[1]["timeout"], 60)
            self.paradevws.run(["x"], timeout=10)
            self.assertEqual(fake.call_args[1]["timeout"], 10)

    def test_entries_passes_timeout(self):
        done = subprocess.CompletedProcess([], 0, stdout="[]", stderr="")
        with mock.patch.object(self.paradevws.subprocess, "run", return_value=done) as fake:
            self.paradevws.entries()
            self.assertEqual(fake.call_args[1]["timeout"], 60)
            self.paradevws.entries(timeout=10)
            self.assertEqual(fake.call_args[1]["timeout"], 10)


if __name__ == "__main__":
    unittest.main()
