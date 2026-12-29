"""Tests for `runsread`: Actions workflow runs, their latest jobs and a commit's statuses mapped to the contexts
`orch-pr-watch` judges when a token cannot read check runs, and required-check matching on them."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

from orchlib import prwatch, runsread
import prwatchfix as fx
from prwatchfix import ACTIONS_APP_ID, job_obj, jobs_pages, rest_status, run_obj, runs_pages, status_body


def contexts(*pairs):
    """run_contexts over (run, [jobs]) pairs."""
    return runsread.run_contexts(runs_pages(*[r for r, _ in pairs]), {r["id"]: jobs_pages(*js) for r, js in pairs})


def by_name(ctxs):
    return {c["name"]: c for c in ctxs}


class States(unittest.TestCase):
    def test_check_state(self):
        self.assertEqual([runsread.check_state(c) for c in ("success", "neutral", "skipped", "failure", "cancelled",
                                                            "timed_out", "action_required", "startup_failure",
                                                            "stale", None, "")],
                         ["pass"] * 3 + ["red"] * 6 + ["pend"] * 2)

    def test_status_state(self):
        self.assertEqual([runsread.status_state(s) for s in ("success", "FAILURE", "error", "pending", "EXPECTED")],
                         ["pass", "red", "red", "pend", "pend"])

    def test_prwatch_keeps_its_names(self):
        self.assertIs(prwatch.RED, runsread.RED)
        self.assertIs(prwatch.PASSING, runsread.PASSING)
        self.assertIs(prwatch.STATUS_RED, runsread.STATUS_RED)


class RunContexts(unittest.TestCase):
    def test_job_key_matches_rollup_key(self):
        run = run_obj(workflow_id=7, event="pull_request")
        got = contexts((run, [job_obj("unit")]))
        rollup = prwatch._context(fx.check_run("unit", workflow_id=7), "n")
        self.assertEqual(got[0]["key"], ("run", "github-actions", "id:7", "pull_request", "unit"))
        self.assertEqual(got[0]["key"], rollup["key"])
        self.assertEqual((got[0]["state"], got[0]["suite"], got[0]["required"]), ("pass", run["check_suite_id"], False))

    def test_in_progress_job_is_pend(self):
        run = run_obj(status="in_progress", conclusion=None)
        got = by_name(contexts((run, [job_obj("a", status="in_progress", conclusion=None), job_obj("b")])))
        self.assertEqual((got["a"]["state"], got["b"]["state"]), ("pend", "pass"))
        self.assertNotIn("CI#run", got)  # a pending job already holds the run open

    def test_queued_job_without_start_is_newest(self):
        got = contexts((run_obj(status="queued", conclusion=None), [job_obj("a", status="queued", conclusion=None,
                                                                            started=None)]))
        self.assertEqual((got[0]["state"], got[0]["ts"]), ("pend", "9999"))

    def test_cancelled_is_red_skipped_is_pass(self):
        got = by_name(contexts((run_obj(conclusion="cancelled"), [job_obj("a", conclusion="cancelled"),
                                                                   job_obj("b", conclusion="skipped")])))
        self.assertEqual((got["a"]["state"], got["b"]["state"]), ("red", "pass"))

    def test_zero_job_run_is_a_context(self):
        queued = run_obj(name="Deploy", status="queued", conclusion=None, started=None, workflow_id=3)
        got = contexts((queued, []))
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["name"], got[0]["state"], got[0]["ts"], got[0]["key"]),
                         ("Deploy", "pend", "9999", ("run", "github-actions", "id:3", "pull_request", "Deploy#run")))
        waiting = run_obj(name="Deploy", status="completed", conclusion="action_required")
        self.assertEqual(contexts((waiting, []))[0]["state"], "red")

    def test_superseded_zero_job_run_is_dropped(self):
        old = run_obj(name="CI", conclusion="cancelled", started="2026-12-01T00:00:00Z", workflow_id=7)
        new = run_obj(name="CI", started="2026-12-01T00:01:00Z", workflow_id=7)
        got = contexts((old, []), (new, [job_obj("unit")]))
        self.assertEqual([c["name"] for c in got], ["unit"])

    def test_superseded_tie_breaks_on_id(self):
        old = run_obj(name="CI", conclusion="cancelled", run_id=1, workflow_id=7)
        new = run_obj(name="CI", run_id=2, workflow_id=7)
        self.assertEqual([c["name"] for c in contexts((old, []), (new, [job_obj("unit")]))], ["unit"])
        self.assertEqual([c["name"] for c in contexts((new, []), (old, [job_obj("unit")]))], ["CI", "unit"])

    def test_zero_job_run_of_another_workflow_or_event_stays(self):
        lone = run_obj(name="Deploy", conclusion="cancelled", started="2026-12-01T00:00:00Z", workflow_id=3)
        other = run_obj(name="CI", started="2026-12-01T00:01:00Z", workflow_id=7)
        push = run_obj(name="Deploy", event="push", started="2026-12-01T00:02:00Z", workflow_id=3)
        got = contexts((lone, []), (other, [job_obj("unit")]), (push, [job_obj("d")]))
        self.assertIn("Deploy", [c["name"] for c in got])

    def test_lone_cancelled_zero_job_run_is_red(self):
        got = contexts((run_obj(name="CI", conclusion="cancelled", started=None), []))
        self.assertEqual((got[0]["state"], got[0]["ts"]), ("red", ""))

    def test_in_progress_run_with_only_finished_jobs_is_pending(self):
        run = run_obj(name="CI", status="in_progress", conclusion=None)
        got = by_name(contexts((run, [job_obj("changes")])))
        self.assertEqual((got["changes"]["state"], got["CI"]["state"]), ("pass", "pend"))
        self.assertEqual(got["CI"]["key"][-1], "CI#run")

    def test_rerun_in_flight_reads_pending(self):
        run = run_obj(name="CI", status="queued", conclusion=None, attempt=2)
        got = contexts((run, [job_obj("unit", status="queued", conclusion=None, started=None)]))
        self.assertEqual([c["state"] for c in got], ["pend"])

    def test_dynamic_runs_are_not_read(self):
        dyn = run_obj(name="Running Copilot Code Review", event="dynamic", conclusion="failure", workflow_id=9)
        ci = run_obj(workflow_id=7)
        pages = runs_pages(dyn, ci)
        self.assertEqual([r["id"] for r in runsread.read_runs(pages)], [ci["id"]])
        got = runsread.run_contexts(pages, {ci["id"]: jobs_pages(job_obj("unit"))})
        self.assertEqual([c["name"] for c in got], ["unit"])

    def test_job_total_counts_jobs_of_read_runs(self):
        a, b = run_obj(), run_obj()
        self.assertEqual(runsread.job_total({a["id"]: jobs_pages(job_obj(), job_obj()), b["id"]: jobs_pages()}), 2)

    def test_malformed_shapes_raise(self):
        for pages in ({"workflow_runs": []}, [{"total_count": 1}], [{"workflow_runs": [{"id": 1}]}], ["x"]):
            with self.assertRaises(runsread.Malformed):
                runsread.read_runs(pages)
        run = run_obj()
        no_attempt = dict(run)
        del no_attempt["run_attempt"]  # the jobs cache is keyed by the attempt: a re-run must not reuse the first one's
        with self.assertRaises(runsread.Malformed):
            runsread.read_runs(runs_pages(no_attempt))
        with self.assertRaises(runsread.Malformed):
            runsread.run_contexts(runs_pages(run), {run["id"]: [{"jobs": [{"name": "x"}]}]})
        with self.assertRaises(runsread.Malformed):
            runsread.run_contexts(runs_pages(run), {})  # a read run whose jobs were not read


class StatusContexts(unittest.TestCase):
    def test_status_total_zero_is_no_context(self):
        self.assertEqual(runsread.status_contexts({"state": "pending", "total_count": 0, "statuses": []}), [])

    def test_status_maps_like_the_rollup(self):
        got = runsread.status_contexts(status_body(rest_status("ci/x", "failure", "2026-12-01T00:00:09Z")))
        self.assertEqual(got, [{"name": "ci/x", "state": "red", "outcome": "red", "required": False,
                                "key": ("status", "ci/x"),
                                "ts": "2026-12-01T00:00:09Z", "suite": None}])
        rollup = prwatch._context(fx.status_ctx("ci/x", "FAILURE"), "n")
        self.assertEqual(got[0]["key"], rollup["key"])

    def test_more_than_listed_is_malformed(self):
        with self.assertRaises(runsread.Malformed):
            runsread.status_contexts({"state": "success", "total_count": 101, "statuses": [rest_status()] * 100})


def required(*checks, known=True):
    return {"known": known, "checks": list(checks)}


class MarkRequired(unittest.TestCase):
    def setUp(self):
        self.ctxs = contexts((run_obj(workflow_id=7), [job_obj("lint"), job_obj("unit")]))

    def test_required_actions_pinned_missing_is_pending_context(self):
        got, missing, unseen = runsread.mark_required(self.ctxs, required(("affected", ACTIONS_APP_ID)), ACTIONS_APP_ID)
        self.assertEqual((missing, unseen), (["affected"], []))
        self.assertEqual(got[-1], {"name": "affected", "state": "pend", "outcome": "pend", "required": True,
                                   "key": ("missing", "affected"),
                                   "ts": "9999", "suite": None})
        k = prwatch._checks(got)
        self.assertEqual((k["kind"], k["pending"], k["all_pending"]), ("required", 1, 1))

    def test_required_actions_pinned_satisfied_by_job(self):
        got, missing, unseen = runsread.mark_required(self.ctxs, required(("lint", ACTIONS_APP_ID)), ACTIONS_APP_ID)
        self.assertEqual((missing, unseen), ([], []))
        self.assertEqual({c["name"]: c["required"] for c in got}, {"lint": True, "unit": False})

    def test_required_actions_pinned_satisfied_by_status(self):
        ctxs = self.ctxs + runsread.status_contexts(status_body(rest_status("deploy")))
        got, missing, unseen = runsread.mark_required(ctxs, required(("deploy", ACTIONS_APP_ID)), ACTIONS_APP_ID)
        self.assertEqual((missing, unseen), ([], []))
        self.assertTrue(by_name(got)["deploy"]["required"])

    def test_required_unpinned_not_seen_is_unseen(self):
        got, missing, unseen = runsread.mark_required(self.ctxs, required(("ext", None), ("unit", None)), ACTIONS_APP_ID)
        self.assertEqual((missing, unseen), ([], ["ext"]))
        self.assertTrue(by_name(got)["unit"]["required"])
        self.assertEqual(len(got), 2)

    def test_required_other_app_with_same_named_job_is_unseen(self):
        got, missing, unseen = runsread.mark_required(self.ctxs, required(("lint", 99)), ACTIONS_APP_ID)
        self.assertEqual((missing, unseen), ([], ["lint"]))
        self.assertFalse(by_name(got)["lint"]["required"])

    def test_actions_id_unknown_makes_pinned_unseen(self):
        got, missing, unseen = runsread.mark_required(self.ctxs, required(("lint", ACTIONS_APP_ID)), None)
        self.assertEqual((missing, unseen), ([], ["lint"]))
        self.assertFalse(any(c["required"] for c in got))

    def test_required_none_marks_nothing(self):
        got, missing, unseen = runsread.mark_required(self.ctxs, None, ACTIONS_APP_ID)
        self.assertEqual((got, missing, unseen), (self.ctxs, [], []))

    def test_run_context_does_not_satisfy_a_required_check(self):
        ctxs = contexts((run_obj(name="lint", status="queued", conclusion=None, started=None), []))
        got, missing, _unseen = runsread.mark_required(ctxs, required(("lint", ACTIONS_APP_ID)), ACTIONS_APP_ID)
        self.assertEqual(missing, ["lint"])

    def test_input_list_is_not_changed(self):
        before = [dict(c) for c in self.ctxs]
        runsread.mark_required(self.ctxs, required(("lint", ACTIONS_APP_ID), ("x", ACTIONS_APP_ID)), ACTIONS_APP_ID)
        self.assertEqual(self.ctxs, before)


class Invisible(unittest.TestCase):
    def test_invisible_counts_and_unknown(self):
        self.assertEqual(runsread.invisible(5, 4), 1)
        self.assertEqual(runsread.invisible(None, 4), "?")
        self.assertEqual(runsread.invisible(3, 4), -1)
        self.assertEqual(runsread.invisible(0, 0), 0)


if __name__ == "__main__":
    unittest.main()
