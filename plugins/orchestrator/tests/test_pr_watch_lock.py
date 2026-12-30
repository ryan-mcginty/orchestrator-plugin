"""Tests for the CI wait under a branch lock (an `update` rule): BLOCKED that the lock explains ends without the hold,
a required check that never reported is named, and any doubt leaves the hold in place. Every fact comes through
`read_pr` with a `Handler`; the rule shapes follow a live read of a repo with such a rule, anonymised."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

from orchlib import branchrules, prwatch
import prwatchfix as fx
from test_pr_watch_green import Wait
from test_pr_watch_runs import BAD_GATEWAY, FORBIDDEN_REST, script as runs_script
from prwatchfix import Handler, Sleeper, check_run, core, core_lite

OFF = {"protected": True, "protection": {"enabled": False}}
HIDDEN_CLASSIC = {"protected": True, "protection": {"enabled": True}}  # classic protection on, its checks not readable
HELD = "(BLOCKED with no red check, no unresolved thread: a required check may not have reported)"


def rules(*names, lock=True, extra=()):
    out = [{"type": "required_status_checks",
            "parameters": {"required_status_checks": [{"context": n} for n in names]}},
           {"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "pull_request", "parameters": {}}]
    if lock:
        out.append({"type": "update"})
    return [out + [{"type": t} for t in extra]]


def required(name, **kw):
    return check_run(name, required=True, **kw)


def lock_script(contexts=None, rule_pages=None, branch=OFF, state="BLOCKED", **kw):
    s = fx.default_script()
    s.update({"core": [core(contexts=contexts or [required("unit")], mergeStateStatus=state, **kw)],
              "rules": [rules("unit") if rule_pages is None else rule_pages], "branch": [branch]})
    return s


def read(s, handler=None, green_settle=60, **kw):
    h = handler or Handler(s)
    kw.setdefault("prior_mergeable_age", 1000)
    return prwatch.read_pr(fx.REPO, 1, h, sleep=Sleeper(), green_settle=green_settle, **kw), h


def rule_calls(h):
    return [k for k in h.kinds() if k in ("rules", "branch")]


class Base(unittest.TestCase):
    def setUp(self):
        prwatch.reset_caches()

    def ends(self, facts, times=(0, 60, 359, 360)):
        w = Wait()
        return [w.read(t, facts) for t in times]

    def assert_held(self, facts):
        """The whole end with no lock: the hold, then GREEN with the may-not-have-reported note."""
        first, settled, held, end = self.ends(facts)
        self.assertEqual((first, settled, held), (None, None, None))
        self.assertEqual(end[0], "GREEN")
        self.assertTrue(end[1].endswith(" " + HELD), end)
        self.assertNotIn("update rule", end[1])


class Lock(Base):
    def test_all_present_ends_green_after_settle(self):
        facts, _h = read(lock_script())
        self.assertEqual((facts["lock"], facts["missing_required"]), (True, []))
        w = Wait()
        self.assertIsNone(w.read(0, facts))
        self.assertIsNone(w.read(59, facts))
        end = w.read(60, facts)
        self.assertEqual(end[0], "GREEN")
        self.assertTrue(end[1].endswith(" (an update rule on main blocks every PR)"), end)
        self.assertNotIn("may not have reported", end[1])

    def test_a_missing_required_name_never_ends_green(self):
        for lock in (True, False):
            prwatch.reset_caches()
            facts, _h = read(lock_script(rule_pages=rules("unit", "leak", lock=lock)))
            self.assertEqual(facts["missing_required"], ["leak"])
            _a, _b, held, end = self.ends(facts)
            self.assertIsNone(held)
            self.assertEqual(end, ("TIMEOUT", "missing: leak"), lock)

    def test_a_context_github_does_not_mark_required_is_missing(self):
        facts, _h = read(lock_script(contexts=[required("unit"), check_run("leak")],
                                     rule_pages=rules("unit", "leak")))
        self.assertEqual(facts["missing_required"], ["leak"])

    def test_no_update_rule_holds_then_ends_with_the_note(self):
        facts, _h = read(lock_script(rule_pages=rules("unit", lock=False)))
        self.assertFalse(facts["lock"])
        self.assert_held(facts)

    def test_an_unknown_required_set_holds_then_ends_with_the_note(self):
        facts, _h = read(lock_script(branch=HIDDEN_CLASSIC))
        self.assertEqual((facts["lock"], facts["missing_required"]), (True, None))
        self.assert_held(facts)

    def test_a_rule_that_may_add_a_check_holds_then_ends_with_the_note(self):
        for kind in ("workflows", "code_scanning", "required_deployments", "merge_queue", "required_signatures"):
            prwatch.reset_caches()
            facts, _h = read(lock_script(rule_pages=rules("unit", extra=(kind,))))
            self.assertFalse(facts["lock"], kind)
            self.assert_held(facts)

    def test_an_unreadable_rules_read_is_no_lock_and_no_error(self):
        for bad in ({"rules": [FORBIDDEN_REST]}, {"rules": [BAD_GATEWAY]}, {"branch": [BAD_GATEWAY]},
                    {"rules": [{"not": "pages"}]}, {"rules": [{"_raise": "timeout"}]},
                    {"rules": [[[{"type": "required_status_checks",
                                  "parameters": {"required_status_checks": 5}}]]]}):
            prwatch.reset_caches()
            s = lock_script()
            s.update(bad)
            facts, _h = read(s)
            self.assertEqual((facts["lock"], facts["missing_required"]), (None, None), bad)
            self.assert_held(facts)

    def test_a_deadline_inside_the_hold_names_the_missing_check(self):
        facts, _h = read(lock_script(rule_pages=rules("unit", "leak")))
        w = Wait()
        w.read(0, facts)
        w.read(60, facts)
        self.assertEqual(prwatch.timeout_detail("green", facts, w.st, fx.HEAD, 2), "missing: leak")


class Calls(Base):
    def test_a_blocked_green_wait_reads_rules_and_branch_once(self):
        _facts, h = read(lock_script())
        self.assertEqual(rule_calls(h), ["rules", "branch"])

    def test_no_rules_read_outside_that_case(self):
        pending = [required("unit", status="IN_PROGRESS", conclusion=None)]
        red = [required("unit", conclusion="FAILURE")]
        cases = (("clean", lock_script(state="CLEAN"), 60), ("pending", lock_script(contexts=pending), 60),
                 ("red", lock_script(contexts=red), 60), ("plain read", lock_script(), None),
                 ("thread", lock_script(threads=[False]), 60),
                 ("review", lock_script(reviewDecision="REVIEW_REQUIRED"), 60))
        for name, s, settle in cases:
            prwatch.reset_caches()
            facts, h = read(s, green_settle=settle)
            self.assertEqual(rule_calls(h), [], name)
            self.assertEqual((facts["lock"], facts["missing_required"]), (None, None), name)

    def test_rules_older_than_settle_are_read_again(self):
        s = lock_script()
        s["rules"] = [rules("unit", "leak"), rules("unit")]
        h = Handler(s)
        clock = [1000.0]
        with mock.patch.object(prwatch.time, "monotonic", lambda: clock[0]):
            self.assertEqual(read(None, h)[0]["missing_required"], ["leak"])
            clock[0] += 59
            self.assertEqual(read(None, h)[0]["missing_required"], ["leak"])
            clock[0] += 2
            self.assertEqual(read(None, h)[0]["missing_required"], [])
        self.assertEqual(h.kinds().count("rules"), 2)


class Runs(Base):
    def facts(self, *names, count=3, lock=True, state="SUCCESS"):
        s = runs_script(lite=[core_lite(count, state, mergeStateStatus="BLOCKED")],
                        rules=[rules(*(names or ("unit",)), lock=lock)], branch=[OFF])
        return read(s)[0]

    def test_the_lock_lets_the_rollup_vouch(self):
        facts = self.facts()
        self.assertEqual((facts["lock"], facts["checks"]["invisible"]), (True, 1))
        _first, held, end = self.ends(facts, (0, 60, 120))
        self.assertIsNone(held)
        self.assertEqual(end[0], "GREEN")
        self.assertTrue(end[1].startswith("src=runs vouched-by=rollup "), end)
        self.assertTrue(end[1].endswith(" (an update rule on main blocks every PR)"), end)

    def test_without_a_lock_the_rollup_does_not_vouch(self):
        end = self.ends(self.facts(lock=False), (0, 60, 360))[-1]
        self.assertEqual(end[0], "TIMEOUT")

    def test_an_unseen_required_name_is_not_vouched(self):
        facts = self.facts("unit", "other-app")
        self.assertEqual(facts["checks"]["unseen"], ["other-app"])
        end = self.ends(facts, (0, 60, 360))[-1]
        self.assertEqual(end[0], "TIMEOUT")

    def test_every_context_visible_skips_the_hold(self):
        facts = self.facts(count=2)
        end = self.ends(facts, (0, 60))[-1]
        self.assertEqual(end[0], "GREEN")
        self.assertTrue(end[1].endswith(" (an update rule on main blocks every PR)"), end)

    def test_the_runs_read_uses_rules_no_older_than_settle(self):
        s = runs_script(lite=[core_lite(2, mergeStateStatus="BLOCKED")], rules=[rules("unit"), rules("unit", lock=False)],
                        branch=[OFF])
        h = Handler(s)
        clock = [1000.0]
        with mock.patch.object(prwatch.time, "monotonic", lambda: clock[0]):
            self.assertTrue(read(None, h)[0]["lock"])
            clock[0] += 61
            self.assertFalse(read(None, h)[0]["lock"])


class UpdateLock(unittest.TestCase):
    def test_needs_an_update_rule_and_only_known_types(self):
        ok = [{"type": t} for t in ("update", "deletion", "non_fast_forward", "creation", "pull_request",
                                    "required_status_checks", "required_linear_history", "commit_message_pattern",
                                    "commit_author_email_pattern", "committer_email_pattern", "branch_name_pattern")]
        self.assertTrue(branchrules.update_lock(ok))
        self.assertFalse(branchrules.update_lock(ok[1:]))
        for bad in ({"type": "not_listed"}, {"type": {}}, {}, "x"):
            self.assertFalse(branchrules.update_lock(ok + [bad]), bad)


if __name__ == "__main__":
    unittest.main()
