"""Tests for `orch-pr-watch --watch --until green --expect <name>`: a named check that never ran is reported as
missing, one a `src=runs` read cannot see is reported as unseen, and neither is ever a silent GREEN."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

from orchlib import prwatch
import prwatchfix as fx
from test_pr_watch import CliCase
from test_pr_watch_green import Wait, facts_of
from test_pr_watch_lock import Base, lock_script, read as lock_read, rules
from test_pr_watch_runs import script as runs_script, read as runs_read
from prwatchfix import check_run, core, core_lite, status_ctx

SCAN = "Analyze (python)"


def wait(*expect, **cfg):
    return Wait(expect=expect, **cfg)


def ends(w, facts, times=(0, 60, 359, 360)):
    return [w.read(t, facts) for t in times]


class Rollup(unittest.TestCase):
    def test_reported_passed_skipped_or_neutral_is_satisfied(self):
        for conclusion in ("SUCCESS", "SKIPPED", "NEUTRAL"):
            end = ends(wait(SCAN), facts_of(check_run(SCAN, conclusion=conclusion)), (0, 60))[-1]
            self.assertEqual(end[0], "GREEN", conclusion)

    def test_a_status_context_satisfies(self):
        self.assertEqual(ends(wait("ci/x"), facts_of(status_ctx("ci/x")), (0, 60))[-1][0], "GREEN")

    def test_pending_and_red_follow_todays_rules(self):
        pending = facts_of(check_run(SCAN, status="IN_PROGRESS", conclusion=None))
        self.assertEqual(ends(wait(SCAN), pending, (0, 60, 999)), [None, None, None])
        red = facts_of(check_run(SCAN, conclusion="FAILURE"))
        self.assertEqual(ends(wait(SCAN), red, (0, 60))[-1][0], "CHECK")

    def test_absent_waits_settle_and_hold_then_times_out_naming_it(self):
        _a, settled, held, end = ends(wait(SCAN), facts_of(check_run("unit")))
        self.assertEqual((settled, held), (None, None))
        self.assertEqual(end, ("TIMEOUT", "missing: Analyze_(python)"))

    def test_a_substring_of_a_name_does_not_satisfy(self):
        end = ends(wait("build"), facts_of(check_run("build (3.9)")))[-1]
        self.assertEqual(end, ("TIMEOUT", "missing: build"))

    def test_the_clock_restarts_when_the_set_changes(self):
        w = wait(SCAN)
        ends(w, facts_of(check_run("unit")), (0, 60))
        more = facts_of(check_run("unit"), check_run("lint"))
        self.assertIsNone(w.read(200, more))
        self.assertIsNone(w.read(260, more))
        self.assertIsNone(w.read(559, more))
        self.assertEqual(w.read(560, more)[0], "TIMEOUT")

    def test_it_is_reported_before_min_checks_is_met(self):
        end = ends(wait(SCAN, min_checks=3), facts_of(check_run("unit")))[-1]
        self.assertEqual(end, ("TIMEOUT", "missing: Analyze_(python)"))

    def test_a_deadline_names_it(self):
        # `missing:` is what a seat reads as final, so a deadline, which may come before the check starts, never uses it
        for facts, got in ((facts_of(check_run("unit")), "not seen: Analyze_(python)"),
                           (facts_of(), "no check context yet (2 reads); not seen: Analyze_(python)"),
                           (facts_of(check_run("unit", status="IN_PROGRESS", conclusion=None)),
                            "not seen: Analyze_(python); pending: unit")):
            w = wait(SCAN)
            w.read(0, facts)
            self.assertEqual(prwatch.timeout_detail("green", facts, w.st, fx.HEAD, 2, expect=(SCAN,)), got)


class WithRules(Base):
    def test_a_base_with_no_rules_still_reports_it(self):
        s = lock_script(rule_pages=[[]])
        facts, _h = lock_read(s)
        self.assertEqual(ends(wait(SCAN), facts)[-1], ("TIMEOUT", "missing: Analyze_(python)"))

    def test_it_is_named_with_a_missing_required_check_under_a_lock(self):
        facts, _h = lock_read(lock_script(rule_pages=rules("unit", "leak")))
        self.assertEqual(ends(wait(SCAN), facts)[-1], ("TIMEOUT", "missing: Analyze_(python),leak"))


class Runs(Base):
    def facts(self, count=2, state="SUCCESS", **kw):
        return runs_read(runs_script(lite=[core_lite(count, state)], **kw))[0]

    def test_a_job_that_is_seen_is_satisfied(self):
        self.assertEqual(ends(wait("unit"), self.facts(), (0, 60))[-1][0], "GREEN")

    def test_absent_with_nothing_invisible_is_missing(self):
        end = ends(wait(SCAN), self.facts())[-1]
        self.assertEqual(end, ("TIMEOUT", "missing: Analyze_(python)"))

    def test_absent_with_something_invisible_is_unseen_and_the_green_names_it(self):
        _a, held, end = ends(wait("CodeQL"), self.facts(count=3), (0, 60, 120))
        self.assertIsNone(held)
        self.assertEqual(end[0], "GREEN")
        self.assertIn("vouched-by=rollup", end[1])
        self.assertIn(" expect-unseen=CodeQL", end[1])
        self.assertNotIn("missing", end[1])

    def test_unseen_and_unvouched_names_it(self):
        end = ends(wait("CodeQL"), self.facts(count=3, state="FAILURE"), (0, 60, 360))[-1]
        self.assertEqual(end[0], "TIMEOUT")
        self.assertIn("expect-unseen=CodeQL", end[1])
        self.assertNotIn("missing", end[1])

    def test_an_unknown_count_is_unseen_not_missing(self):
        facts = self.facts()
        facts["checks"] = dict(facts["checks"], invisible="?")
        end = ends(wait("CodeQL"), facts, (0, 60, 120))[-1]
        self.assertEqual(end[0], "GREEN")
        self.assertIn(" expect-unseen=CodeQL", end[1])


class Cli(CliCase):
    def green(self, script, *args, **env):
        self.set_script(script)
        return self.one("--watch", "--until", "green", "--interval", "0", *args, ORCH_PR_WATCH_TEST_SETTLE="0",
                        **env)

    def test_the_command_reads_the_lock(self):
        code, out, err = self.green(lock_script())
        self.assertEqual(code, 17, out + err)
        self.assertIn(" (an update rule on main blocks every PR) at=", out.splitlines()[-1])

    def test_the_command_hands_expected_names_to_the_deadline_line(self):
        code, out, err = self.green(lock_script(), "--expect", SCAN, ORCH_PR_WATCH_TEST_MAX_READS="2")
        self.assertEqual(code, 20, out + err)
        self.assertIn(" TIMEOUT not seen: Analyze_(python) at=", out.splitlines()[-1])

    def bad(self, *args):
        code, out, err = self.one(*args)
        self.assertEqual((code, out), (2, ""), args)
        self.assertEqual(len(err.strip().splitlines()), 1, err)

    def test_bad_input_is_usage(self):
        self.bad("--expect", "unit")
        self.bad("--watch", "--until", "review", "--expect", "unit")
        for name in ("", "  ", "a\nb", "a\x1bb", "a\x7fb"):
            self.bad("--watch", "--until", "green", "--expect", name)

    def test_repeated_names_end_the_wait_naming_the_absent_one(self):
        self.set_script(dict(fx.default_script(), core=[core(contexts=[check_run("unit")])]))
        code, out, err = self.one("--watch", "--until", "green", "--expect", "unit", "--expect", SCAN, "--interval", "0",
                                  ORCH_PR_WATCH_TEST_SETTLE="0", ORCH_PR_WATCH_TEST_BLOCKED_HOLD="0")
        self.assertEqual(code, 20, out + err)
        self.assertIn(" TIMEOUT missing: Analyze_(python) at=", out.splitlines()[-1])
        self.assertFalse([c for c in self.calls() if "Analyze" in c])  # never passed to gh


if __name__ == "__main__":
    unittest.main()
