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

import subprocess

from orchlib import prwatch, prwatchstate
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

    def test_settled_null_start_is_oldest(self):  # a run cancelled before it started never ran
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


CFG = {"settle": 60, "blocked_hold": 300, "no_checks_wait": 600, "min_checks": 1, "head_catchup": 3, "expect": ()}


def facts_of(*contexts, **kw):
    """Facts as `read_pr` returns them, from a core response (mergeability trusted, no review)."""
    f = prwatch.read_core(fx.REPO, 1, Handler({"core": [core(contexts=list(contexts) if contexts else [], **kw)]}))
    f.update({"mergeable_read": "MERGEABLE", "head_arrived": "2026-12-01T00:00:00Z", "review": {"login": None, "review_ids": []},
              "of_head": False, "queue": {"entry": None, "last": None, "last_at": None, "left": False, "unknown": False}})
    return f


class Wait:
    """Drives watch_end('green') over a sequence of (seconds, facts) reads, as the watch loop does."""

    def __init__(self, **cfg):
        self.st, self.cfg = prwatch.new_wait_state(), dict(CFG, **cfg)

    def read(self, now, facts, want=fx.HEAD):
        ev = prwatch.evaluate(facts, want, None, now)
        return prwatch.watch_end("green", facts, ev, want, self.st, now, self.cfg)


PASS8 = [check_run(n) for n in ("changes", "unit-linux", "lane-linux", "leak", "unit-macos", "lane-macos", "acceptance", "pr-meta")]


class GreenEndTests(unittest.TestCase):
    def test_green_only_after_the_same_set_twice_settle_apart(self):
        w = Wait()
        f = facts_of(*PASS8)
        self.assertIsNone(w.read(0, f))
        self.assertIsNone(w.read(59, f))
        end = w.read(60, f)
        self.assertEqual(end[0], "GREEN")
        self.assertIn("all-total=8 all-passing=8", end[1])
        self.assertIn("names=", end[1])

    def test_one_passing_then_eight_with_pending_does_not_end(self):  # only pr-meta existed for a few seconds
        w = Wait()
        self.assertIsNone(w.read(0, facts_of(check_run("pr-meta"))))
        later = PASS8[:-1] + [check_run("pr-meta"), check_run("slow", status="IN_PROGRESS", conclusion=None)]
        self.assertIsNone(w.read(61, facts_of(*later)))
        self.assertIsNone(w.read(62, facts_of(*later)))

    def test_late_needs_job_restarts_the_clock(self):  # a late `needs:` job: seven passing, then eight
        w = Wait()
        seven, eight = facts_of(*PASS8[:7]), facts_of(*PASS8[:7], check_run("release", conclusion="SKIPPED"))
        self.assertIsNone(w.read(0, seven))
        self.assertIsNone(w.read(60, eight))  # the set changed: the settle clock restarts here
        self.assertIsNone(w.read(119, eight))
        self.assertEqual(w.read(120, eight)[0], "GREEN")

    def test_required_red_while_others_pend_does_not_end(self):  # a failed run can still be re-run
        w = Wait()
        f = facts_of(check_run("req", conclusion="FAILURE", required=True), check_run("x", status="IN_PROGRESS", conclusion=None))
        self.assertIsNone(w.read(0, f))
        self.assertIsNone(w.read(500, f))

    def test_settled_red_is_check_required_first(self):
        w = Wait()
        f = facts_of(check_run("adv", conclusion="FAILURE"), check_run("req", conclusion="FAILURE", required=True), check_run("ok"))
        self.assertIsNone(w.read(0, f))
        self.assertEqual(w.read(60, f), ("CHECK", "red: req,adv"))

    def test_non_required_pending_hides_behind_required_counts(self):
        w = Wait()
        f = facts_of(check_run("req", required=True), check_run("acceptance", status="IN_PROGRESS", conclusion=None))
        self.assertEqual(f["checks"]["pending"], 0)  # line 1's required-only count says nothing pends
        self.assertIsNone(w.read(0, f))
        self.assertIsNone(w.read(999, f))

    def test_skipped_and_neutral_pass(self):
        w = Wait()
        f = facts_of(check_run("a", conclusion="SKIPPED"), check_run("b", conclusion="NEUTRAL"))
        w.read(0, f)
        self.assertEqual(w.read(60, f)[0], "GREEN")

    def test_no_checks_ends_after_the_wait(self):
        w = Wait()
        f = facts_of()
        self.assertIsNone(w.read(0, f))
        self.assertIsNone(w.read(599, f))
        end = w.read(600, f)
        self.assertEqual(end[0], "NO-CHECKS")

    def test_checks_appearing_clear_the_zero_clock(self):
        w = Wait()
        w.read(0, facts_of())
        w.read(500, facts_of(check_run("a", status="IN_PROGRESS", conclusion=None)))
        self.assertIsNone(w.read(700, facts_of()))

    def test_min_checks_holds(self):
        w = Wait(min_checks=3)
        f = facts_of(check_run("a"), check_run("b"))
        w.read(0, f)
        self.assertIsNone(w.read(500, f))
        f3 = facts_of(check_run("a"), check_run("b"), check_run("c"))
        w.read(501, f3)
        self.assertEqual(w.read(561, f3)[0], "GREEN")

    def test_blocked_holds_then_ends_green_with_the_note(self):
        w = Wait()
        f = facts_of(check_run("a"), mergeStateStatus="BLOCKED")
        w.read(0, f)
        self.assertIsNone(w.read(60, f))  # settled: the hold starts
        self.assertIsNone(w.read(359, f))
        end = w.read(360, f)
        self.assertEqual(end[0], "GREEN")
        self.assertIn("a required check may not have reported", end[1])
        self.assertEqual(end[1].count("mss="), 1)

    def test_blocked_by_unresolved_or_review_required_does_not_hold(self):
        for kw in ({"threads": [False]}, {"reviewDecision": "REVIEW_REQUIRED"}, {"reviewDecision": "CHANGES_REQUESTED"}):
            w = Wait()
            f = facts_of(check_run("a"), mergeStateStatus="BLOCKED", **kw)
            w.read(0, f)
            self.assertEqual(w.read(60, f)[0], "GREEN", kw)

    def test_blocked_clearing_resets_the_hold(self):
        w = Wait()
        blocked, clean_ = facts_of(check_run("a"), mergeStateStatus="BLOCKED"), facts_of(check_run("a"))
        w.read(0, blocked)
        w.read(60, blocked)
        self.assertEqual(w.read(100, clean_)[0], "GREEN")
        self.assertIsNone(w.st["blocked_since"])

    def test_void_ends_come_first(self):
        for kw, name in (({"state": "MERGED", "mergedAt": "2026-12-01T00:00:00Z"}, "MERGED"), ({"state": "CLOSED"}, "CLOSED"),
                         ({"mergeable": "CONFLICTING"}, "CONFLICT")):
            w = Wait()
            f = facts_of(check_run("a", status="IN_PROGRESS", conclusion=None), **kw)
            f["mergeable_read"] = "CONFLICTING" if name == "CONFLICT" else f["mergeable_read"]
            self.assertEqual(w.read(0, f)[0], name)

    def test_head_present_not_last_ends_at_once(self):
        w = Wait()
        f = facts_of(check_run("a"), headRefOid=fx.OLD, commits=[fx.HEAD, fx.OLD])
        self.assertEqual(w.read(0, f)[0], "HEAD")

    def test_wanted_head_absent_waits_three_reads_then_head(self):  # the PR lags the push
        w = Wait()
        f = facts_of(check_run("a"), headRefOid=fx.OLD, commits=[fx.OLD])
        self.assertEqual([w.read(i, f) for i in range(3)], [None, None, None])
        self.assertEqual(w.read(3, f)[0], "HEAD")

    def test_conflict_waits_out_the_head_catch_up(self):
        w = Wait()
        f = facts_of(check_run("a"), headRefOid=fx.OLD, commits=[fx.OLD], mergeable="CONFLICTING")
        f["mergeable_read"] = "CONFLICTING"
        self.assertEqual([w.read(i, f) for i in range(3)], [None, None, None])
        self.assertIn(w.read(3, f)[0], ("HEAD", "CONFLICT"))

    def test_conflict_on_the_wanted_head_ends_at_once(self):
        f = facts_of(check_run("a"))
        f["mergeable_read"] = "CONFLICTING"
        self.assertEqual(Wait().read(0, f)[0], "CONFLICT")

    def test_merged_ends_at_once_even_while_the_head_lags(self):
        f = facts_of(check_run("a"), headRefOid=fx.OLD, commits=[fx.OLD], state="MERGED", mergedAt="2026-12-01T00:00:00Z")
        self.assertEqual(Wait().read(0, f)[0], "MERGED")

    def test_vanished_context_set_restarts_the_settle_clock(self):
        w = Wait()
        f = facts_of(check_run("a"))
        w.read(0, f)
        w.read(30, facts_of())  # the rollup read empty
        self.assertIsNone(w.st["seen_key"])
        self.assertIsNone(w.read(61, f))  # the clock restarted at 61, not 0
        self.assertEqual(w.read(121, f)[0], "GREEN")

    def test_head_catch_up_restarts_the_settle_clock(self):
        w = Wait()
        f = facts_of(check_run("a"))
        w.read(0, f)
        w.read(30, facts_of(check_run("a"), headRefOid=fx.OLD, commits=[fx.OLD]))
        self.assertIsNone(w.st["seen_key"])

    def test_absent_counter_resets_once_listed(self):
        w = Wait()
        absent = facts_of(check_run("a"), headRefOid=fx.OLD, commits=[fx.OLD])
        w.read(0, absent)
        w.read(1, absent)
        w.read(2, facts_of(check_run("a", status="IN_PROGRESS", conclusion=None)))
        self.assertEqual(w.st["absent"], 0)

    def test_other_modes_are_unchanged(self):
        f = facts_of(check_run("a"))
        ev = prwatch.evaluate(f, fx.HEAD, None, 0)
        self.assertIsNone(prwatch.watch_end("any", f, ev, fx.HEAD, {}, 0, CFG))
        ev = prwatch.evaluate(facts_of(check_run("a", conclusion="FAILURE", required=True)), fx.HEAD, None, 0)
        self.assertEqual(prwatch.watch_end("any", f, ev, fx.HEAD, {}, 0, CFG)[0], "CHECK")
        self.assertEqual(prwatch.watch_end("review", dict(f, head_arrived=None), prwatch.evaluate(f, fx.HEAD, None, 0),
                                           fx.HEAD, {}, 0, CFG)[0], "CANNOT-PIN")


class TimeoutDetailTests(unittest.TestCase):
    def detail(self, f, st=None, want=fx.HEAD):
        return prwatch.timeout_detail("green", f, st or prwatch.new_wait_state(), want, 5)

    def test_names_what_is_pending(self):
        f = facts_of(check_run("a", status="IN_PROGRESS", conclusion=None), check_run("b", status="QUEUED", conclusion=None))
        self.assertEqual(self.detail(f), "pending: a,b")

    def test_other_states(self):
        self.assertIn("no check context", self.detail(facts_of()))
        self.assertIn("settling", self.detail(facts_of(check_run("a"))))
        st = prwatch.new_wait_state()
        st["blocked_since"] = 1
        self.assertIn("BLOCKED held", self.detail(facts_of(check_run("a")), st))
        self.assertIn("waiting for head", self.detail(facts_of(check_run("a"), headRefOid=fx.OLD, commits=[fx.OLD])))

    def test_names_the_unmet_min_checks(self):
        self.assertEqual(prwatch.timeout_detail("green", facts_of(check_run("a")), prwatch.new_wait_state(), fx.HEAD, 5, 3),
                         "1 of 3 checks seen")

    def test_other_modes_keep_the_old_text(self):
        self.assertEqual(prwatch.timeout_detail("any", facts_of(), {}, fx.HEAD, 7), "no trigger in 7 reads")


class RetryWaitTests(unittest.TestCase):
    def test_doubling_and_cap(self):
        self.assertEqual([prwatch.retry_wait(90, n, False) for n in (1, 2, 3, 9)], [180, 300, 300, 300])

    def test_cap_is_300_not_600(self):  # planted: the old cap
        self.assertEqual(prwatch.retry_wait(90, 5, False), 300)
        self.assertEqual(prwatch.retry_wait(1000, 1, False), 300)

    def test_never_sleeps_past_the_deadline(self):
        self.assertEqual(prwatch.retry_wait(90, 5, False, 40), 40)
        self.assertEqual(prwatch.retry_wait(90, 5, False, -5), 0)
        self.assertEqual(prwatch.retry_wait(90, 1, False, 10000), 180)

    def test_permanent_waits_one_doubling(self):
        self.assertEqual(prwatch.retry_wait(90, 7, True), 180)

    def test_survival_at_defaults_is_43_minutes(self):
        self.assertEqual(sum(prwatch.retry_wait(90, n, False) for n in range(1, 10)), 2580)

    def test_default_max_minutes(self):  # planted: 720 for green would pass a looser test
        self.assertEqual([prwatch.default_max_minutes(m) for m in ("any", "review", "green")], [720, 720, 60])


class ConfigTests(unittest.TestCase):
    def test_wait_config_defaults_and_overrides(self):
        self.assertEqual(prwatch.wait_config(None), CFG)
        c = prwatch.wait_config(4, settle=0, blocked_hold=0, no_checks_wait=0)
        self.assertEqual((c["settle"], c["blocked_hold"], c["no_checks_wait"], c["min_checks"]), (0, 0, 0, 4))

    def test_any_start_note(self):
        pending = facts_of(check_run("a", status="IN_PROGRESS", conclusion=None))
        self.assertIn("--watch --until green", prwatch.any_start_note("any", pending))
        self.assertIsNone(prwatch.any_start_note("green", pending))
        self.assertIsNone(prwatch.any_start_note("any", facts_of(check_run("a"))))


class ViewTests(unittest.TestCase):
    def rec(self, **kw):
        r = {"pid": 1, "head": fx.HEAD, "started": "2026-12-01T00:00:00Z", "last_read": "2026-12-01T00:02:00Z",
             "next_due": "2026-12-01T00:10:00Z", "exited": None, "trigger": None}
        r.update(kw)
        return r

    def view(self, **kw):
        return prwatchstate.watch_view(self.rec(**kw), prwatchstate.epoch("2026-12-01T00:03:00Z"), True)[0]

    def test_mode_in_the_view(self):
        self.assertEqual(self.view(), "running 3m")  # a record without a mode is a post-readiness watch
        self.assertEqual(self.view(until="any"), "running 3m")
        self.assertEqual(self.view(until="green"), "running green 3m")
        self.assertEqual(self.view(until="review"), "running review 3m")
        self.assertEqual(self.view(until="review", since="2026-12-01T00:00:00Z"), "running review since=2026-12-01T00:00:00Z 3m")
        self.assertEqual(self.view(until="green", since=None), "running green 3m")

    def test_only_an_any_watcher_is_post_readiness(self):
        for text, want in (("running 3m", True), ("running green 3m", False), ("running review 3m", False),
                           ("running review since=2026-12-01T00:00:00Z 3m", False), ("silent 5m", False), ("unrecorded", False), ("exited GREEN 1m ago", False), ("", False)):
            self.assertEqual(prwatchstate.is_post_readiness(text), want, text)


from test_pr_watch import WatchCase, NOW

PEND = check_run("slow", status="IN_PROGRESS", conclusion=None)


class WatchGreenTests(WatchCase):
    def green(self, *extra, **env):
        env.setdefault("ORCH_PR_WATCH_TEST_SETTLE", "0")
        return self.watch("--until", "green", *extra, **env)

    def test_green_exit_17_needs_no_baseline(self):
        self.script_core(core(contexts=[check_run("a"), check_run("b")]))
        code, out, err = self.green()
        self.assertEqual(code, 17, err)
        self.assertRegex(self.final(out)[0], r"^PR-WATCH example-org/example-repo#1 GREEN checks=all all-total=2 all-passing=2 "
                                             r"mss=CLEAN mergeable=\S+ names=a,b at=")
        self.assertEqual(out.splitlines()[-1], self.final(out)[0])
        self.assertEqual(self.store().load()["watch"]["trigger"], "GREEN")

    def test_does_not_end_on_the_first_read_with_the_default_settle(self):
        self.script_core(core(contexts=[check_run("a")]))
        code, out, _ = self.watch("--until", "green", ORCH_PR_WATCH_TEST_MAX_READS="3")  # SETTLE 60 s, the clock is frozen
        self.assertEqual(code, 20)
        self.assertIn("settling", self.final(out)[-1])

    def test_non_required_red_settled_is_check(self):
        self.script_core(core(contexts=[check_run("req", required=True), check_run("acceptance", conclusion="FAILURE")]))
        code, out, _ = self.green()
        self.assertEqual(code, 13)
        self.assertIn(" CHECK red: acceptance at=", self.final(out)[0])

    def test_pending_non_required_is_not_green(self):
        self.script_core(core(contexts=[check_run("req", required=True), PEND]))
        code, out, _ = self.green(ORCH_PR_WATCH_TEST_MAX_READS="3")
        self.assertEqual(code, 20)
        self.assertIn(" TIMEOUT pending: slow at=", self.final(out)[0])

    def test_no_checks_ends_18(self):
        self.script_core(core(contexts=[]))
        code, out, _ = self.green(ORCH_PR_WATCH_TEST_NO_CHECKS_WAIT="0")
        self.assertEqual(code, 18)
        self.assertIn(" NO-CHECKS no check context on aaaaaaa for 0s at=", self.final(out)[0])

    def test_min_checks(self):
        self.script_core(core(contexts=[check_run("a"), check_run("b")]))
        self.assertEqual(self.green("--min-checks", "3", ORCH_PR_WATCH_TEST_MAX_READS="3")[0], 20)
        self.assertEqual(self.green("--min-checks", "2")[0], 17)

    def test_merged_and_conflict_end_the_wait(self):
        self.script_core(core(state="MERGED", mergedAt="2026-11-23T01:00:00Z", contexts=[PEND]))
        self.assertEqual(self.green()[0], 10)
        self.script_core(core(mergeable="CONFLICTING", contexts=[PEND]))
        self.assertEqual(self.green()[0], 11)

    def test_wanted_head_absent_is_head_after_three_reads(self):
        self.script_core(core(headRefOid=fx.OLD, commits=[fx.OLD], contexts=[check_run("a")]))
        code, out, _ = self.green()
        self.assertEqual(code, 16)
        # the first read and the ending one print whole; the three waited reads in between print only changes
        self.assertEqual(len([l for l in out.splitlines() if l.startswith("PR example-org")]), 2)
        self.assertIn("HEAD head=bbbbbbb wanted=aaaaaaa", self.final(out)[0])

    def test_explicit_deadline_zero_times_out_naming_pending(self):
        self.script_core(core(contexts=[PEND]))
        code, out, _ = self.green("--max-minutes", "0")
        self.assertEqual(code, 20)
        self.assertIn(" TIMEOUT pending: slow at=", self.final(out)[0])

    def test_green_record_names_its_mode_and_blocks_a_second_watcher_with_it(self):
        other = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        self.store().watch_started(other.pid, fx.HEAD, NOW - 60, NOW + 600, "green")
        self.script_core(core(contexts=[check_run("a")]))
        code, _, err = self.green()
        self.assertEqual(code, 2)
        self.assertIn("(pid %d, head aaaaaaa, mode green)" % other.pid, err)

    def test_any_watch_says_it_does_not_end_on_green(self):
        self.armed()
        self.script_core(core(contexts=[PEND], threads=[]))
        code, out, _ = self.watch(ORCH_PR_WATCH_TEST_MAX_READS="1")
        self.assertEqual(code, 20)
        self.assertIn("! this watch does not end on green; the CI wait is --watch --until green", out)
        self.script_core(core(contexts=[check_run("a")], threads=[]))
        self.assertNotIn("does not end on green", self.watch(ORCH_PR_WATCH_TEST_MAX_READS="1")[1])

    def test_usage_errors_exit_2(self):
        for args, word in ((("--until", "green", "--arm"), "--arm"), (("--until", "review", "--rearm"), "--arm"),
                           (("--min-checks", "2"), "--min-checks"), (("--until", "green", "--min-checks", "0"), "--min-checks")):
            code, out, err = self.watch(*args)
            self.assertEqual((code, out), (2, ""), args)
            self.assertIn(word, err)
            self.assertEqual(len(err.strip().splitlines()), 1)
        code, out, err = self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state, "--until", "green")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--until needs --watch", err)
        self.assertEqual(self.calls(), [])

    def review_wait(self, *extra, **env):
        self.script_core(core(), reviews=[[[fx.review(1, at="2026-11-23T10:00:00Z")]]])
        env.setdefault("ORCH_PR_WATCH_TEST_MAX_READS", "2")
        return self.watch("--until", "review", "--reviewer", "copilot", *extra, **env)

    def test_review_wait_without_since_ends_on_the_earlier_review(self):
        code, out, err = self.review_wait()
        self.assertEqual(code, 12, err)
        self.assertIn(" REVIEW review copilot-pull-request-reviewer[bot]@aaaaaaa", self.final(out)[0])

    def test_review_wait_since_after_the_earlier_review_keeps_waiting(self):
        # the issue's timeline: the review is at the head, after the head arrived, with no request event
        code, out, err = self.review_wait("--since", "2026-11-23T10:30:00Z")
        self.assertEqual(code, 20, err)
        self.assertIn("! since=2026-11-23T10:30:00Z (a review at or before it does not end this wait)", out)
        self.assertEqual(out.count("! since="), 1)  # the first read only
        self.assertIn("TIMEOUT no trigger in 2 reads (since=2026-11-23T10:30:00Z)", self.final(out)[0])
        self.assertEqual(self.store().load()["watch"]["since"], "2026-11-23T10:30:00Z")

    def test_review_wait_since_before_the_review_ends(self):
        code, out, err = self.review_wait("--since", "2026-11-23T09:30:00Z")
        self.assertEqual(code, 12, err)

    def test_since_usage_errors_exit_2(self):
        good = "2026-11-23T10:00:00Z"
        for args in (("--until", "review", "--since", "yesterday"), ("--until", "review", "--since", ""),
                     ("--until", "review", "--since", "2026-1-2T3:4:5Z"), ("--until", "review", "--since", "2026-11-23t10:00:00z"),
                     ("--until", "review", "--since", "2026-02-30T00:00:00Z"),
                     ("--since", good), ("--until", "any", "--since", good), ("--until", "green", "--since", good)):
            code, out, err = self.watch(*args)
            self.assertEqual((code, out), (2, ""), args)
            self.assertIn("--since", err)
            self.assertEqual(len(err.strip().splitlines()), 1, args)
        code, out, err = self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state, "--until", "review",
                                  "--since", good)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--until needs --watch", err)
        self.assertEqual(self.calls(), [])
        self.assertIsNone(self.store().load()["watch"])  # a refused start leaves no watcher record

    def test_retry_past_the_deadline_is_timeout_not_gh_fail(self):
        s = fx.default_script()
        s["core"] = [{"_fail": {"rc": 1, "stdout": "", "stderr": "gh: boom"}}]
        self.set_script(s)
        code, out, _ = self.green("--max-minutes", "0")
        self.assertEqual(code, 20)
        self.assertIn("TIMEOUT deadline passed while gh was failing: gh:_boom", self.final(out)[0])
        self.assertNotIn("RETRY", out)

    def test_retry_inside_the_deadline_still_retries_then_gh_fails(self):
        s = fx.default_script()
        s["core"] = [{"_fail": {"rc": 1, "stdout": "", "stderr": "gh: boom"}}]
        self.set_script(s)
        code, out, _ = self.watch("--until", "green", "--max-gh-fails", "2", ORCH_PR_WATCH_TEST_SETTLE="0")
        self.assertEqual(code, 31)
        self.assertIn("RETRY 1/2", out)


if __name__ == "__main__":
    unittest.main()
