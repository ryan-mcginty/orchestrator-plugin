"""Tests for cancelled check runs in `orch-pr-watch`: a superseded run, a cancelled run whose successor is pending or
not yet listed, and the check key."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import prwatch
import prwatchfix as fx
from prwatchfix import check_run
from test_pr_watch_green import CFG, Wait, checks, facts_of
from test_pr_watch import WatchCase


def has_check_trigger(facts):
    return any(name == "CHECK" for name, _ in prwatch.evaluate(facts, fx.HEAD, None, 0)["triggers"])


class SupersededRunTests(unittest.TestCase):
    def test_superseded_cancelled_runs_are_not_red(self):
        k = facts_of(*fx.superseded_pr_meta())["checks"]
        self.assertEqual((k["kind"], k["total"], k["passing"], k["failing"], k["red"], k["all_total"], k["all_failing"]),
                         ("required", 6, 6, 0, [], 9, 0))

    def test_post_readiness_trigger_ignores_superseded_runs(self):
        facts = facts_of(*fx.superseded_pr_meta())
        ev = prwatch.evaluate(facts, fx.HEAD, None, 0)
        self.assertFalse(has_check_trigger(facts))
        self.assertIsNone(prwatch.watch_end("any", facts, ev, fx.HEAD, prwatch.new_wait_state(), 0, CFG))

    def test_ci_wait_ends_green_on_the_superseded_set(self):
        facts, wait = facts_of(*fx.superseded_pr_meta()), Wait()
        wait.read(0, facts)
        end = wait.read(60, facts)
        self.assertEqual(end[0], "GREEN")
        self.assertIn("all-total=9 all-passing=9", end[1])

    def test_listing_order_does_not_matter(self):
        k = facts_of(*reversed(fx.superseded_pr_meta()))["checks"]
        self.assertEqual((k["total"], k["failing"], k["red"], k["all_total"]), (6, 0, [], 9))

    def test_cancelled_then_queued_successor_is_pending(self):
        ctxs = [check_run("pr-meta", conclusion="CANCELLED", started="2026-12-05T04:33:06Z", required=True),
                check_run("pr-meta", status="QUEUED", conclusion=None, started=None, required=True)]
        facts = facts_of(*ctxs)
        self.assertEqual((facts["checks"]["pending"], facts["checks"]["failing"]), (1, 0))
        self.assertFalse(has_check_trigger(facts))

    def test_cancelled_then_running_successor_is_pending(self):
        ctxs = [check_run("pr-meta", conclusion="CANCELLED", started="2026-12-05T04:33:06Z", required=True),
                check_run("pr-meta", status="IN_PROGRESS", conclusion=None, started="2026-12-05T04:33:10Z", required=True)]
        facts = facts_of(*ctxs)
        self.assertEqual((facts["checks"]["pending"], facts["checks"]["failing"]), (1, 0))
        self.assertFalse(has_check_trigger(facts))

    def test_cancelled_with_no_later_run_is_red(self):
        facts = facts_of(check_run("pr-meta", conclusion="CANCELLED", started="2026-12-05T04:33:06Z", required=True))
        self.assertEqual((facts["checks"]["failing"], facts["checks"]["red"]), (1, ["pr-meta"]))
        triggers = prwatch.evaluate(facts, fx.HEAD, None, 0)["triggers"]
        self.assertIn(("CHECK", "required red: pr-meta"), triggers)


class SupersededWatchTests(WatchCase):
    def test_watch_does_not_trigger_on_superseded_runs(self):
        self.armed()
        self.script_core(fx.core(contexts=fx.superseded_pr_meta()))
        rc, out, err = self.watch("--max-minutes", "0")
        self.assertEqual(rc, 20, out + err)
        self.assertFalse([l for l in out.splitlines() if l.startswith("TRIGGER CHECK")])
        self.assertIn("checks=required src=rollup unseen=0 total=6 passing=6 pending=0 failing=0 red=- all-total=9 all-pending=0 all-failing=0",
                      out)


class CheckKeyTests(unittest.TestCase):
    def test_two_workflow_files_sharing_a_name_stay_two_checks(self):
        k = checks(check_run("build", workflow="CI", workflow_id=1, conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("build", workflow="CI", workflow_id=2, conclusion="SUCCESS", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"], k["red"]), (2, 1, ["build"]))

    def test_two_apps_sharing_a_check_name_stay_two_checks(self):
        k = checks(check_run("lint", workflow=None, app="app-a", conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("lint", workflow=None, app="app-b", conclusion="SUCCESS", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (2, 1))

    def test_one_app_re_run_still_collapses(self):
        k = checks(check_run("lint", workflow=None, app="app-a", conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("lint", workflow=None, app="app-a", conclusion="SUCCESS", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (1, 0))

    def test_null_app_keys_as_dash(self):
        k = checks(check_run("x", workflow=None, no_app=True, conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("x", workflow=None, no_app=True, conclusion="SUCCESS", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (1, 0))

    def test_key_shape(self):
        node = check_run("pr-meta", workflow="PR meta", workflow_id=4242)
        self.assertEqual(prwatch._context(node, "x")["key"], ("run", "github-actions", "id:4242", "pull_request", "pr-meta"))

    def test_null_workflow_id_keys_by_name(self):
        node = check_run("build", workflow="CI", no_id=True)
        self.assertEqual(prwatch._context(node, "x")["key"], ("run", "github-actions", "name:CI", "pull_request", "build"))
        k = checks(check_run("build", workflow="CI", no_id=True, conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("build", workflow="Release", no_id=True, conclusion="SUCCESS", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (2, 1))
        k = checks(check_run("build", workflow="CI", no_id=True, conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("build", workflow="CI", no_id=True, conclusion="SUCCESS", started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (1, 0))

    def test_actions_check_and_app_check_of_one_name_stay_two(self):
        k = checks(check_run("build", workflow="CI", conclusion="FAILURE", started="2026-12-01T00:00:01Z"),
                   check_run("build", workflow=None, app="github-actions", conclusion="SUCCESS",
                             started="2026-12-01T00:00:02Z"))
        self.assertEqual((k["total"], k["failing"]), (2, 1))

    def test_a_null_workflow_in_a_run_is_a_parse_fail(self):
        node = check_run("x")
        node["checkSuite"]["workflowRun"]["workflow"] = None
        with self.assertRaises(prwatch.ParseFail):
            checks(node)

    def test_an_absent_queried_key_is_a_parse_fail(self):
        cuts = [("checkSuite",), ("checkSuite", "id"), ("checkSuite", "app"), ("checkSuite", "app", "slug"), ("checkSuite", "workflowRun"),
                ("checkSuite", "workflowRun", "event"), ("checkSuite", "workflowRun", "workflow"),
                ("checkSuite", "workflowRun", "workflow", "databaseId"), ("checkSuite", "workflowRun", "workflow", "name")]
        for cut in cuts:
            node = check_run("x")
            parent = node
            for part in cut[:-1]:
                parent = parent[part]
            del parent[cut[-1]]
            with self.subTest(cut=".".join(cut)), self.assertRaises(prwatch.ParseFail):
                checks(node)

    def test_a_null_check_suite_is_a_parse_fail(self):
        node = check_run("x")
        node["checkSuite"] = None
        with self.assertRaises(prwatch.ParseFail):
            checks(node)


class QueryPinTests(unittest.TestCase):
    """No fake `gh` validates a query, so a brace moved one token passes every other test and breaks every read after
    release. These pin the shared node text, that every query splices it in, and the balance of each whole query."""

    FRAGMENT = "checkSuite{id app{slug} workflowRun{event workflow{databaseId name}}} isRequired(pullRequestNumber:$n)}"

    def test_node_text_is_the_expected_fragment(self):
        self.assertIn(self.FRAGMENT, prwatch._NODE)

    def test_every_query_carries_the_node_and_balances(self):
        for name in ("CORE_QUERY", "CORE_QUERY_NO_QUEUE", "CONTEXTS_QUERY"):
            query = getattr(prwatch, name)
            with self.subTest(query=name):
                self.assertIn(prwatch._NODE, query)
                for open_, close in ("{}", "[]", "()"):
                    self.assertEqual(query.count(open_), query.count(close))


if __name__ == "__main__":
    unittest.main()
