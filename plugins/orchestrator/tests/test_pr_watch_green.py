"""Tests for the CI wait (`orch-pr-watch --watch --until green`): the dedupe of superseded runs, the all-context
fields, the head pin of the rollup read, `watch_end`, the retry wait and the check-in flag.
Node shapes follow the live read of 2026-12-05 (see prwatchfix.check_run); the BLOCKED, settle and queue behaviours
are synthetic."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import prwatch
import prwatchfix as fx
from prwatchfix import Handler, core, check_run, status_ctx


def checks(*contexts):
    c = Handler({"core": [core(contexts=list(contexts))]})
    return prwatch.read_core(fx.REPO, 1, c)["checks"]


class DedupeTests(unittest.TestCase):
    def test_cancelled_older_success_newer_is_not_red(self):
        k = checks(check_run("pr-meta", conclusion="CANCELLED", started="2026-12-01T00:00:35Z", workflow="PR meta"),
                   check_run("pr-meta", conclusion="SUCCESS", started="2026-12-01T00:00:41Z", workflow="PR meta"))
        self.assertEqual((k["failing"], k["passing"], k["total"], k["red"]), (0, 1, 1, []))

    def test_success_older_failure_newer_is_red(self):
        k = checks(check_run("a", conclusion="SUCCESS", started="2026-12-01T00:00:01Z"),
                   check_run("a", conclusion="FAILURE", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["failing"], k["red"]), (1, ["a"]))

    def test_order_in_the_list_does_not_matter(self):
        k = checks(check_run("a", conclusion="SUCCESS", started="2026-12-01T00:00:02Z"),
                   check_run("a", conclusion="CANCELLED", started="2026-12-01T00:00:01Z"))
        self.assertEqual(k["failing"], 0)

    def test_queued_null_start_is_newest(self):
        k = checks(check_run("a", conclusion="SUCCESS", started="2026-12-01T00:00:01Z"),
                   check_run("a", status="QUEUED", conclusion=None, started=None))
        self.assertEqual((k["pending"], k["passing"]), (1, 0))

    def test_settled_null_start_is_oldest(self):  # ruling N12: a run cancelled before it started
        k = checks(check_run("a", conclusion="CANCELLED", started=None),
                   check_run("a", conclusion="SUCCESS", started="2026-12-01T00:00:01Z"))
        self.assertEqual((k["failing"], k["passing"]), (0, 1))

    def test_same_name_in_two_workflows_is_two_checks(self):
        k = checks(check_run("build", workflow="CI"), check_run("build", workflow="Release"))
        self.assertEqual(k["total"], 2)

    def test_same_name_two_events_is_two_checks(self):
        k = checks(check_run("build", event="pull_request"), check_run("build", event="push"))
        self.assertEqual(k["total"], 2)

    def test_check_without_workflow_run(self):
        k = checks(check_run("app", workflow=None, conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("app", workflow=None, conclusion="SUCCESS", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (1, 0))

    def test_status_context_newest_wins(self):
        k = checks(status_ctx("ci/x", "FAILURE", created="2026-12-01T00:00:01Z"),
                   status_ctx("ci/x", "SUCCESS", created="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (1, 0))

    def test_tie_keeps_the_later_node(self):
        k = checks(check_run("a", conclusion="FAILURE"), check_run("a", conclusion="SUCCESS"))
        self.assertEqual(k["failing"], 0)

    def test_survivors_keep_list_order(self):
        k = checks(check_run("z", conclusion="FAILURE"), check_run("a", conclusion="FAILURE"))
        self.assertEqual(k["red"], ["z", "a"])

    def test_missing_new_field_is_a_parse_fail(self):
        node = check_run("a")
        del node["startedAt"]
        with self.assertRaises(prwatch.ParseFail):
            checks(node)


class AllFieldsTests(unittest.TestCase):
    def test_all_fields_cover_non_required(self):
        k = checks(check_run("req", required=True), check_run("adv", status="IN_PROGRESS", conclusion=None),
                   check_run("bad", conclusion="FAILURE"))
        self.assertEqual((k["kind"], k["total"], k["pending"], k["failing"]), ("required", 1, 0, 0))
        self.assertEqual((k["all_total"], k["all_passing"], k["all_pending"], k["all_failing"]), (3, 1, 1, 1))
        self.assertEqual(k["all_red"], ["bad"])
        self.assertEqual(k["all_pend"], ["adv"])
        self.assertEqual(k["all_names"], [("adv", "pend"), ("bad", "red"), ("req", "pass")])

    def test_required_red_listed_first(self):
        k = checks(check_run("adv", conclusion="FAILURE"), check_run("req", conclusion="FAILURE", required=True))
        self.assertEqual(k["all_red"], ["req", "adv"])

    def test_none_carries_every_key(self):
        k = checks()
        for key in ("all_total", "all_passing", "all_pending", "all_failing", "all_red", "all_pend", "all_names"):
            self.assertIn(key, k)
        self.assertEqual(k["all_total"], 0)


class HeadPinTests(unittest.TestCase):
    def test_rollup_of_another_commit_is_not_taken(self):
        c = core(contexts=[check_run("a")])
        c["data"]["repository"]["pullRequest"]["head"]["nodes"][0]["commit"]["oid"] = fx.OLD
        h = Handler({"core": [c, c]})
        with self.assertRaises(prwatch.GhFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertIn("not the PR head yet", cm.exception.detail)
        self.assertEqual(h.kinds().count("core"), 2)  # restarted once

    def test_rollup_of_the_head_is_taken(self):
        self.assertEqual(checks(check_run("a"))["total"], 1)


if __name__ == "__main__":
    unittest.main()
