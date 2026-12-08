"""Tests for `orch-pr-watch`'s BASE trigger: the baseline holds the base tip, and a different non-null tip since the
arm fires BASE (a PR that only fell behind: no conflict, no required up-to-date rule, so no other trigger sees it)."""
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
from test_pr_watch_green import Wait, facts_of
from test_pr_watch import NOW, Scratch, WatchCase, baseline as plain_baseline, facts, names

MOVED = "e" * 40


def based(**kw):
    return dict(plain_baseline(), base_tip=kw.pop("tip", fx.BASE), **kw)


def moved(**kw):
    return core(baseRefOid=MOVED, baseRef={"target": {"oid": MOVED}}, **kw)


def ev(f, bl):
    return prwatch.evaluate(f, fx.HEAD, bl, NOW)


class EvaluateBaseTests(unittest.TestCase):
    def test_fires_on_a_moved_tip_with_old_and_new_short_shas(self):
        out = ev(facts(moved()), based())
        self.assertEqual(names(out), ["BASE"])
        self.assertEqual(out["triggers"][0][1], "base %s -> %s" % (fx.BASE[:7], MOVED[:7]))
        self.assertEqual(out["since"], ["BASE"])
        self.assertIn("base %s -> %s" % (fx.BASE[:7], MOVED[:7]), out["since_detail"])

    def test_same_tip_is_quiet(self):
        self.assertEqual(names(ev(facts(core()), based())), [])

    def test_null_current_tip_never_fires(self):
        self.assertEqual(names(ev(facts(core(baseRef=None)), based())), [])

    def test_baseline_without_a_tip_never_fires(self):  # armed by an older plugin
        self.assertEqual(names(ev(facts(moved()), plain_baseline())), [])
        self.assertEqual(names(ev(facts(moved()), dict(plain_baseline(), base_tip=None))), [])

    def test_non_string_stored_tip_reads_as_absent(self):
        for junk in (7, ["x"], {"a": 1}):
            self.assertEqual(names(ev(facts(moved()), dict(plain_baseline(), base_tip=junk))), [])

    def test_no_baseline_and_other_head_baseline_never_fire(self):
        self.assertEqual(names(ev(facts(moved()), None)), [])
        self.assertEqual(names(ev(facts(moved()), based(head="d" * 40))), [])

    def test_mergestatestatus_behind_alone_is_not_the_signal(self):
        self.assertEqual(names(ev(facts(core(mergeStateStatus="BEHIND")), based())), [])

    def test_order_is_weaker_than_every_other_trigger(self):
        f = facts(moved(state="OPEN", mergeable="CONFLICTING", mergeStateStatus="DIRTY", reviewDecision="CHANGES_REQUESTED",
                        contexts=[check_run("r", conclusion="FAILURE", required=True)],
                        mergeQueueEntry={"state": "UNMERGEABLE"}))
        out = prwatch.evaluate(f, "d" * 7, based(), NOW)
        self.assertEqual(names(out), ["HEAD", "CONFLICT", "CHECK", "REVIEW", "EJECTED", "BASE"])
        self.assertEqual(prwatch.TRIGGER_ORDER[-1], "BASE")

    def test_green_wait_does_not_end_on_a_moved_base(self):
        w = Wait()
        f = facts_of(check_run("a"), check_run("b"))
        self.assertIsNone(w.read(0, f))
        end = w.read(60, f)
        self.assertEqual(end[0], "GREEN")
        f2 = facts(moved(contexts=[check_run("a"), check_run("b")]))
        w2 = Wait()
        self.assertIsNone(prwatch.watch_end("green", f2, ev(f2, based()), fx.HEAD, w2.st, 0, w2.cfg))
        end = prwatch.watch_end("green", f2, ev(f2, based()), fx.HEAD, w2.st, 60, w2.cfg)
        self.assertEqual(end[0], "GREEN")

    def test_review_wait_does_not_end_on_a_moved_base(self):
        f = facts(moved())
        end = prwatch.watch_end("review", f, ev(f, based()), fx.HEAD, {}, 0, {})
        self.assertNotEqual(end and end[0], "BASE")


class StoreBaseTests(Scratch):
    def store(self):
        return prwatchstate.Store(self.d("home"), None, fx.REPO, 5)

    def test_arm_stores_the_tip(self):
        s = self.store()
        s.arm(fx.HEAD, [], 0, [], NOW, base_tip=fx.BASE)
        self.assertEqual(s.load()["baseline"]["base_tip"], fx.BASE)

    def test_arm_without_a_tip_writes_none(self):
        s = self.store()
        s.arm(fx.HEAD, [], 0, [], NOW)
        self.assertNotIn("base_tip", s.load()["baseline"])


class BaseCliTests(WatchCase):
    def test_arm_stores_the_tip_and_the_watch_ends_base_19(self):
        self.script_core(core(), core(), core())
        code, _, err = self.one("--arm")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.store().load()["baseline"]["base_tip"], fx.BASE)
        self.script_core(moved())
        code, out, err = self.watch()
        self.assertEqual(code, 19, "%s %s" % (out, err))
        self.assertIn("PR-WATCH example-org/example-repo#1 BASE base %s -> %s " % (fx.BASE[:7], MOVED[:7]), self.final(out)[0])
        self.assertEqual(self.store().load()["watch"]["trigger"], "BASE")

    def test_plain_arm_over_an_unhandled_base_move_is_refused(self):
        self.script_core(core(), core(), core())
        self.one("--arm")
        self.script_core(moved(), moved(), moved())
        code, out, _ = self.one("--arm")
        self.assertEqual(code, 0)
        self.assertIn("NOT ARMED unhandled base ", out)
        self.assertEqual(self.store().load()["baseline"].get("base_tip"), fx.BASE)


if __name__ == "__main__":
    unittest.main()
