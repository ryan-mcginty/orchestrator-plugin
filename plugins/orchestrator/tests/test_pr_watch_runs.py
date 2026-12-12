"""Tests for `orch-pr-watch` when the token may not read check runs: the refusal is detected on the core query's
answer, confirmed once, and the checks are read from Actions runs, jobs and statuses instead (`src=runs`), with what
that read cannot see counted and never read as green."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

from orchlib import prwatch, runsread
import prwatchfix as fx
from test_pr_watch import CliCase
from test_pr_watch_green import Wait as GreenWait
from prwatchfix import (ACTIONS_APP_ID, Handler, Sleeper, check_run, core, core_lite, job_obj, jobs_pages, refusal,
                        refusal_body, rest_status, run_obj, runs_pages, status_body)

UNPROTECTED = {"protected": False}
FORBIDDEN_REST = {"_fail": {"rc": 1, "stderr": "gh: Resource not accessible by personal access token (HTTP 403)",
                            "stdout": json.dumps({"message": "Resource not accessible by personal access token",
                                                  "status": "403"})}}
NOT_FOUND_REST = {"_fail": {"rc": 1, "stderr": "gh: Not Found (HTTP 404)",
                            "stdout": json.dumps({"message": "Not Found", "status": "404"})}}
BAD_GATEWAY = {"_fail": {"rc": 1, "stderr": "gh: HTTP 502"}}
RATE = {"_fail": {"rc": 1, "stderr": "gh: API rate limit exceeded for user ID 1. (HTTP 403)"}}


def ruleset(*checks):
    return [[{"type": "required_status_checks", "parameters": {"required_status_checks": list(checks)}}]]


def script(**kw):
    """A refused head: the core call refused (twice: the refusal and its confirm), then the count-only query, one run of
    two passing jobs, no statuses, no required checks."""
    ci = run_obj(workflow_id=7)
    s = fx.default_script()
    s.update({"core": [refusal(2), refusal(2)], "lite": [core_lite(2)], "runs": [runs_pages(ci)],
              "jobs": [jobs_pages(job_obj("unit"), job_obj("lint"))], "status": [status_body()], "rules": [[[]]],
              "branch": [UNPROTECTED], "app": [{"id": ACTIONS_APP_ID}]})
    s.update(kw)
    return s


def read(s, handler=None, **kw):
    h = handler or Handler(s)
    kw.setdefault("prior_mergeable_age", 1000)  # mergeability already trusted: no re-read unless a test asks
    return prwatch.read_pr(fx.REPO, 1, h, sleep=Sleeper(), **kw), h


class Base(unittest.TestCase):
    def setUp(self):
        prwatch.reset_caches()


class Detection(Base):
    def test_refusal_reads_runs_and_labels_src(self):
        facts, h = read(script())
        k = facts["checks"]
        self.assertEqual((k["src"], k["kind"], k["all_total"], k["all_passing"], k["invisible"]), ("runs", "all", 2, 2, 0))
        self.assertEqual((k["required_known"], k["statuses_known"], k["unseen"], k["missing"], k["rollup_state"]),
                         (True, True, [], [], "SUCCESS"))
        self.assertEqual(h.kinds().count("core"), 2)
        self.assertEqual(facts["merge_state"], "CLEAN")  # the PR facts come from the count-only query

    def test_single_refusal_is_confirmed_before_fallback(self):
        facts, h = read(script(core=[refusal(1), core(contexts=[check_run("unit")])]))
        self.assertEqual((facts["checks"]["src"], facts["checks"]["all_total"]), ("rollup", 1))
        self.assertEqual([k for k in h.kinds() if k in ("lite", "runs", "jobs")], [])

    def test_confirmed_refusal_is_per_repo(self):
        h = Handler(script(core=[refusal(2)]))
        read(None, h)
        before = h.kinds().count("core")
        prwatch.read_pr("example-org/other-repo", 1, h, sleep=Sleeper(), prior_mergeable_age=1000)
        self.assertEqual(h.kinds().count("core") - before, 2)  # another repo's first refusal is confirmed again

    def test_confirmed_refusal_is_not_confirmed_again_in_the_process(self):
        h = Handler(script(core=[refusal(2)]))
        read(None, h)
        before = h.kinds().count("core")
        read(None, h)
        self.assertEqual((before, h.kinds().count("core")), (2, 3))  # the second read tries the rollup once

    def test_refusal_detector_needs_every_error_on_the_rollup(self):
        body = refusal_body(1)
        body["errors"].append({"type": "FORBIDDEN", "path": ["repository", "pullRequest", "author"],
                               "message": "Resource not accessible by personal access token"})
        self.assertFalse(prwatch.checks_refused(body))
        h = Handler({"core": [{"_fail": {"rc": 1, "stdout": json.dumps(body), "stderr": "gh: Resource not accessible"}}]})
        with self.assertRaises(prwatch.GhPermanentFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertNotIsInstance(cm.exception, prwatch.ChecksRefused)

    def test_detector_reads_type_or_message(self):
        body = refusal_body(1)
        body["errors"][0]["type"] = "SOMETHING_ELSE"
        self.assertTrue(prwatch.checks_refused(body))  # the message prefix holds
        body["errors"][0]["message"] = "Something else"
        self.assertFalse(prwatch.checks_refused(body))
        for bad in (None, [], {"data": None, "errors": []}, {"errors": body["errors"]}):
            self.assertFalse(prwatch.checks_refused(bad))

    def test_contexts_page_body_is_a_refusal(self):
        body = {"data": {"repository": {"object": {"statusCheckRollup": None}}},
                "errors": [{"type": "FORBIDDEN", "path": ["repository", "object", "statusCheckRollup", "contexts",
                                                          "nodes", 0], "message": "Resource not accessible by integration"}]}
        self.assertTrue(prwatch.checks_refused(body))

    def test_rate_limited_refusal_shape_is_retry(self):
        item = refusal(1)
        item["_fail"]["stderr"] = "gh: API rate limit exceeded for user ID 1."
        with self.assertRaises(prwatch.GhFail) as cm:
            read(script(core=[item]))
        self.assertIs(type(cm.exception), prwatch.GhFail)

    def test_timeout_is_not_a_refusal(self):
        with self.assertRaises(prwatch.GhFail) as cm:
            read(script(core=[{"_raise": "timeout"}]))
        self.assertIs(type(cm.exception), prwatch.GhFail)

    def test_no_pull_request_in_data_is_not_a_refusal(self):
        body = refusal_body(1)
        body["data"]["repository"]["pullRequest"] = None
        self.assertFalse(prwatch.checks_refused(body))
        h = Handler({"core": [{"_fail": {"rc": 1, "stdout": json.dumps(body), "stderr": "gh: Resource not accessible"}}]})
        with self.assertRaises(prwatch.GhPermanentFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertNotIsInstance(cm.exception, prwatch.ChecksRefused)

    def test_public_shape_reads_rollup_src(self):
        facts, h = read(script(core=[core(contexts=[check_run("unit")])]))
        k = facts["checks"]
        self.assertEqual((k["src"], k["invisible"], k["unseen"]), ("rollup", 0, []))
        self.assertEqual([x for x in h.kinds() if x not in ("core", "activity", "reviews")], [])

    def test_checks_from_runs_skips_rollup(self):
        facts, h = read(script(), checks_from="runs")
        self.assertEqual((facts["checks"]["src"], h.kinds().count("core")), ("runs", 0))

    def test_rereads_after_refusal_use_no_rollup_query(self):
        facts, h = read(script(), prior_mergeable_age=None, spacing=0)
        self.assertEqual(h.kinds().count("core"), 2)  # the refusal and its confirm
        self.assertGreaterEqual(h.kinds().count("lite"), 2)  # the first fallback read and the mergeability re-read
        self.assertEqual(facts["mergeable_read"], "MERGEABLE")

    def test_count_query_refused_reads_bare_and_count_unknown(self):
        body = core_lite(2)
        body["errors"] = [{"type": "FORBIDDEN", "path": ["repository", "pullRequest", "head", "nodes", 0, "commit",
                                                         "statusCheckRollup", "contexts", "totalCount"],
                           "message": "Resource not accessible by personal access token"}]
        lite_refused = {"_fail": {"rc": 1, "stdout": json.dumps(body), "stderr": "gh: Resource not accessible"}}
        facts, h = read(script(lite=[lite_refused], bare=[core_lite(bare=True)]))
        k = facts["checks"]
        self.assertEqual((k["src"], k["invisible"], k["rollup_state"]), ("runs", "?", None))
        self.assertEqual(h.kinds().count("bare"), 1)

    def test_no_rollup_on_a_refused_head_is_count_zero(self):
        facts, _h = read(script(lite=[core_lite(roll=False)], runs=[runs_pages()]))
        k = facts["checks"]
        self.assertEqual((k["src"], k["kind"], k["invisible"]), ("runs", "none", 0))


class FallbackFailures(Base):
    def assert_runs_failure(self, item, cls, confirm, kind="runs"):
        with self.assertRaises(prwatch.GhFail) as cm:
            read(script(**{kind: [item]}))
        exc = cm.exception
        self.assertIs(type(exc), cls)
        self.assertTrue(exc.detail.startswith("runs: "), exc.detail)
        self.assertEqual(exc.needs_confirm, confirm)
        return exc

    def test_runs_403_keeps_class_and_confirm_with_runs_prefix(self):
        self.assert_runs_failure(FORBIDDEN_REST, prwatch.GhPermanentFail, False)
        self.assert_runs_failure(NOT_FOUND_REST, prwatch.GhPermanentFail, True)
        self.assert_runs_failure({"_raise": "timeout"}, prwatch.GhFail, False)
        exc = self.assert_runs_failure({"_raise": "OSError"}, prwatch.GhFail, False)
        self.assertTrue(exc.not_installed)
        self.assert_runs_failure(FORBIDDEN_REST, prwatch.GhPermanentFail, False, kind="jobs")

    def test_runs_502_is_retryable(self):
        self.assert_runs_failure(BAD_GATEWAY, prwatch.GhFail, False)
        self.assert_runs_failure(RATE, prwatch.GhFail, False)

    def test_status_403_sets_statuses_unknown(self):
        facts, _h = read(script(status=[FORBIDDEN_REST]))
        self.assertEqual((facts["checks"]["statuses_known"], facts["checks"]["all_total"]), (False, 2))

    def test_status_404_is_confirmed_then_unknown(self):
        facts, h = read(script(status=[NOT_FOUND_REST]))
        self.assertEqual((facts["checks"]["statuses_known"], h.kinds().count("status")), (False, 2))
        facts, _h = read(script(status=[NOT_FOUND_REST, status_body(rest_status("ci/x"))]))
        self.assertEqual((facts["checks"]["statuses_known"], facts["checks"]["all_total"]), (True, 3))

    def test_rules_403_sets_required_unknown(self):
        facts, _h = read(script(rules=[FORBIDDEN_REST]))
        self.assertFalse(facts["checks"]["required_known"])
        facts, _h = read(script(branch=[FORBIDDEN_REST]))
        self.assertFalse(facts["checks"]["required_known"])

    def test_rules_502_is_retryable_not_unknown(self):
        self.assert_runs_failure(BAD_GATEWAY, prwatch.GhFail, False, kind="rules")
        self.assert_runs_failure(RATE, prwatch.GhFail, False, kind="branch")

    def test_status_timeout_is_retryable(self):
        self.assert_runs_failure({"_raise": "timeout"}, prwatch.GhFail, False, kind="status")

    def test_app_502_is_retryable(self):
        s = script(rules=[ruleset({"context": "unit", "integration_id": ACTIONS_APP_ID})], app=[BAD_GATEWAY])
        with self.assertRaises(prwatch.GhFail) as cm:
            read(s)
        self.assertIs(type(cm.exception), prwatch.GhFail)

    def test_more_than_50_runs_is_parse_fail(self):
        runs = [run_obj(run_id=i) for i in range(51)]
        with self.assertRaises(prwatch.ParseFail) as cm:
            read(script(runs=[runs_pages(*runs)]))
        self.assertIn("more than 50 runs", cm.exception.detail)

    def test_malformed_runs_is_parse_fail(self):
        with self.assertRaises(prwatch.ParseFail) as cm:
            read(script(runs=[[{"workflow_runs": [{"id": 1}]}]]))
        self.assertTrue(cm.exception.detail.startswith("runs: "))


class Required(Base):
    def test_base_ref_is_quoted(self):
        lite = core_lite(2, baseRefName="release/1.x")
        _facts, h = read(script(lite=[lite]))
        paths = [" ".join(a) for k, a in h.calls if k in ("rules", "branch")]
        self.assertTrue(any("rules/branches/release%2F1.x" in p for p in paths), paths)
        self.assertTrue(any(p.rstrip().endswith("/branches/release%2F1.x") for p in paths), paths)

    def test_pinned_required_check_missing_is_pending(self):
        s = script(rules=[ruleset({"context": "unit", "integration_id": ACTIONS_APP_ID},
                                  {"context": "affected", "integration_id": ACTIONS_APP_ID})])
        k = read(s)[0]["checks"]
        self.assertEqual((k["kind"], k["total"], k["pending"], k["missing"]), ("required", 2, 1, ["affected"]))

    def test_app_id_failure_is_not_cached(self):
        h = Handler(script(rules=[ruleset({"context": "affected", "integration_id": ACTIONS_APP_ID})],
                           app=[FORBIDDEN_REST, {"id": ACTIONS_APP_ID}]))
        k1 = read(None, h)[0]["checks"]
        k2 = read(None, h)[0]["checks"]
        self.assertEqual((k1["unseen"], k1["missing"]), (["affected"], []))
        self.assertEqual((k2["unseen"], k2["missing"]), ([], ["affected"]))
        self.assertEqual(h.kinds().count("app"), 2)


class Caches(Base):
    def test_second_read_of_settled_head_makes_no_jobs_call(self):
        h = Handler(script())
        read(None, h)
        read(None, h)
        kinds = h.kinds()
        self.assertEqual((kinds.count("jobs"), kinds.count("runs"), kinds.count("rules"), kinds.count("branch")),
                         (1, 2, 1, 1))

    def test_running_run_jobs_are_read_again(self):
        run = run_obj(status="in_progress", conclusion=None)
        h = Handler(script(runs=[runs_pages(run)], jobs=[jobs_pages(job_obj("unit", status="in_progress",
                                                                           conclusion=None))]))
        read(None, h)
        read(None, h)
        self.assertEqual(h.kinds().count("jobs"), 2)

    def test_caches_are_per_run_seam(self):
        read(script())
        _facts, h = read(script())
        self.assertEqual(h.kinds().count("jobs"), 1)



# --- verdicts, line 1 and the flags in `src=runs` ----------------------------------------------------------------------

LITE_REFUSED = {"_fail": {"rc": 1, "stdout": json.dumps(dict(core_lite(2), errors=[
    {"type": "FORBIDDEN", "path": ["repository", "pullRequest", "head", "nodes", 0, "commit", "statusCheckRollup",
                                   "contexts", "totalCount"],
     "message": "Resource not accessible by personal access token"}])), "stderr": "gh: Resource not accessible"}}


def runs_facts(count=2, state="SUCCESS", unreadable=False, mergeable_read=None, **kw):
    """Facts of a refused head read from Actions: `count`/`state` are the rollup's own (`unreadable`: the count query
    is refused too); the PR's `mergeStateStatus` and `reviewDecision`, and script kinds (`runs`, `jobs`, `rules`,
    ...) by name."""
    pr = {k: kw.pop(k) for k in list(kw) if k in ("mergeStateStatus", "reviewDecision")}
    over = dict(kw)
    if unreadable:
        over.update(lite=[LITE_REFUSED], bare=[core_lite(bare=True, **pr)])
    else:
        over["lite"] = [core_lite(count, state, **pr)]
    facts = read(script(**over))[0]
    if mergeable_read is not None:
        facts["mergeable_read"] = mergeable_read
    return facts


def rollup_facts(*contexts, **kw):
    return read(script(core=[core(contexts=list(contexts), **kw)]))[0]


class Wait(GreenWait):
    def until(self, facts, times):
        return [self.read(t, facts) for t in times]


def line1(facts):
    ev = prwatch.evaluate(facts, fx.HEAD, None, 0)
    view = {"now": 0, "baseline": None, "read": None, "watch": "none"}
    return prwatch.render(fx.REPO, 1, facts, ev, fx.HEAD, view)


def flags(facts):
    return prwatch.evaluate(facts, fx.HEAD, None, 0)["flags"]


class Output(Base):
    def test_line1_has_src_and_unseen_after_checks(self):
        out = line1(runs_facts(count=3, state="FAILURE"))
        self.assertIn(" checks=all src=runs unseen=1 total=2 ", out["line1"])
        self.assertEqual((out["fields"]["src"], out["fields"]["unseen"]), ("runs", "1"))
        out = line1(rollup_facts(check_run("unit")))
        self.assertIn(" checks=all src=rollup unseen=0 total=1 ", out["line1"])

    def test_unreadable_count_prints_question_mark(self):
        self.assertIn(" src=runs unseen=? ", line1(runs_facts(unreadable=True))["line1"])

    def test_hand_built_checks_default_to_rollup(self):  # a checks dict without the new keys (older callers, tests)
        f = rollup_facts(check_run("unit"))
        for key in ("src", "invisible", "unseen", "missing", "required_known", "statuses_known", "rollup_state"):
            del f["checks"][key]
        self.assertIn(" src=rollup unseen=0 ", line1(f)["line1"])
        self.assertEqual([x for x in flags(f) if x.startswith("src=")], [])
        w = Wait()
        w.read(0, f)
        self.assertEqual(w.read(60, f)[0], "GREEN")

    def test_switch_prints_a_change(self):
        prev = line1(rollup_facts(check_run("unit"), check_run("lint")))
        now = line1(runs_facts())
        self.assertIn("CHANGE src rollup -> runs", prwatch.change_lines(now["fields"], prev))

    def test_rollup_read_has_no_src_flag(self):
        self.assertEqual([x for x in flags(rollup_facts(check_run("unit"))) if x.startswith("src=")], [])

    def test_runs_label_and_complete_read_has_no_other_flag(self):
        got = [x for x in flags(runs_facts()) if x.startswith("src=")]
        self.assertEqual([x.split(" ")[0] for x in got], ["src=runs"])

    def test_flags_are_single_tokens(self):
        f = runs_facts(count=4, unreadable=False, rules=[ruleset({"context": "ext", "integration_id": 99})],
                       status=[FORBIDDEN_REST])
        got = [x for x in flags(f) if x.startswith("src=")]
        firsts = [x.split(" ")[0] for x in got]
        self.assertEqual(firsts, ["src=runs", "src=runs/unseen=2", "src=runs/required-unseen=ext",
                                  "src=runs/statuses=unknown"])
        self.assertEqual(len(set(firsts)), len(firsts))
        self.assertTrue(all(len(x) <= 60 for x in firsts), firsts)

    def test_required_unknown_flag(self):
        f = runs_facts(rules=[FORBIDDEN_REST])
        self.assertIn("src=runs/required=unknown", [x.split(" ")[0] for x in flags(f)])

    def test_cut_tokens_of_two_name_lists_differ(self):
        base = [{"context": "a-very-long-required-check-name-%d" % i, "integration_id": 99} for i in range(2)]
        tokens = []
        for extra in ([], [{"context": "zz-ext", "integration_id": 99}]):
            prwatch.reset_caches()
            tokens.append([x.split(" ")[0] for x in flags(runs_facts(rules=[ruleset(*(base + extra))]))
                           if x.startswith("src=runs/required-unseen=")][0])
        self.assertEqual([len(t) for t in tokens], [60, 60])
        self.assertNotEqual(tokens[0], tokens[1])

    def test_long_required_unseen_token_is_cut_to_60(self):
        names = [{"context": "a-very-long-required-check-name-%d" % i, "integration_id": 99} for i in range(4)]
        token = [x.split(" ")[0] for x in flags(runs_facts(rules=[ruleset(*names)]))
                 if x.startswith("src=runs/required-unseen=")][0]
        self.assertEqual(len(token), 60)

    def test_no_checks_in_runs_names_src_and_unseen(self):
        f = runs_facts(unreadable=True, runs=[runs_pages()])
        self.assertEqual(f["checks"]["kind"], "none")
        none = [x for x in flags(f) if x.startswith("checks=none")][0]
        self.assertIn("src=runs", none)
        self.assertIn("unseen=?", none)
        w = Wait()
        w.read(0, f)
        end = w.read(600, f)
        self.assertEqual(end[0], "NO-CHECKS")
        self.assertIn("src=runs", end[1])
        self.assertIn("unseen=?", end[1])

    def test_counted_unseen_with_no_actions_context_is_not_no_checks(self):  # all CI is another app's
        f = runs_facts(count=2, state="SUCCESS", runs=[runs_pages()])
        self.assertIn("src=runs: unseen=2", [x for x in flags(f) if x.startswith("checks=none")][0])
        w = Wait()
        self.assertEqual(w.until(f, (0, 300, 599)), [None] * 3)
        end = w.read(600, f)
        self.assertEqual(end[0], "TIMEOUT")
        self.assertTrue(end[1].startswith("src=runs unvouched: unseen=2; rollup state=SUCCESS"), end)
        self.assertIn("no Actions job or status", end[1])

    def test_counted_unseen_pending_with_no_actions_context_waits(self):
        f = runs_facts(count=2, state="PENDING", runs=[runs_pages()])
        w = Wait()
        self.assertEqual(w.until(f, (0, 600, 3000)), [None] * 3)
        detail = prwatch.timeout_detail("green", f, w.st, fx.HEAD, 3)
        self.assertTrue(detail.startswith("src=runs pending unseen: unseen=2; rollup state=PENDING"), detail)


class GreenRuns(Base):
    def test_green_runs_all_visible_matches_rollup_green(self):
        both = []
        for f in (rollup_facts(check_run("unit"), check_run("lint")), runs_facts()):
            w = Wait()
            both.append(w.until(f, (0, 60)))
        self.assertEqual([e[1][0] if e[1] else None for e in both], ["GREEN", "GREEN"])
        self.assertIsNone(both[1][0])
        self.assertTrue(both[1][1][1].startswith("src=runs "), both[1][1])
        self.assertNotIn("vouched-by", both[1][1][1])
        self.assertEqual(both[1][1][1][len("src=runs "):], both[0][1][1])

    def test_green_runs_invisible_context_blocked_by_review_not_green(self):
        f = runs_facts(count=3, state="FAILURE", mergeStateStatus="BLOCKED", reviewDecision="REVIEW_REQUIRED")
        w = Wait()
        ends = w.until(f, (0, 60, 120, 359))
        self.assertEqual(ends, [None] * 4)
        end = w.read(360, f)
        self.assertEqual(end[0], "TIMEOUT")
        self.assertTrue(end[1].startswith("src=runs unvouched: "), end)
        self.assertIn("unseen=1", end[1])
        self.assertIn("rollup state=FAILURE", end[1])

    def test_green_runs_rollup_success_vouches(self):
        f = runs_facts(count=3, state="SUCCESS")
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 119)), [None] * 3)
        end = w.read(120, f)
        self.assertEqual(end[0], "GREEN")
        self.assertTrue(end[1].startswith("src=runs vouched-by=rollup "), end)

    def test_green_runs_rollup_pending_does_not_vouch_then_success_does(self):
        w = Wait()
        pend, ok = runs_facts(count=3, state="PENDING"), runs_facts(count=3, state="SUCCESS")
        self.assertEqual([w.read(0, pend), w.read(60, pend), w.read(100, ok), w.read(159, ok)], [None] * 4)
        self.assertEqual(w.read(160, ok)[0], "GREEN")

    def test_rollup_pending_keeps_waiting_for_an_unseen_check(self):
        for state in ("PENDING", "EXPECTED"):
            f = runs_facts(count=3, state=state)
            w = Wait()
            self.assertEqual(w.until(f, (0, 60, 360, 3000)), [None] * 4, state)
            detail = prwatch.timeout_detail("green", f, w.st, fx.HEAD, 4)
            self.assertTrue(detail.startswith("src=runs pending unseen: unseen=1; rollup state=%s" % state), detail)

    def test_green_runs_mss_vouch_needs_two_reads_and_mergeable(self):
        f = runs_facts(unreadable=True)
        self.assertEqual(f["checks"]["rollup_state"], None)
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 119)), [None] * 3)  # CLEAN first read at 60: held from there
        end = w.read(120, f)
        self.assertEqual(end[0], "GREEN")
        self.assertTrue(end[1].startswith("src=runs vouched-by=mss "), end)
        unknown = runs_facts(unreadable=True, mergeable_read="unknown")
        w = Wait()
        self.assertEqual(w.until(unknown, (0, 60, 120, 300)), [None] * 4)
        self.assertEqual(w.read(360, unknown)[0], "TIMEOUT")

    def test_green_runs_mss_vouch_resets_when_clean_breaks(self):
        clean, other = runs_facts(unreadable=True), runs_facts(unreadable=True, mergeStateStatus="UNKNOWN")
        w = Wait()
        self.assertEqual([w.read(0, clean), w.read(60, clean), w.read(100, other), w.read(110, clean),
                          w.read(169, clean)], [None] * 5)
        self.assertEqual(w.read(170, clean)[0], "GREEN")

    def test_green_runs_has_hooks_vouches(self):
        f = runs_facts(unreadable=True, mergeStateStatus="HAS_HOOKS")
        w = Wait()
        end = w.until(f, (0, 60, 120))[-1]
        self.assertTrue(end[1].startswith("src=runs vouched-by=mss "), end)

    def test_green_runs_unstable_never_vouches(self):
        f = runs_facts(unreadable=True, mergeStateStatus="UNSTABLE")
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 120, 359)), [None] * 4)
        end = w.read(360, f)
        self.assertEqual(end[0], "TIMEOUT")
        self.assertIn("mss=UNSTABLE", end[1])

    def test_green_runs_rollup_readable_never_uses_mss(self):  # the rollup's own FAILURE outranks a CLEAN
        f = runs_facts(count=3, state="FAILURE")
        self.assertEqual(f["merge_state"], "CLEAN")
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 120, 359)), [None] * 4)
        self.assertEqual(w.read(360, f)[0], "TIMEOUT")

    def test_green_runs_required_unknown_blocked_hold_not_green(self):
        f = runs_facts(count=2, state="FAILURE", rules=[FORBIDDEN_REST], mergeStateStatus="BLOCKED")
        self.assertFalse(f["checks"]["required_known"])
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 120, 359)), [None] * 4)
        end = w.read(360, f)
        self.assertEqual(end[0], "TIMEOUT")
        self.assertIn("required=unknown", end[1])

    def test_green_runs_rollup_success_with_blocked_is_not_green(self):  # a required check may not have reported
        f = runs_facts(count=3, state="SUCCESS", mergeStateStatus="BLOCKED")
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 120, 359)), [None] * 4)
        end = w.read(360, f)
        self.assertEqual(end[0], "TIMEOUT")
        self.assertIn("mss=BLOCKED", end[1])

    def test_green_runs_complete_read_keeps_the_blocked_hold(self):
        f = runs_facts(mergeStateStatus="BLOCKED")
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 359)), [None] * 3)
        end = w.read(360, f)
        self.assertEqual(end[0], "GREEN")
        self.assertTrue(end[1].startswith("src=runs "), end)

    def test_green_runs_statuses_unknown_needs_a_voucher(self):
        f = runs_facts(count=2, state="FAILURE", status=[FORBIDDEN_REST])
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 359)), [None] * 3)
        end = w.read(360, f)
        self.assertEqual(end[0], "TIMEOUT")
        self.assertIn("statuses=unknown", end[1])

    def test_green_runs_required_unseen_needs_a_voucher(self):
        f = runs_facts(count=2, state="FAILURE", rules=[ruleset({"context": "ext", "integration_id": 99})])
        w = Wait()
        w.until(f, (0, 60))
        end = w.read(360, f)
        self.assertEqual(end[0], "TIMEOUT")
        self.assertIn("required-unseen=ext", end[1])

    def test_green_runs_negative_invisible_not_settled(self):
        f = runs_facts(count=1, state="SUCCESS")
        self.assertEqual(f["checks"]["invisible"], -1)
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 120, 400, 1000)), [None] * 5)

    def test_missing_required_times_out_naming_it(self):
        f = runs_facts(rules=[ruleset({"context": "affected", "integration_id": ACTIONS_APP_ID})])
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 600)), [None] * 3)
        detail = prwatch.timeout_detail("green", f, w.st, fx.HEAD, 3)
        self.assertTrue(detail.startswith("src=runs missing: affected"), detail)

    def test_timeout_detail_names_the_unvouched_reason(self):
        f = runs_facts(count=3, state="FAILURE")
        w = Wait()
        w.until(f, (0, 60, 120))
        detail = prwatch.timeout_detail("green", f, w.st, fx.HEAD, 3)
        self.assertTrue(detail.startswith("src=runs unvouched: "), detail)
        self.assertIn("unseen=1", detail)

    def test_timeout_detail_prefixes_src_runs(self):
        f = runs_facts(jobs=[jobs_pages(job_obj("unit", status="in_progress", conclusion=None))],
                       runs=[runs_pages(run_obj(status="in_progress", conclusion=None))])
        detail = prwatch.timeout_detail("green", f, prwatch.new_wait_state(), fx.HEAD, 3)
        self.assertEqual(detail, "src=runs pending: unit")

    def test_green_runs_queued_run_without_jobs_holds(self):
        queued = run_obj(name="Release", workflow_id=9, status="queued", conclusion=None, started=None)
        f = runs_facts(count=2, runs=[runs_pages(run_obj(workflow_id=7), queued)],
                       jobs=[jobs_pages(job_obj("unit"), job_obj("lint")), jobs_pages()])
        self.assertEqual(f["checks"]["all_pending"], 1)
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 600)), [None] * 3)

    def test_vouch_clock_resets_when_the_set_changes(self):
        a = runs_facts(count=3, state="SUCCESS")
        b = runs_facts(count=4, state="SUCCESS", jobs=[jobs_pages(job_obj("unit"), job_obj("lint"), job_obj("e2e"))])
        w = Wait()
        self.assertEqual([w.read(0, a), w.read(60, a), w.read(100, b), w.read(160, b), w.read(219, b)], [None] * 5)
        self.assertEqual(w.read(220, b)[0], "GREEN")

    def test_unvouched_clock_resets_when_a_voucher_appears(self):
        bad, ok = runs_facts(count=3, state="FAILURE"), runs_facts(count=3, state="SUCCESS")
        w = Wait()
        self.assertEqual([w.read(0, bad), w.read(60, bad), w.read(350, ok)], [None] * 3)
        self.assertIsNone(w.read(380, bad))  # the unvouched hold restarts here, not at 60
        self.assertIsNone(w.read(679, bad))
        self.assertEqual(w.read(680, bad)[0], "TIMEOUT")

    def test_rollup_green_unchanged(self):
        f = rollup_facts(check_run("unit"), mergeStateStatus="BLOCKED")
        w = Wait()
        self.assertEqual(w.until(f, (0, 60, 359)), [None] * 3)
        end = w.read(360, f)
        self.assertEqual(end[0], "GREEN")
        self.assertFalse(end[1].startswith("src="), end)



class Paired(Base):
    """One live head read both ways (anonymised): the fallback's contexts deduplicate to the rollup's, key for key and
    state for state, and its count equals the rollup's (nothing invisible)."""

    def test_rollup_and_runs_dedupe_to_the_same_contexts(self):
        with open(os.path.join(HERE, "fixtures", "prwatch", "paired-superseded.json")) as fh:
            doc = json.load(fh)
        rollup = [prwatch._context(n, "nodes[%d]" % i) for i, n in enumerate(doc["rollup"]["nodes"])]
        jobs = {int(k): v for k, v in doc["jobs"].items()}
        runs = runsread.run_contexts(doc["runs"], jobs) + runsread.status_contexts(doc["status"])
        self.assertIn("red", [c["state"] for c in rollup])  # the superseded run's cancelled contexts are listed
        a, b = prwatch._dedupe(rollup), prwatch._dedupe(runs)
        self.assertLess(len(a), len(rollup))
        self.assertEqual(sorted((c["key"], c["state"]) for c in a), sorted((c["key"], c["state"]) for c in b))
        self.assertEqual(prwatch._checks(rollup)["all_names"], prwatch._checks(runs)["all_names"])
        seen = runsread.job_total(jobs) + len(doc["status"]["statuses"])
        self.assertEqual(runsread.invisible(doc["rollup"]["totalCount"], seen), 0)


class Cli(CliCase):
    def test_checks_from_runs_prints_src_runs(self):
        self.set_script(script(core=[core(contexts=[check_run("unit")])], lite=[core_lite(3, "FAILURE")]))
        code, out, err = self.one()
        self.assertEqual(code, 0, err)
        self.assertIn(" src=rollup unseen=0 ", out.splitlines()[0])
        code, out, err = self.one("--checks-from", "runs")
        self.assertEqual(code, 0, err)
        self.assertIn(" checks=all src=runs unseen=1 total=2 ", out.splitlines()[0])
        self.assertIn("! src=runs check runs not read", out)
        self.assertIn("! src=runs/unseen=1 ", out)

    def test_bad_checks_from_is_usage(self):
        code, out, err = self.one("--checks-from", "rollup")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(len(err.strip().splitlines()), 1, err)


if __name__ == "__main__":
    unittest.main()
