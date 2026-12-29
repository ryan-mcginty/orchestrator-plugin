"""Tests for the reads an open merge question is judged by: each check's outcome, the contexts of any commit and the
merge facts (orchlib.prwatch). Nothing here calls the real `gh`."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import prwatch, runsread
import prwatchfix as fx
from prwatchfix import Handler, check_run, core, status_ctx


def outcomes(*contexts):
    return prwatch.read_core(fx.REPO, 1, Handler({"core": [core(contexts=list(contexts))]}))["checks"]["all_outcomes"]


def by_name(rows):
    return {key[-1]: outcome for key, outcome, _ in rows}


class OutcomeTests(unittest.TestCase):
    def test_each_conclusion(self):
        rows = [("SUCCESS", "success"), ("NEUTRAL", "neutral"), ("SKIPPED", "skipped"), (None, "pend")]
        rows += [(c, "red") for c in runsread.RED]
        for conclusion, want in rows:
            got = outcomes(check_run("x", conclusion=conclusion))
            self.assertEqual(by_name(got), {"x": want}, conclusion)

    def test_each_status_state(self):
        for state, want in (("SUCCESS", "success"), ("FAILURE", "red"), ("ERROR", "red"), ("PENDING", "pend"),
                            ("EXPECTED", "pend")):
            self.assertEqual(by_name(outcomes(status_ctx("s", state))), {"s": want}, state)

    def test_mixed_legs_take_the_weakest(self):
        order = ["SUCCESS", "NEUTRAL", "SKIPPED", "FAILURE", None]
        want = ["success", "neutral", "skipped", "red", "pend"]
        for i, weaker in enumerate(order):
            for stronger, _ in zip(order[:i + 1], want):
                got = outcomes(check_run("leg", conclusion=weaker, suite="S"),
                               check_run("leg", conclusion=stronger, suite="S"))
                self.assertEqual(by_name(got), {"leg": want[i]}, (weaker, stronger))

    def test_a_row_says_whether_any_leg_passed(self):
        for legs, want in ((("SUCCESS", "SKIPPED"), ["skipped", True]), (("SKIPPED", "SKIPPED"), ["skipped", False]),
                           (("NEUTRAL", "FAILURE"), ["red", False])):
            got = outcomes(*[check_run("leg", conclusion=c, suite="S") for c in legs])
            self.assertEqual([row[1:] for row in got], [want], legs)

    def test_two_apps_sharing_a_name_stay_two_keys(self):
        got = outcomes(check_run("x", app="one", workflow=None),
                       check_run("x", app="two", workflow=None, conclusion="SKIPPED"))
        self.assertEqual([(key[1], o) for key, o, _ in got], [("one", "success"), ("two", "skipped")])

    def test_a_fallback_read_carries_all_outcomes(self):
        runs = fx.runs_pages(fx.run_obj(run_id=1))
        h = Handler({"runs": [runs], "jobs": [fx.jobs_pages(fx.job_obj("a", conclusion="skipped"),
                                                            fx.job_obj("b", status="in_progress", conclusion=None))],
                     "status": [fx.status_body(fx.rest_status("s", "failure"))], "rules": [[[]]],
                     "branch": [{"protected": False}]})
        prwatch.reset_caches()
        checks = prwatch.runs_checks(fx.REPO, fx.HEAD, "main", 3, "PENDING", h)
        self.assertEqual(by_name(checks["all_outcomes"]), {"a": "skipped", "b": "pend", "s": "red"})


class ContextsOfTests(unittest.TestCase):
    def test_pages_from_an_empty_cursor(self):
        h = Handler({"ctx": [fx.contexts_page([check_run("a")], has_next=True, cursor="C1"),
                             fx.contexts_page([check_run("b", conclusion="SKIPPED")])]})
        got = prwatch.contexts_of(fx.REPO, 4, fx.OLD, h)
        self.assertEqual(by_name(got), {"a": "success", "b": "skipped"})
        first, second = [argv for _, argv in h.calls]
        self.assertIn("after=", first)
        self.assertIn("after=C1", second)
        for argv in (first, second):
            self.assertIn("oid=" + fx.OLD, argv)

    def test_a_commit_not_served(self):
        h = Handler({"ctx": [{"data": {"repository": {"object": None}}}]})
        with self.assertRaises(prwatch.ParseFail) as cm:
            prwatch.contexts_of(fx.REPO, 4, fx.OLD, h)
        self.assertEqual(cm.exception.detail, "commit %s is not served" % fx.OLD[:7])

    def test_a_commit_gone_on_a_later_page(self):
        h = Handler({"ctx": [fx.contexts_page([check_run("a")], has_next=True, cursor="C1"),
                             {"data": {"repository": {"object": None}}}]})
        with self.assertRaises(prwatch.ParseFail):
            prwatch.contexts_of(fx.REPO, 4, fx.OLD, h)

    def test_no_rollup_is_no_checks(self):
        h = Handler({"ctx": [{"data": {"repository": {"object": {"statusCheckRollup": None}}}}]})
        self.assertEqual(prwatch.contexts_of(fx.REPO, 4, fx.OLD, h), [])


class MergeFactsTests(unittest.TestCase):
    def read(self, *pages):
        h = Handler({"merge": list(pages)})
        return prwatch.merge_facts(fx.REPO, 4, h), h

    def test_facts(self):
        got, h = self.read(fx.merge_page(title="t", body="b\r\n", comments=[(9, "2026-12-01T00:00:05Z", "u")],
                                         reviews=[(1, "APPROVED", "2026-12-01T00:00:00Z", "r")]))
        self.assertEqual(got, {"head": fx.HEAD, "draft": False, "title": "t", "body": "b\r\n",
                               "comment": {"id": 9, "at": "2026-12-01T00:00:05Z", "login": "u"},
                               "comments": [{"id": 9, "at": "2026-12-01T00:00:05Z", "login": "u"}],
                               "more_comments": False,
                               "reviews": [{"id": 1, "state": "APPROVED", "at": "2026-12-01T00:00:00Z",
                                            "login": "r", "bot": False}]})
        query = " ".join(h.calls[0][1])
        self.assertIn("orderBy:{field:UPDATED_AT,direction:DESC}", query)
        self.assertIn("comments(first:20,", query)
        self.assertIn("direction:DESC}){pageInfo{hasNextPage} nodes{databaseId updatedAt author{login}}}", query)

    def test_every_comment_of_the_page_newest_first(self):
        got, _ = self.read(fx.merge_page(comments=[(10, "2026-12-01T00:00:09Z", "v"),
                                                   (9, "2026-12-01T00:00:05Z", "u")]))
        self.assertEqual(got["comments"], [{"id": 10, "at": "2026-12-01T00:00:09Z", "login": "v"},
                                           {"id": 9, "at": "2026-12-01T00:00:05Z", "login": "u"}])
        self.assertEqual(got["comment"], got["comments"][0])

    def test_more_comments_is_the_comments_flag_not_the_reviews(self):
        got, _ = self.read(fx.merge_page(more_comments=True))
        self.assertTrue(got["more_comments"])
        got, _ = self.read(fx.merge_page(has_next=True, cursor="C1"), fx.merge_page(more_comments=True))
        self.assertFalse(got["more_comments"])

    def test_the_first_page_s_comments_are_kept(self):
        got, _ = self.read(
            fx.merge_page(comments=[(9, "2026-12-01T00:00:05Z", "u")], has_next=True, cursor="C1"),
            fx.merge_page(comments=[(10, "2026-12-01T00:00:09Z", "v")]))
        self.assertEqual([c["id"] for c in got["comments"]], [9])

    def test_comments_without_page_info_is_a_parse_fail(self):
        page = fx.merge_page()
        del page["data"]["repository"]["pullRequest"]["comments"]["pageInfo"]
        with self.assertRaises(prwatch.ParseFail):
            self.read(page)

    def test_a_bot_review_is_told_apart(self):
        got, _ = self.read(fx.merge_page(reviews=[(1, "APPROVED", "2026-12-01T00:00:00Z", "b"),
                                                  (2, "APPROVED", "2026-12-01T00:00:00Z", None)], bots=("b",)))
        self.assertEqual([r["bot"] for r in got["reviews"]], [True, False])

    def test_no_comment_and_a_deleted_author(self):
        got, _ = self.read(fx.merge_page(reviews=[(1, "COMMENTED", "2026-12-01T00:00:00Z", None)]))
        self.assertIsNone(got["comment"])
        self.assertIsNone(got["reviews"][0]["login"])

    def test_two_review_pages_a_dismissed_and_a_pending_one(self):
        got, h = self.read(
            fx.merge_page(reviews=[(1, "DISMISSED", "2026-12-01T00:00:00Z", "r")], has_next=True, cursor="C1"),
            fx.merge_page(reviews=[(2, "PENDING", "2026-12-01T00:00:01Z", "r"),
                                   (3, "COMMENTED", "2026-12-01T00:00:02Z", "s")]))
        self.assertEqual([(r["id"], r["state"]) for r in got["reviews"]], [(1, "DISMISSED"), (3, "COMMENTED")])
        self.assertIn("after=C1", h.calls[1][1])

    def test_more_pages_than_the_bound(self):
        with self.assertRaises(prwatch.ParseFail):
            self.read(fx.merge_page(has_next=True, cursor="C"))

    def test_a_missing_field_is_a_parse_fail(self):
        for key in ("headRefOid", "isDraft", "title", "body", "comments", "reviews"):
            page = fx.merge_page()
            del page["data"]["repository"]["pullRequest"][key]
            with self.assertRaises(prwatch.ParseFail, msg=key):
                self.read(page)


if __name__ == "__main__":
    unittest.main()
