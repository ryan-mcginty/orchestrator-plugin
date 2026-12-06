"""Tests for `orch-pr-watch`'s check identity beyond the dedupe key: the baseline holds the red checks' keys, and
same-named jobs of one workflow run read as one check, pending when any leg is pending, else red when any leg is red."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import prwatch, prwatchstate
import prwatchfix as fx
from prwatchfix import check_run, core, status_ctx
from test_pr_watch_green import CFG, Wait, checks, facts_of
from test_pr_watch import NOW, Scratch, WatchCase

KEY_A = ["run", "github-actions", "id:1", "pull_request", "build"]
KEY_B = ["run", "github-actions", "id:2", "pull_request", "build"]


def build_a(conclusion, **kw):
    return check_run("build", workflow="CI", workflow_id=1, conclusion=conclusion, **kw)


def build_b(conclusion, **kw):
    return check_run("build", workflow="Release", workflow_id=2, conclusion=conclusion, **kw)


def leg(conclusion, started, suite="S1", **kw):
    return check_run("test", conclusion=conclusion, started="2026-12-06T00:00:0%sZ" % started, suite=suite, **kw)


def queued(suite="S1"):
    return check_run("test", status="QUEUED", conclusion=None, started=None, suite=suite)


def running(started, suite="S1", **kw):
    return check_run("test", status="IN_PROGRESS", conclusion=None, started="2026-12-06T00:00:0%sZ" % started, suite=suite, **kw)


def counts(*contexts):
    k = checks(*contexts)
    return {n: k[n] for n in ("total", "passing", "pending", "failing")}


def baseline(red, red_keys="absent"):
    base = {"head": fx.HEAD, "armed_at": prwatchstate.iso(NOW), "review_ids": [], "last_comment_id": 0, "red": red}
    if red_keys != "absent":
        base["red_keys"] = red_keys
    return base


def triggers(base, *contexts):
    return prwatch.evaluate(facts_of(*contexts), fx.HEAD, base, NOW)["triggers"]


class BaselineKeyTests(unittest.TestCase):
    def test_checks_return_red_keys_aligned_with_red(self):
        k = checks(build_a("FAILURE"), build_b("FAILURE"), check_run("ok"))
        self.assertEqual(k["red"], ["build", "build"])
        self.assertEqual([list(x) for x in k["red_keys"]], [KEY_A, KEY_B])
        self.assertEqual(checks()["red_keys"], [])

    def test_keys_new_red_under_a_red_name_fires(self):
        got = triggers(baseline(["build"], [KEY_A]), build_a("FAILURE"), build_b("FAILURE"))
        self.assertIn(("CHECK", "new red: build"), got)

    def test_keys_both_acknowledged(self):
        got = triggers(baseline(["build", "build"], [KEY_A, KEY_B]), build_a("FAILURE"), build_b("FAILURE"))
        self.assertFalse([t for t in got if t[0] == "CHECK"])

    def test_keys_the_acknowledged_one_alone(self):
        got = triggers(baseline(["build"], [KEY_A]), build_a("FAILURE"), build_b("SUCCESS"))
        self.assertFalse([t for t in got if t[0] == "CHECK"])

    def test_legacy_no_false_fire(self):
        got = triggers(baseline(["build"]), build_a("FAILURE"), build_b("FAILURE"))
        self.assertFalse([t for t in got if t[0] == "CHECK"])

    def test_legacy_a_new_name_still_fires(self):
        got = triggers(baseline(["cov"]), check_run("cov", conclusion="FAILURE"), check_run("new", conclusion="FAILURE"))
        self.assertIn(("CHECK", "new red: new"), got)

    def test_green_at_arm_then_red_fires_by_key(self):
        self.assertIn(("CHECK", "new red: build"), triggers(baseline([], []), build_a("FAILURE")))

    def test_malformed_red_keys_read_by_name(self):
        for bad in ([5], [None], "abc"):
            with self.subTest(bad=bad):
                got = triggers(baseline(["build"], bad), build_a("FAILURE"))
                self.assertFalse([t for t in got if t[0] == "CHECK"])

    def test_null_red_keys_reads_by_name(self):
        got = triggers(baseline(["build"], None), build_a("FAILURE"))
        self.assertFalse([t for t in got if t[0] == "CHECK"])


class StoreKeyTests(Scratch):
    def store(self):
        return prwatchstate.Store(self.d("home"), None, fx.REPO, 5)

    def test_arm_writes_sorted_keys_beside_names(self):
        s = self.store()
        s.arm(fx.HEAD, [], 0, ["build", "build"], NOW, red_keys=[tuple(KEY_B), tuple(KEY_A)])
        base = s.load()["baseline"]
        self.assertEqual(base["red"], ["build", "build"])
        self.assertEqual(base["red_keys"], [KEY_A, KEY_B])

    def test_arm_without_keys_writes_none(self):
        s = self.store()
        s.arm(fx.HEAD, [], 0, ["build"], NOW)
        self.assertNotIn("red_keys", s.load()["baseline"])


class BaselineKeyCliTests(WatchCase):
    def test_arm_writes_keys_and_the_trigger_fires(self):
        a = core(contexts=[build_a("FAILURE")])
        b = core(contexts=[build_a("FAILURE"), build_b("FAILURE")])
        self.script_core(a, a, a)
        code, _, err = self.one("--arm")
        self.assertEqual((code, err), (0, ""))
        base = self.store().load()["baseline"]
        self.assertEqual(base["red"], ["build"])
        self.assertEqual(base["red_keys"], [KEY_A])
        self.script_core(b, b, b)
        code, out, _ = self.one()
        self.assertEqual(code, 0)
        self.assertIn("TRIGGER CHECK new red: build", out.splitlines())

    def test_an_old_state_file_neither_crashes_nor_fires(self):
        s = self.store()
        os.makedirs(os.path.dirname(s.path), exist_ok=True)
        old = {"pr": s.key, "baseline": baseline(["build"]), "readers": {}, "watch": None}
        with open(s.path, "w") as fh:
            json.dump(old, fh)
        b = core(contexts=[build_a("FAILURE"), build_b("FAILURE")])
        self.script_core(b, b, b, b, b)
        code, out, err = self.one()
        self.assertEqual((code, err), (0, ""))
        self.assertFalse([l for l in out.splitlines() if l.startswith("TRIGGER CHECK")])
        code, out, err = self.watch("--max-minutes", "0")
        self.assertEqual(code, 20)
        self.assertNotIn("TRIGGER CHECK", out)
        self.assertNotIn("Traceback", err)


class SiblingLegTests(unittest.TestCase):
    def test_failed_first_then_passing_is_red(self):
        k = checks(leg("FAILURE", 1), leg("SUCCESS", 2))
        self.assertEqual((k["total"], k["failing"], k["red"]), (1, 1, ["test"]))

    def test_passing_first_then_failed_is_red(self):
        self.assertEqual(counts(leg("SUCCESS", 1), leg("FAILURE", 2))["failing"], 1)

    def test_a_required_leg_makes_the_check_required(self):
        k = checks(leg("FAILURE", 1, required=True), leg("SUCCESS", 2), check_run("other", required=True))
        self.assertEqual((k["kind"], k["failing"], k["red"]), ("required", 1, ["test"]))

    def test_both_pass(self):
        self.assertEqual(counts(leg("SUCCESS", 1), leg("SUCCESS", 2)), {"total": 1, "passing": 1, "pending": 0, "failing": 0})

    def test_running_first_then_passing_is_pending(self):
        k = counts(running(1), leg("SUCCESS", 2))
        self.assertEqual((k["pending"], k["passing"]), (1, 0))

    def test_pending_beats_red_and_a_settled_sibling_reads_red(self):
        k = counts(leg("FAILURE", 1), running(2))
        self.assertEqual((k["pending"], k["failing"]), (1, 0))
        k = counts(leg("FAILURE", 1), leg("SUCCESS", 2))
        self.assertEqual((k["pending"], k["failing"]), (0, 1))

    def test_running_first_then_failed_is_pending(self):
        k = counts(running(1), leg("FAILURE", 2))
        self.assertEqual((k["pending"], k["failing"]), (1, 0))

    def test_failed_and_queued_leg_of_one_suite_is_pending(self):
        k = counts(leg("FAILURE", 1), queued())
        self.assertEqual((k["pending"], k["failing"]), (1, 0))

    def test_superseded_run_replaces_the_older_suite(self):
        k = counts(leg("FAILURE", 1), leg("SUCCESS", 2), leg("SUCCESS", 5, suite="S2"), leg("SUCCESS", 6, suite="S2"))
        self.assertEqual((k["failing"], k["passing"], k["total"]), (0, 1, 1))

    def test_superseded_run_queued_is_pending(self):
        k = counts(leg("FAILURE", 1), leg("FAILURE", 2), queued(suite="S2"))
        self.assertEqual((k["pending"], k["failing"]), (1, 0))

    def test_listing_order_does_not_matter(self):
        a = [leg("FAILURE", 1), leg("SUCCESS", 2), leg("SUCCESS", 5, suite="S2"), leg("SUCCESS", 6, suite="S2")]
        self.assertEqual(counts(*a), counts(*reversed(a)))
        b = [leg("FAILURE", 1), leg("SUCCESS", 2)]
        self.assertEqual(counts(*b), counts(*reversed(b)))

    def test_required_red_trigger(self):
        got = triggers(None, leg("FAILURE", 1, required=True), leg("SUCCESS", 2, required=True))
        self.assertIn(("CHECK", "required red: test"), got)

    def test_ci_wait_does_not_end_green_on_a_red_leg(self):
        facts, wait = facts_of(leg("FAILURE", 1), leg("SUCCESS", 2)), Wait()
        self.assertIsNone(wait.read(0, facts))
        self.assertEqual(wait.read(60, facts)[0], "CHECK")

    def test_a_non_actions_app_keeps_the_newest(self):
        k = counts(check_run("lint", workflow=None, app="app-a", conclusion="FAILURE", started="2026-12-06T00:00:01Z", suite="S9"),
                   check_run("lint", workflow=None, app="app-a", conclusion="SUCCESS", started="2026-12-06T00:00:02Z", suite="S9"))
        self.assertEqual(k["failing"], 0)

    def test_status_contexts_keep_the_newest(self):
        k = counts(status_ctx("ci/x", "FAILURE", created="2026-12-06T00:00:01Z"),
                   status_ctx("ci/x", "SUCCESS", created="2026-12-06T00:00:02Z"))
        self.assertEqual(k["failing"], 0)

    def test_context_shape_carries_the_suite(self):
        node = leg("SUCCESS", 1, suite="S1")
        self.assertEqual(prwatch._context(node, "n")["suite"], "S1")
        self.assertIsNone(prwatch._context(check_run("x", workflow=None), "n")["suite"])
        self.assertIsNone(prwatch._context(status_ctx(), "n")["suite"])

    def test_siblings_share_one_baseline_key(self):
        self.assertEqual(len(checks(leg("FAILURE", 1), leg("FAILURE", 2))["red_keys"]), 1)

    def test_siblings_of_an_acknowledged_key_do_not_fire(self):
        key = checks(leg("FAILURE", 1))["red_keys"][0]
        got = triggers(baseline(["test"], [list(key)]), leg("FAILURE", 1), leg("FAILURE", 2))
        self.assertFalse([t for t in got if t[0] == "CHECK"])


if __name__ == "__main__":
    unittest.main()
