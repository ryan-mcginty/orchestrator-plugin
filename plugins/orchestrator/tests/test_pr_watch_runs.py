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

from orchlib import prwatch
import prwatchfix as fx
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


if __name__ == "__main__":
    unittest.main()
