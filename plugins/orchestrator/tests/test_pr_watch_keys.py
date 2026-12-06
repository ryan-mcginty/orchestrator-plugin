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
from prwatchfix import check_run, core
from test_pr_watch_green import checks, facts_of
from test_pr_watch import NOW, Scratch, WatchCase

KEY_A = ["run", "github-actions", "id:1", "pull_request", "build"]
KEY_B = ["run", "github-actions", "id:2", "pull_request", "build"]


def build_a(conclusion, **kw):
    return check_run("build", workflow="CI", workflow_id=1, conclusion=conclusion, **kw)


def build_b(conclusion, **kw):
    return check_run("build", workflow="Release", workflow_id=2, conclusion=conclusion, **kw)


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


if __name__ == "__main__":
    unittest.main()
