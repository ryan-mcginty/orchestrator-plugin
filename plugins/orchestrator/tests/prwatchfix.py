"""Builders and a `run` seam for the orch-pr-watch tests. Shapes follow the real responses captured on 2026-11-20 and
2026-11-23 (tests/fixtures/prwatch/), with owner/repo/logins/oids anonymised. Required-check, merge-queue and fork
shapes are SYNTHETIC and unvalidated (this repo has none)."""
import copy
import itertools
import json
import os
import subprocess
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegh

FIX = os.path.join(HERE, "fixtures", "prwatch")
REPO = "example-org/example-repo"
HEAD = "a" * 40
OLD = "b" * 40
BASE = "c" * 40
_SUITES = itertools.count(1)


def load(name):
    with open(os.path.join(FIX, name)) as fh:
        return json.load(fh)


def envelope(pr):
    return {"data": {"repository": {"pullRequest": pr}}}


def check_run(name="build", status="COMPLETED", conclusion="SUCCESS", required=False, started="2026-12-01T00:00:00Z",
              workflow="CI", event="pull_request", workflow_id=None, app=None, no_app=False, no_id=False,
              suite=None):
    """`started=None` is a queued run; `workflow=None` a check from a non-Actions app (no workflowRun). `workflow` is the
    label of a workflow file; its id is `workflow_id`, else a hash of the label (two labels, two files); `no_id` makes the
    id null. `app` defaults to the Actions app for a workflow run; `no_app` writes a null app. `suite` is the check
    suite's node id: same-named jobs of one workflow run share one; by default every call gets its own, so two calls of
    one key read as a superseded run.
    The shape (startedAt, checkSuite.{id, app.slug, workflowRun.{event, workflow.{databaseId, name}}}) was read live
    on 2026-12-05; `checkSuite.id` on 2026-12-05/06."""
    wid = None if no_id else workflow_id if workflow_id is not None else zlib.crc32((workflow or "").encode())
    run = None if workflow is None else {"event": event, "workflow": {"databaseId": wid, "name": workflow}}
    slug = app or ("github-actions" if workflow is not None else "example-app")
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion, "isRequired": required,
            "startedAt": started, "checkSuite": {"id": suite if suite is not None else "CS_%d" % next(_SUITES),
                                                 "app": None if no_app else {"slug": slug}, "workflowRun": run}}


def superseded_pr_meta():
    """A head's rollup as read live on 2026-12-05: a title edit and a body edit seconds apart cancelled two runs of the
    PR-metadata check before a third passed. Times are `startedAt` (the runs completed seconds later)."""
    day = "2026-12-05T"
    rows = [("pr-meta", "CANCELLED", "04:33:06Z", "PR meta", True), ("pr-meta", "CANCELLED", "04:33:10Z", "PR meta", True),
            ("changes", "SUCCESS", "04:33:08Z", "CI", False), ("pr-meta", "SUCCESS", "04:33:15Z", "PR meta", True),
            ("unit-linux", "SUCCESS", "04:33:08Z", "CI", True), ("lane-linux", "SUCCESS", "04:33:08Z", "CI", True),
            ("leak", "SUCCESS", "04:33:08Z", "CI", True), ("unit-macos", "SUCCESS", "04:33:16Z", "CI", True),
            ("lane-macos", "SUCCESS", "04:33:16Z", "CI", True), ("acceptance", "SUCCESS", "04:33:16Z", "CI", False),
            ("release", "SKIPPED", "04:41:27Z", "CI", False)]
    suites = {}  # live, each pr-meta run is its own suite and every CI context shares one
    return [check_run(n, conclusion=c, started=day + t, workflow=w, required=r,
                      suite=suites.setdefault(("CI" if w == "CI" else "pr-meta", t if w != "CI" else ""), "CS_PM%d" % len(suites)))
            for n, c, t, w, r in rows]


def status_ctx(name="ci/x", state="SUCCESS", required=False, created="2026-12-01T00:00:00Z"):
    return {"__typename": "StatusContext", "context": name, "state": state, "isRequired": required, "createdAt": created}


def rollup(contexts, has_next=False, cursor=None, total=None):
    return {"state": "PENDING", "contexts": {"totalCount": len(contexts) if total is None else total,
                                             "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                                             "nodes": contexts}}


def comment(cid, body="hello", typename="User", login="example-user", author=True):
    return {"databaseId": cid, "body": body,
            "author": {"__typename": typename, "login": login} if author else None}


def core(**kw):
    """A core response. Overrides: any PR key by name, plus contexts=[...] (None: no rollup), threads=[bool resolved],
    comments=[...], requests=[(login, iso, typename)], commits=[oids], queue=[("added"|"removed", iso)]."""
    ctxs = kw.pop("contexts", None)
    threads = kw.pop("threads", [])
    comments = kw.pop("comments", [])
    requests = kw.pop("requests", [])
    commits = kw.pop("commits", [HEAD])
    queue = kw.pop("queue", [])
    head = kw.get("headRefOid", HEAD)
    pr = {"state": "OPEN", "mergedAt": None, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
          "reviewDecision": None, "headRefOid": head, "headRefName": "feat/example", "headRepository":
          {"nameWithOwner": REPO}, "author": {"login": "example-user", "__typename": "User"},
          "baseRefName": "main", "baseRefOid": BASE, "baseRef": {"target": {"oid": BASE}}, "mergeQueueEntry": None}
    pr.update(kw)
    pr["commits"] = {"totalCount": len(commits), "nodes": [{"commit": {"oid": o}} for o in commits]}
    pr["head"] = {"nodes": [{"commit": {"oid": head, "statusCheckRollup": None if ctxs is None else rollup(ctxs)}}]}
    pr["reviewThreads"] = {"pageInfo": {"hasNextPage": False, "endCursor": None},
                           "nodes": [{"isResolved": r} for r in threads]}
    pr["comments"] = {"nodes": comments}
    def reviewer(login, typename, slug):
        if typename != "Team":
            return {"__typename": typename, "login": login}
        who = {"__typename": "Team", "name": login}
        if slug:
            who["slug"] = slug
        return who

    # a request is (login, iso, typename="Bot", slug=None); for a Team `login` is its display name
    pr["rr"] = {"nodes": [{"__typename": "ReviewRequestedEvent", "createdAt": at,
                           "requestedReviewer": reviewer(login, typename, slug)}
                          for (login, at, typename, slug) in [(r + ("Bot", None)[len(r) - 2:])[:4] for r in requests]]}
    names = {"added": "AddedToMergeQueueEvent", "removed": "RemovedFromMergeQueueEvent"}
    pr["mq"] = {"nodes": [{"__typename": names[k], "createdAt": at} for k, at in queue[-1:]]}
    return envelope(pr)


def contexts_page(contexts, oid=HEAD, has_next=False, cursor=None):
    return {"data": {"repository": {"object": {"statusCheckRollup": rollup(contexts, has_next, cursor)}}}}


def threads_page(resolved, has_next=False, cursor=None, head=HEAD):
    return envelope({"headRefOid": head, "reviewThreads": {"pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                                                           "nodes": [{"isResolved": r} for r in resolved]}})


def review(rid, login="copilot-pull-request-reviewer[bot]", state="COMMENTED", commit=HEAD, at="2026-11-23T10:00:00Z",
           body="x" * 100, utype="Bot"):
    return {"id": rid, "user": None if login is None else {"login": login, "type": utype}, "state": state,
            "commit_id": commit, "submitted_at": at, "body": body}


def activity_row(after, ts, typ="push", before=OLD, ref="refs/heads/feat/example"):
    return {"id": 1, "ref": ref, "before": before, "after": after, "timestamp": ts, "activity_type": typ,
            "actor": {"login": "example-user"}}


def default_script():
    return {"core": [core()], "activity": [[activity_row(HEAD, "2026-11-23T09:00:00Z")]], "reviews": [[[]]]}


class Handler:
    """A `run` seam: records every call, answers from the script (fakegh semantics)."""

    def __init__(self, script=None):
        self.script = copy.deepcopy(script if script is not None else default_script())
        self.calls = []
        self.counts = {}

    def kinds(self):
        return [k for k, _ in self.calls]

    def __call__(self, argv, **kw):
        kind = fakegh.classify(argv)
        self.calls.append((kind, list(argv)))
        i = self.counts.get(kind, 0)
        self.counts[kind] = i + 1
        rc, out, err = fakegh.respond(self.script, kind, i)
        return subprocess.CompletedProcess(argv, rc, out, err)


class Sleeper:
    def __init__(self):
        self.calls = []

    def __call__(self, s):
        self.calls.append(s)
