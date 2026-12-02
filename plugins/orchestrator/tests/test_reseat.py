"""Tests for orch-reseat (the orchestrator-paradev plugin's self-re-seat command).

`superset` is a stub on PATH that logs every call and plays the launcher: `agents create` prints the JSON the real
CLI prints, and (when asked) starts a fake successor that goes online in the address file a moment later, the way a
real successor boots on its own. `orch-inbox` and `orch-continuation-lint` are the real core commands.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
CORE_BIN = os.path.join(CORE, "bin")
PARADEV = os.path.join(os.path.dirname(CORE), "orchestrator-paradev")
RESEAT = os.environ.get("ORCH_RESEAT_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-reseat")
MANIFEST = os.path.join(PARADEV, ".claude-plugin", "plugin.json")

EXIT_BAD = 2
EXIT_REFUSED = 3
EXIT_READBACK = 4
EXIT_LAUNCH = 5

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, subprocess, sys
    with open(os.environ["STUB_LOG"], "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
    args = sys.argv[1:]
    def opt(name):
        return args[args.index(name) + 1] if name in args else None
    if args[:2] == ["agents", "create"]:
        if os.environ.get("STUB_CREATE") == "hang":
            import time
            time.sleep(60)
        if os.environ.get("STUB_CREATE") == "fail":
            sys.stderr.write("error: workspace not found\n")
            sys.exit(1)
        if os.environ.get("STUB_SUCCESSOR") == "1":
            subprocess.Popen([sys.executable, os.environ["STUB_SUCCESSOR_SCRIPT"]])
        print(json.dumps({"kind": "terminal", "sessionId": "term-successor", "label": "Claude"}))
        sys.exit(0)
    if args[:2] == ["terminals", "wait"]:
        if os.environ.get("STUB_BANNER") == "1":
            print(json.dumps({"terminalId": opt("--terminal"), "matched": "Claude Code v2"}))
            sys.exit(0)
        sys.stderr.write("timed out\n")
        sys.exit(1)
    sys.stderr.write("stub: unexpected call %r\n" % args)
    sys.exit(99)
''').lstrip()

SUCCESSOR = textwrap.dedent(r'''
    import os, subprocess, sys, time
    time.sleep(float(os.environ.get("STUB_SUCCESSOR_DELAY", "0.3")))
    records = os.environ["STUB_RECORDS"]
    os.environ["FAKE_PASS"] = "1"  # a fake `orch-inbox` in front of the real one (CallTimeoutTests) never hangs the successor
    out = subprocess.run(["orch-inbox", "address", "get", "--dir", records], capture_output=True, text=True).stdout
    fields = dict(l.split(": ", 1) for l in out.splitlines() if ": " in l)
    with open(os.environ["STUB_SEEN"], "w") as fh:
        fh.write(out)
    subprocess.run(["orch-inbox", "address", "set", "--dir", records, "--token", "successor-token",
                    "--epoch", fields["epoch"], "--state", "online", "--name", "orch-successor",
                    "--ref", "b2b2b2"], check=True, capture_output=True)
''')


class ReseatCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.records = os.path.join(self.tmp, "records")
        os.makedirs(self.records)
        self.address = os.path.join(self.records, "ORCHESTRATOR")
        self.stubdir = os.path.join(self.tmp, "stub")
        os.makedirs(self.stubdir)
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write(STUB.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(stub, 0o755)
        self.successor = os.path.join(self.tmp, "successor.py")
        with open(self.successor, "w") as fh:
            fh.write(SUCCESSOR)
        self.log = os.path.join(self.tmp, "calls.jsonl")
        self.seen = os.path.join(self.tmp, "seen-by-successor.txt")
        self.continuation = os.path.join(self.tmp, "CONTINUATION.md")
        self.write_continuation(valid=True)
        self.inbox("address", "set", "--token", "old-token", "--epoch", "0", "--state", "online",
                   "--name", "orch-old", "--ref", "a1a1a1")

    def env(self, **extra):
        env = dict(os.environ)
        for key in list(env):
            if key.startswith(("CLAUDE_PLUGIN_OPTION_", "SUPERSET_", "STUB_")):
                del env[key]
        env.update({
            # Any real `superset` stays off PATH, so a test that removes or breaks the stub can never reach it.
            "PATH": os.pathsep.join([self.stubdir, CORE_BIN] + [
                d for d in env.get("PATH", "").split(os.pathsep)
                if d and not os.path.exists(os.path.join(d, "superset"))]),
            "STUB_LOG": self.log, "STUB_RECORDS": self.records, "STUB_SEEN": self.seen,
            "STUB_SUCCESSOR_SCRIPT": self.successor, "ORCH_RESEAT_POLL": "0.1",
        })
        env.update(extra)
        return env

    def inbox(self, *args):
        cmd = [sys.executable, os.path.join(CORE_BIN, "orch-inbox")] + list(args[:2] if args[0] == "address" else args[:1])
        rest = list(args[2:] if args[0] == "address" else args[1:])
        proc = subprocess.run(cmd + ["--dir", self.records] + rest, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def write_continuation(self, valid):
        template = subprocess.run(
            [sys.executable, os.path.join(CORE_BIN, "orch-continuation-lint"), "--print-template", "--kind",
             "orchestrator"], capture_output=True, text=True, check=True).stdout
        lines = []
        for line in template.splitlines():
            if line.startswith("<!--"):
                lines.append("None." if valid else "")
            else:
                lines.append(line)
        with open(self.continuation, "w") as fh:
            fh.write("\n".join(lines) + "\n")

    def reseat(self, *extra, env=None, timeout=60, base=True):
        args = [sys.executable, RESEAT]
        if base:
            args += ["--dir", self.records, "--workspace", "ws-1", "--agent", "claude", "--model",
                     "claude-test-model-1", "--prompt-file", self.continuation, "--token", "old-token",
                     "--terminal", "term-old", "--banner-timeout", "5", "--online-timeout", "5"]
        args += list(extra)
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env or self.env())

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return [json.loads(line) for line in fh]

    def addr(self):
        # The file itself: `address get` no longer prints the token, and these tests assert who holds it.
        with open(self.address) as fh:
            return dict(line.split(": ", 1) for line in fh.read().splitlines() if ": " in line)

    def assertUntouched(self, before):
        with open(self.address) as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(self.calls(), [])

    def snapshot(self):
        with open(self.address) as fh:
            return fh.read()


class GateTests(ReseatCase):
    def test_dry_run_executes_nothing(self):
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", "--dry-run", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertUntouched(before)
        out = proc.stdout
        for needle in ("orch-inbox address get", "orch-continuation-lint --kind orchestrator",
                       "--state reseating", "--prev-terminal term-old", "superset agents create",
                       "--model claude-test-model-1", "superset terminals wait", "Claude Code v[0-9]"):
            self.assertIn(needle, out)
        self.assertIn("Read %s and follow it." % self.continuation, out)

    def test_gate_refuses_without_declaration(self):
        before = self.snapshot()
        proc = self.reseat(env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("background", proc.stderr)
        self.assertUntouched(before)

    def test_gate_refuses_a_token_that_does_not_hold_the_address(self):
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)  # sanity: the same setup passes with the right token
        # A successor now holds the address, so the old token is refused and nothing is written or launched.
        os.remove(self.log)
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("does not hold the address", proc.stderr)  # the gate refused, before any write was tried
        self.assertUntouched(before)

    def test_gate_reads_holder_not_a_token_line(self):
        # the gate asks `address get --token <t>` and trusts `holder:`. A `get` that still prints a matching
        # `token:` line but says `holder: no` must be refused; one that prints no token but `holder: yes` must pass.
        fake = os.path.join(self.stubdir, "orch-inbox")
        real = os.path.join(CORE_BIN, "orch-inbox")
        for holder, token_line, want in (("no", True, EXIT_REFUSED), ("yes", False, 0)):
            with self.subTest(holder=holder, token_line=token_line):
                with open(fake, "w") as fh:
                    fh.write(textwrap.dedent("""\
                        #!%s
                        import json, os, subprocess, sys
                        a = sys.argv[1:]
                        if a[:2] == ["address", "get"]:
                            with open(os.environ["FAKE_GET_LOG"], "a") as fh:
                                fh.write(json.dumps(a) + "\\n")
                            print("name: orch-old"); print("state: online"); print("epoch: 1")
                            if %r:
                                print("token: old-token")
                            if "--token" in a:
                                print("holder: " + %r)
                            sys.exit(0)
                        sys.exit(subprocess.call([sys.executable, %r] + a))
                        """ % (sys.executable, token_line, holder, real)))
                os.chmod(fake, 0o755)
                glog = os.path.join(self.tmp, "get-%s.log" % holder)
                before = self.snapshot()
                if os.path.exists(self.log):
                    os.remove(self.log)
                proc = self.reseat("--no-background-tasks", "--online-timeout", "1",
                                   env=self.env(FAKE_GET_LOG=glog, STUB_BANNER="1"))
                with open(glog) as fh:
                    gets = [json.loads(line) for line in fh]
                self.assertIn("--token", gets[0], gets)
                self.assertEqual(gets[0][gets[0].index("--token") + 1], "old-token")
                if want == EXIT_REFUSED:
                    self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
                    self.assertIn("does not hold the address", proc.stderr)
                    self.assertUntouched(before)
                else:
                    self.assertNotEqual(proc.returncode, EXIT_REFUSED, proc.stderr)  # passed the gate
                    self.assertEqual(self.addr()["state"], "reseating")
                    self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"], ["terminals", "wait"]])

    def test_gate_refuses_while_reseating(self):
        self.inbox("address", "set", "--token", "old-token", "--epoch", "1", "--state", "reseating",
                   "--bound-minutes", "5")
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertUntouched(before)

    def test_gate_refuses_a_closed_address(self):
        self.inbox("address", "set", "--token", "old-token", "--epoch", "1", "--state", "closed")
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("closed", proc.stderr)
        self.assertUntouched(before)

    def test_gate_refuses_a_continuation_that_does_not_lint(self):
        self.write_continuation(valid=False)
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("lint", proc.stderr)
        self.assertUntouched(before)

    def test_needs_its_own_terminal_id(self):
        before = self.snapshot()
        args = ["--dir", self.records, "--workspace", "ws-1", "--agent", "claude", "--model", "m-1",
                "--prompt-file", self.continuation, "--token", "old-token", "--no-background-tasks"]
        proc = self.reseat(*args, base=False, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertUntouched(before)
        # The terminal id can come from Superset's own env instead of the flag.
        proc = self.reseat(*args, base=False, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1",
                                                           SUPERSET_TERMINAL_ID="term-env"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.seen) as fh:
            self.assertIn("prev_terminal: term-env", fh.read())


class HandOverTests(ReseatCase):
    def test_hands_over_to_a_successor(self):
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # What the successor saw when it booted: reseating, by the old holder, with the bound and the old terminal.
        with open(self.seen) as fh:
            seen = dict(l.split(": ", 1) for l in fh.read().splitlines() if ": " in l)
        self.assertEqual((seen["state"], seen["epoch"]), ("reseating", "1"))
        self.assertNotIn("token", seen)  # `address get` never prints it, so the successor never sees the old one
        self.assertEqual(seen["prev_terminal"], "term-old")
        self.assertEqual(seen["bound_minutes"], "20")
        # The successor holds the address now.
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"], addr["epoch"]), ("online", "successor-token", "2"))
        calls = self.calls()
        self.assertEqual([c[:2] for c in calls], [["agents", "create"], ["terminals", "wait"]])
        create = calls[0]
        for flag, value in (("--workspace", "ws-1"), ("--agent", "claude"), ("--model", "claude-test-model-1"),
                            ("--prompt", "Read %s and follow it." % self.continuation)):
            self.assertEqual(create[create.index(flag) + 1], value)
        self.assertIn("--local", create)
        wait = calls[1]
        self.assertEqual(wait[wait.index("--terminal") + 1], "term-successor")
        self.assertEqual(wait[wait.index("--match") + 1], "Claude Code v[0-9]")
        self.assertIn("term-successor", proc.stdout)

    def test_an_oversized_state_only_warns_and_the_hand_over_goes_through(self):
        with open(self.continuation, encoding="utf-8") as fh:
            text = fh.read()
        text = text.replace("## State\n\nNone.", "## State\n\n" + "x" * 20000, 1)
        with open(self.continuation, "w", encoding="utf-8") as fh:
            fh.write(text)
        # The real lint, on the same file the gate reads, warns and exits 0 (so this test is not true with the
        # size feature deleted).
        lint = subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-continuation-lint"), "--kind",
                               "orchestrator", self.continuation], capture_output=True, text=True)
        self.assertEqual(lint.returncode, 0, lint.stdout)
        self.assertIn("WARN section State is", lint.stdout)
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.addr()["state"], "online")

    def test_failed_banner_leaves_reseating_and_never_reclaims_online(self):
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="0", STUB_BANNER="0"))
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"], addr["epoch"]), ("reseating", "old-token", "1"))
        self.assertIn("no Claude Code banner", proc.stderr)  # the banner check failed, not only the epoch wait
        self.assertIn("term-successor", proc.stderr)  # the partner needs the terminal to look at
        self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"], ["terminals", "wait"]])

    def test_banner_without_a_new_epoch_is_a_failed_read_back(self):
        proc = self.reseat("--no-background-tasks", "--online-timeout", "1",
                           env=self.env(STUB_SUCCESSOR="0", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", "old-token"))

    def test_launch_failure_leaves_reseating(self):
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_CREATE="fail", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_LAUNCH, proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", "old-token"))
        self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"]])

    def test_a_missing_command_is_caught_before_anything_is_written(self):
        # No `superset` on PATH: the gate refuses as bad input with the address untouched, never after `reseating`.
        os.remove(os.path.join(self.stubdir, "superset"))
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertIn("superset", proc.stderr)
        self.assertUntouched(before)

    def test_a_command_that_cannot_start_after_reseating_is_a_failed_launch(self):
        # `superset` is on PATH but can't be executed (its interpreter is gone): the failure comes after the
        # write, so it must read as a failed launch with `reseating` standing, not as bad input.
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write("#!/nonexistent/interpreter\n")
        os.chmod(stub, 0o755)
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_LAUNCH, proc.stderr)
        self.assertIn("`reseating` stands", proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", "old-token"))

    def test_a_bad_poll_interval_is_refused_before_reseating_is_written(self):
        # ORCH_RESEAT_POLL was parsed after the write, so a typo left `reseating` standing behind a traceback.
        for value in ("abc", "", "0", "-1", "nan", "inf", "1e9"):
            with self.subTest(value=value):
                before = self.snapshot()
                if os.path.exists(self.log):
                    os.remove(self.log)
                proc = self.reseat("--no-background-tasks",
                                   env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1", ORCH_RESEAT_POLL=value))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertIn("ORCH_RESEAT_POLL", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertUntouched(before)

    def test_a_launch_that_hangs_is_a_failed_launch(self):
        # `superset agents create` had no timeout, so a hung launch held the old session forever.
        started = time.time()
        proc = self.reseat("--no-background-tasks", "--launch-timeout", "1", env=self.env(STUB_CREATE="hang"),
                           timeout=30)
        self.assertLess(time.time() - started, 20)
        self.assertEqual(proc.returncode, EXIT_LAUNCH, proc.stderr)
        self.assertIn("timed out", proc.stderr)
        self.assertIn("`reseating` stands", proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", "old-token"))
        self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"]])

    def test_a_timeout_that_is_not_positive_or_is_too_large_is_bad_input(self):
        # Too large: subprocess raises OverflowError after `reseating` is written, so it is refused up front.
        for flag in ("--launch-timeout", "--banner-timeout", "--online-timeout"):
            for value in ("0", "-5", "99999999999"):
                with self.subTest(flag=flag, value=value):
                    before = self.snapshot()
                    proc = self.reseat("--no-background-tasks", flag, value, env=self.env(STUB_BANNER="1"))
                    self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertUntouched(before)

    def test_a_long_poll_interval_does_not_outlive_the_online_timeout(self):
        # A day-long poll must not sleep past the deadline: the failed read-back reports at the timeout.
        started = time.time()
        proc = self.reseat("--no-background-tasks", "--online-timeout", "2",
                           env=self.env(STUB_BANNER="1", ORCH_RESEAT_POLL="86400"), timeout=30)
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertLess(time.time() - started, 20)

    def test_bound_comes_from_the_flag_then_the_option_then_the_manifest(self):
        with open(MANIFEST) as fh:
            default = json.load(fh)["userConfig"]["reseat_bound_minutes"]["default"]
        self.assertEqual(default, 20)
        cases = ((["--bound-minutes", "7"], {}, "7"),
                 ([], {"CLAUDE_PLUGIN_OPTION_RESEAT_BOUND_MINUTES": "9"}, "9"),
                 ([], {"CLAUDE_PLUGIN_OPTION_RESEAT_BOUND_MINUTES": "junk"}, "20"),
                 ([], {}, "20"))
        for flags, extra, want in cases:
            with self.subTest(flags=flags, extra=extra):
                self.inbox("address", "set", "--token", "old-token-%s" % want, "--epoch",
                           self.addr()["epoch"], "--state", "online", "--name", "orch-old")
                env = self.env(STUB_SUCCESSOR="1", STUB_BANNER="1", **extra)
                proc = self.reseat("--no-background-tasks", "--token", "old-token-%s" % want, *flags, env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                with open(self.seen) as fh:
                    self.assertIn("bound_minutes: %s" % want, fh.read())


class BudgetTests(ReseatCase):
    """The default timeouts fit a 600 s shell call: launch + banner + 30 + online may not exceed 570."""

    def bare(self, *extra, env=None):
        """A run with the shipped timeouts (no overrides)."""
        return self.reseat("--dir", self.records, "--workspace", "ws-1", "--agent", "claude", "--model",
                           "claude-test-model-1", "--prompt-file", self.continuation, "--token", "old-token",
                           "--terminal", "term-old", *extra, base=False, env=env)

    def test_the_defaults_sit_exactly_at_the_cap_and_pass(self):
        before = self.snapshot()
        proc = self.bare("--no-background-tasks", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertUntouched(before)

    def test_the_default_online_timeout_is_300(self):
        proc = subprocess.run([sys.executable, RESEAT, "--help"], capture_output=True, text=True)
        self.assertIn("(default 300)", proc.stdout.replace("\n", " ").replace("  ", " "))
        self.assertNotIn("default 480", proc.stdout.replace("\n", " "))

    def test_one_second_over_the_cap_is_refused_with_nothing_written_dry_run_included(self):
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra):
                before = self.snapshot()
                proc = self.bare("--no-background-tasks", "--online-timeout", "301", *extra,
                                 env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertIn("571", proc.stderr)
                self.assertIn("570", proc.stderr)
                self.assertIn("launch 120 + banner 120 + 30 + online 301", proc.stderr)
                self.assertUntouched(before)

    def test_each_timeout_counts_toward_the_cap(self):
        for flags in (("--launch-timeout", "121"), ("--banner-timeout", "121")):
            with self.subTest(flags=flags):
                before = self.snapshot()
                proc = self.bare("--no-background-tasks", *flags, env=self.env(STUB_BANNER="1"))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertUntouched(before)
        proc = self.bare("--no-background-tasks", "--launch-timeout", "100", "--banner-timeout", "100",
                         "--online-timeout", "340", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)  # 100 + 100 + 30 + 340 = 570

    def test_a_bad_call_timeout_is_bad_input(self):
        for value in ("0", "-1", "soon", "999999"):
            with self.subTest(value=value):
                before = self.snapshot()
                proc = self.reseat("--no-background-tasks", env=self.env(ORCH_RESEAT_CALL_TIMEOUT=value))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertUntouched(before)


class CallTimeoutTests(ReseatCase):
    """The gate's and the poll's own calls are bounded. A fake `orch-inbox` stands in front of the real one and hangs
    on chosen calls (`HANG` names them), optionally after doing the work (`HANG_AFTER_WORK`)."""

    FAKE = textwrap.dedent(r'''
        #!/usr/bin/env python3
        import os, subprocess, sys, time
        args = sys.argv[1:]
        real = [sys.executable, os.environ["REAL_INBOX"]] + args
        kind = None
        if args[:2] == ["address", "set"]:
            kind = "set"
        elif args[:2] == ["address", "get"]:
            kind = "get-token" if "--token" in args else "poll"
        hang = [] if os.environ.get("FAKE_PASS") else os.environ.get("HANG", "").split(",")
        if kind in hang:
            counter = os.path.join(os.environ["STUB_DIR"], "hang-" + kind)
            n = int(open(counter).read()) if os.path.exists(counter) else 0
            open(counter, "w").write(str(n + 1))
            if kind == "set" and os.environ.get("HANG_STEAL") == "1":  # another session takes the address first
                subprocess.run([sys.executable, os.environ["REAL_INBOX"], "address", "set", "--dir", args[args.index("--dir") + 1],
                                "--token", "newer-token", "--epoch", args[args.index("--epoch") + 1], "--state", "online",
                                "--name", "orch-newer"], env=dict(os.environ, FAKE_PASS="1"))
            skip = kind == "get-token" and os.environ.get("HANG_ONLY_AFTER_SET") == "1" and not os.path.exists(
                os.path.join(os.environ["STUB_DIR"], "hang-set"))
            if n < int(os.environ.get("HANG_TIMES", "99")) and not skip:
                if kind == "set" and os.environ.get("HANG_AFTER_WORK") == "1":
                    subprocess.run(real)
                time.sleep(60)
        sys.exit(subprocess.run(real).returncode)
    ''').lstrip()

    def setUp(self):
        ReseatCase.setUp(self)
        fake = os.path.join(self.stubdir, "orch-inbox")
        with open(fake, "w") as fh:
            fh.write(self.FAKE.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(fake, 0o755)

    def run_hung(self, hang, flags=(), **extra):
        env = self.env(STUB_SUCCESSOR="1", STUB_BANNER="1", HANG=hang, REAL_INBOX=os.path.join(CORE_BIN, "orch-inbox"),
                       STUB_DIR=self.stubdir, ORCH_RESEAT_CALL_TIMEOUT="6", **extra)
        started = time.time()
        proc = self.reseat("--no-background-tasks", *flags, env=env, timeout=60)
        self.assertLess(time.time() - started, 55)
        return proc

    def test_a_hung_gate_read_refuses_with_nothing_written(self):
        before = self.snapshot()
        proc = self.run_hung("get-token")
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("timed out", proc.stderr)
        with open(self.address) as fh:
            self.assertEqual(fh.read(), before)

    def test_a_hung_lint_refuses_with_nothing_written(self):
        fake = os.path.join(self.stubdir, "orch-continuation-lint")
        with open(fake, "w") as fh:
            fh.write("#!%s\nimport time\ntime.sleep(60)\n" % sys.executable)
        os.chmod(fake, 0o755)
        before = self.snapshot()
        proc = self.run_hung("none")
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("timed out", proc.stderr)
        with open(self.address) as fh:
            self.assertEqual(fh.read(), before)

    def test_a_timed_out_reseating_write_that_landed_continues(self):
        """The child took the lock and wrote before it was killed: the read-back says `reseating` held by this token,
        so the run carries on to the launch and the hand-over."""
        proc = self.run_hung("set", HANG_AFTER_WORK="1", HANG_TIMES="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("handed over", proc.stdout)
        self.assertEqual([c[:2] for c in self.calls()][0], ["agents", "create"])

    def test_a_timed_out_reseating_write_that_did_not_land_is_refused(self):
        """Nothing was written: the read-back says `online`, so it is exit 3 and nothing was launched."""
        proc = self.run_hung("set", HANG_TIMES="1")
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("still says online with your token", proc.stderr)
        self.assertEqual(self.addr()["state"], "online")
        self.assertEqual(self.calls(), [])

    def test_a_timed_out_write_after_another_session_took_the_address_is_not_nothing_written(self):
        """The read-back says `online` but NOT with this token: a newer holder owns the address, so this session must
        not be told it is still online (exit 4, nothing launched), unlike the `online` with this token case (exit 3)."""
        proc = self.run_hung("set", HANG_STEAL="1", HANG_TIMES="1")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("another session now holds the address", proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_timed_out_write_whose_read_back_also_fails_is_not_claimed_either_way(self):
        """The gate's read passes, the write hangs, and the read-back hangs too: whether `reseating` landed is unknown,
        so the exit is 4 (do not act as online), not 3 (`nothing was written`)."""
        proc = self.run_hung("set,get-token", HANG_ONLY_AFTER_SET="1")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("whether it landed is unknown", proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_timed_out_poll_read_is_one_failed_poll_not_a_stop(self):
        proc = self.run_hung("poll", flags=("--online-timeout", "30"), HANG_TIMES="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("handed over", proc.stdout)


if __name__ == "__main__":
    unittest.main()
