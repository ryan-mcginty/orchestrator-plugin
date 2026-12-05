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
from test_pr_watch_green import CFG, Wait, facts_of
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
        self.assertIn("checks=required total=6 passing=6 pending=0 failing=0 red=- all-total=9 all-pending=0 all-failing=0",
                      out)


if __name__ == "__main__":
    unittest.main()
