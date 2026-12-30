"""Read a GitHub PR as facts pinned to a head (orch-pr-watch's read layer).

Three calls per read (core GraphQL, branch activity, reviews), strict parsing, and no verdicts: a field the query asks
for that is absent is a ParseFail, a failed `gh` call is a GhFail, and neither is ever read as a state. Only `mergedAt`
means merged. `gh` stdout is the data. On a failing call stdout (parsed, never searched as text), stderr and the exit code
classify the failure: a permanent one (`GhPermanentFail`: bad credentials, no access) ends a watch, any other is retried.

When the token may read the PR but not its check runs (`ChecksRefused`), the checks are read from Actions workflow runs,
their jobs and the commit's statuses instead (`runs_checks`, mapped by `runsread`), and the read says so (`src`).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from urllib.parse import quote

from . import branchrules, ghrun, roster, runsread
from .prwatchstate import age as age_text, epoch as _epoch

GH_TIMEOUT = 30
REREAD_SPACING = 15
REREAD_CAP = 60
QUEUE_WAIT = 20
MAX_PAGES = 10
RED, PASSING, STATUS_RED = runsread.RED, runsread.PASSING, runsread.STATUS_RED
MAX_RUNS = 50  # runs on one head the fallback reads: keeps a cold read under 60 calls
RULES_TTL = 600  # seconds a base branch's required checks are reused within one process


class GhFail(Exception):
    """A `gh` call failed (not installed, timed out, non-zero exit, not JSON): the read says nothing about the PR."""

    not_installed = False  # set on the instance when `gh` itself could not be started
    needs_confirm = False  # a permanent failure that is confirmed by a second read even on the first read (see _permanent)

    def __init__(self, detail, stdout=None):
        Exception.__init__(self, detail)
        self.detail = detail
        self.stdout = stdout


class GhPermanentFail(GhFail):
    """A `gh` call failed in a way retrying won't fix: the credentials can't read this repo (401, 403 without a rate
    limit, missing scopes, SAML enforcement, REST 404, gh's authentication-required exit 4)."""


class ChecksRefused(GhFail):
    """The PR read, but the token may not read its check runs: every error of the answer is a refusal on the rollup's
    contexts (`checks_refused`). `read_pr` confirms it once and reads the checks from Actions instead; it never ends a
    watch."""


class ParseFail(Exception):
    """The response lacks a field the query asked for, or the PR does not exist."""

    def __init__(self, detail):
        Exception.__init__(self, detail)
        self.detail = detail


def _is_control(c):
    return ord(c) < 32 or 0x7F <= ord(c) < 0xA0


def valid_expect(name):
    """True for an `--expect` value: a check name, with no control character."""
    return bool(name.strip()) and not any(_is_control(c) for c in name)


def clean(text, limit=60):
    """Text from the forge, safe for one line: control characters and whitespace become `_`, cut to `limit`."""
    text = "" if text is None else str(text)
    return "".join("_" if c.isspace() or _is_control(c) else c for c in text)[:limit]


AUTH_REQUIRED_EXIT = 4  # `gh help exit-codes`: "If a command requires authentication, the exit code will be 4"
_STATUS_LINE = re.compile(r"^gh: .+ \(HTTP (401|403|404)\)\s*$", re.MULTILINE)  # a message is required: `gh: HTTP 403` is not it
_PERMANENT_PHRASES = ("has not been granted the required scopes", "SAML enforcement")


def _permanent(rc, stderr, body):
    """None, "hard" or "soft" for a failing exit. Called only after NOT_FOUND and the rate-limit test. stdout is read only
    as parsed JSON: `errors[].type`, and a REST body's top-level `status` (a slurped list is unwrapped).
    "hard": no retry will help (exit 4, 401, 403, missing scopes, SAML enforcement). "soft": permanent, but also what a
    just-opened PR can answer for a moment (a REST 404, a per-field FORBIDDEN), so the watch confirms it with a second
    read even on its first read. Any hard signal beats a soft one."""
    hard = soft = False
    for m in _STATUS_LINE.finditer(stderr):
        hard, soft = hard or m.group(1) != "404", soft or m.group(1) == "404"
    hard = hard or rc == AUTH_REQUIRED_EXIT or any(p in stderr for p in _PERMANENT_PHRASES)
    for obj in ghrun._bodies(body):
        errors = obj.get("errors")
        if isinstance(errors, list):
            for e in errors:
                kind = e.get("type") if isinstance(e, dict) else None
                hard, soft = hard or kind == "INSUFFICIENT_SCOPES", soft or kind == "FORBIDDEN"
        else:
            status = str(obj.get("status"))
            hard, soft = hard or status in ("401", "403"), soft or status == "404"
    return "hard" if hard else "soft" if soft else None


_REFUSED_PREFIX = "Resource not accessible by"  # GitHub's wording for a token's permission gap ("by personal access token")


def checks_refused(body):
    """True when a failing GraphQL answer refused only the check rollup: the PR (or the contexts page's commit) is in
    `data`, and every error is on a path through `statusCheckRollup`, typed FORBIDDEN or worded as a token's permission
    gap. A refusal of the PR itself, a mixed error list, or no body at all is not one."""
    data = body.get("data") if isinstance(body, dict) else None
    repo = data.get("repository") if isinstance(data, dict) else None
    if not isinstance(repo, dict) or not (isinstance(repo.get("pullRequest"), dict) or isinstance(repo.get("object"), dict)):
        return False
    errors = body.get("errors")
    if not isinstance(errors, list) or not errors:
        return False
    for e in errors:
        path = e.get("path") if isinstance(e, dict) else None
        if not isinstance(path, list) or "statusCheckRollup" not in path:
            return False
        message = e.get("message")
        if e.get("type") != "FORBIDDEN" and not (isinstance(message, str) and message.startswith(_REFUSED_PREFIX)):
            return False
    return True


def gh_json(argv, run, env=None):
    """One `gh` call; stdout parsed as JSON. On a failing exit, in this order: NOT_FOUND is a ParseFail; a rate limit is
    a plain GhFail (retry); a refusal of the check rollup alone is a ChecksRefused (see `checks_refused`); a permanent
    failure (see `_permanent`) is a GhPermanentFail; anything else, a timeout, a missing `gh` and unparsable output are
    plain GhFails (retry). Classified on the raw text, before `clean()`."""
    proc, why = ghrun.run_gh(run, os.environ if env is None else env, argv, GH_TIMEOUT)
    if proc is None:
        exc = GhFail(why)
        exc.not_installed = why == ghrun.NOT_FOUND
        raise exc
    out = proc.stdout or ""
    if proc.returncode != 0:
        try:
            body = json.loads(out)
        except ValueError:
            body = None
        errors = body.get("errors") if isinstance(body, dict) else None
        if isinstance(errors, list) and any(isinstance(e, dict) and e.get("type") == "NOT_FOUND" for e in errors):
            raise ParseFail("no such PR")
        raw = (proc.stderr or "").strip()
        detail = clean(raw, 200) or "gh exit %d" % proc.returncode
        rate = ghrun.rate_limited(raw, body)
        if not rate and checks_refused(body):
            raise ChecksRefused(detail, out)
        kind = None if rate else _permanent(proc.returncode, raw, body)
        if kind:
            exc = GhPermanentFail(detail, out)
            exc.needs_confirm = kind == "soft"
            raise exc
        raise GhFail(detail, out)
    try:
        return json.loads(out)
    except ValueError:
        raise GhFail("not JSON")


def need(obj, key, path):
    if not isinstance(obj, dict) or key not in obj:
        raise ParseFail("%s.%s" % (path, key) if path else key)
    return obj[key]


_QUEUE = ("mq:timelineItems(itemTypes:[ADDED_TO_MERGE_QUEUE_EVENT,REMOVED_FROM_MERGE_QUEUE_EVENT],last:1)"
          "{nodes{__typename ... on AddedToMergeQueueEvent{createdAt} ... on RemovedFromMergeQueueEvent{createdAt}}}")
_NO_QUEUE = "mq:timelineItems(itemTypes:[REVIEW_REQUESTED_EVENT],last:0){nodes{__typename}}"
_NODE = ("nodes{__typename ... on CheckRun{name status conclusion startedAt checkSuite{id app{slug} workflowRun{event "
         "workflow{databaseId name}}} isRequired(pullRequestNumber:$n)} ... on StatusContext{context state createdAt "
         "isRequired(pullRequestNumber:$n)}}")
_CORE = (
    "query($owner:String!,$repo:String!,$n:Int!){repository(owner:$owner,name:$repo){pullRequest(number:$n){"
    " state mergedAt mergeable mergeStateStatus reviewDecision headRefOid headRefName"
    " headRepository{nameWithOwner} author{login __typename}"
    " baseRefName baseRefOid baseRef{target{oid}} mergeQueueEntry{state}"
    " commits(last:100){totalCount nodes{commit{oid}}}"
    " %(head)s"
    " reviewThreads(first:100){pageInfo{hasNextPage endCursor} nodes{isResolved}}"
    " comments(last:100){nodes{databaseId body author{__typename login}}}"
    " rr:timelineItems(itemTypes:[REVIEW_REQUESTED_EVENT],last:50){nodes{__typename ... on ReviewRequestedEvent{"
    "createdAt requestedReviewer{__typename ... on User{login} ... on Bot{login} ... on Team{slug name} ... on Mannequin{login}}}}}"
    " %(queue)s }}}")
# What the core query reads of the head commit's checks: every context ("full"), the rollup's state and count only
# ("lite", when the contexts are refused), or nothing ("bare", when even those are).
_HEADS = {"full": ("head:commits(last:1){nodes{commit{oid statusCheckRollup{state contexts(first:100){totalCount"
                   " pageInfo{hasNextPage endCursor} " + _NODE + "}}}}}"),
          "lite": "head:commits(last:1){nodes{commit{oid statusCheckRollup{state contexts{totalCount}}}}}",
          "bare": "head:commits(last:1){nodes{commit{oid}}}"}
CORE_QUERIES = {(mode, q): _CORE % {"head": head, "queue": queue} for mode, head in _HEADS.items()
                for q, queue in ((True, _QUEUE), (False, _NO_QUEUE))}
CORE_QUERY = CORE_QUERIES[("full", True)]
CORE_QUERY_NO_QUEUE = CORE_QUERIES[("full", False)]
CONTEXTS_QUERY = (
    "query($owner:String!,$repo:String!,$oid:GitObjectID!,$n:Int!,$after:String!){repository(owner:$owner,name:$repo){"
    "object(oid:$oid){... on Commit{statusCheckRollup{contexts(first:100,after:$after){totalCount "
    "pageInfo{hasNextPage endCursor} " + _NODE + "}}}}}}")
NEWEST_COMMENTS = 20  # how many comments a merge question is judged on: one page, never paged
MERGE_QUERY = (
    "query($owner:String!,$repo:String!,$n:Int!,$after:String!){repository(owner:$owner,name:$repo){"
    "pullRequest(number:$n){headRefOid isDraft title body "
    "comments(first:%d,orderBy:{field:UPDATED_AT,direction:DESC}){pageInfo{hasNextPage} "
    "nodes{databaseId updatedAt author{login}}} " % NEWEST_COMMENTS +
    "reviews(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{databaseId state updatedAt "
    "author{__typename login}}}}}}")
THREADS_QUERY = (
    "query($owner:String!,$repo:String!,$n:Int!,$after:String!){repository(owner:$owner,name:$repo){"
    "pullRequest(number:$n){headRefOid reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor} "
    "nodes{isResolved}}}}}")


class _Moved(Exception):
    def __init__(self, detail="head moved while paging"):
        Exception.__init__(self, detail)
        self.detail = detail


def _graphql(repo, n, run, env, query, extra=()):
    owner, name = repo.split("/", 1)
    argv = ["api", "graphql", "-f", "owner=" + owner, "-f", "repo=" + name, "-F", "n=%d" % n]
    for k, v in extra:
        argv += ["-f", "%s=%s" % (k, v)]
    argv += ["-f", "query=" + query]
    return gh_json(argv, run, env)


def _pull_request(data, path="pullRequest"):
    repo = ((data or {}).get("data") or {}).get("repository") if isinstance(data, dict) else None
    pr = repo.get("pullRequest") if isinstance(repo, dict) else None
    if not isinstance(pr, dict):
        raise ParseFail("no such PR")
    return pr


def _context(node, path):
    """One context with its dedupe `key` and sort `ts`. The forge lists every run's context for a head, so a superseded
    run shows up beside the newer one (see `_dedupe`). The key is the app, the workflow file (its id, else its
    name), the event and the check name, so a superseded run of one check collapses and two checks of two
    workflow files or two apps that share a name do not. The key is stored in the baseline as `red_keys`: changing its
    shape re-fires every acknowledged red once. An Actions check also carries its check suite (`suite`): the same-named
    jobs of one workflow run share one, a superseded run is another, and a re-run attempt reuses it (the forge lists only
    the latest attempt's check runs; see `_dedupe`)."""
    typename = need(node, "__typename", path)
    if typename == "CheckRun":
        for key in ("name", "status", "conclusion", "isRequired", "startedAt", "checkSuite"):
            need(node, key, path)
        state = runsread.check_state(node["conclusion"])
        suite_path = path + ".checkSuite"
        suite = node["checkSuite"]
        app = need(suite, "app", suite_path)  # null for a check posted without an app
        app = "-" if app is None else need(app, "slug", suite_path + ".app")
        sid = need(suite, "id", suite_path)
        run = need(suite, "workflowRun", suite_path)  # null for a check from a non-Actions app
        if run is None:
            workflow = event = "-"
            sid = None  # a non-Actions app may re-run into the same suite (not probed): newest wins
        else:
            run_path = suite_path + ".workflowRun"
            event = need(run, "event", run_path)
            wf = need(run, "workflow", run_path)
            wid, wname = need(wf, "databaseId", run_path + ".workflow"), need(wf, "name", run_path + ".workflow")
            workflow = "id:%s" % wid if wid is not None else "name:%s" % wname  # the id is nullable, the name is not
        return {"name": node["name"], "state": state, "outcome": runsread.check_outcome(node["conclusion"]),
                "required": bool(node["isRequired"]),
                "key": ("run", app, workflow, event, node["name"]), "ts": _ts(node["startedAt"], state),
                "suite": sid}
    if typename == "StatusContext":
        for key in ("context", "state", "isRequired", "createdAt"):
            need(node, key, path)
        state = runsread.status_state(node["state"])
        return {"name": node["context"], "state": state, "outcome": runsread.status_outcome(node["state"]),
                "required": bool(node["isRequired"]),
                "key": ("status", node["context"]), "ts": _ts(node["createdAt"], state), "suite": None}
    raise ParseFail("%s.__typename=%s" % (path, typename))


_ts = runsread.ts


_WORST = ("pass", "red", "pend")
_WEAKEST = ("success", "neutral", "skipped", "red", "pend")  # later is weaker


def _dedupe(contexts):
    """One context per key. The newest by `ts` picks the run (a tie keeps the later node), so a superseded run collapses.
    When the winner has a `suite` (an Actions run), every context of its key in that suite is a sibling leg of one run
    (same-named jobs), and the survivor takes the reduced state: any pending leg is pending, else any red leg is red.
    Its `outcome` is the weakest of the legs', by `_WEAKEST`, and `passed` says whether any leg succeeded.
    A key that is part red and part pending reads pending until the pending leg settles, so arming in that window
    acknowledges nothing for it. A sibling leg that is required makes the check required. Survivors keep the order they
    were listed in."""
    newest, legs = {}, {}
    for i, c in enumerate(contexts):
        cur = newest.get(c["key"])
        if cur is None or c["ts"] >= contexts[cur]["ts"]:
            newest[c["key"]] = i
        if c["suite"] is not None:
            legs.setdefault((c["key"], c["suite"]), []).append(c)
    keep = set(newest.values())
    out = []
    for i, c in enumerate(contexts):
        if i in keep:
            group = legs.get((c["key"], c["suite"]), [c])
            out.append(dict(c, state=max((g["state"] for g in group), key=_WORST.index),
                            passed=any(g["outcome"] == "success" for g in group),
                            outcome=max((g["outcome"] for g in group), key=_WEAKEST.index),
                            required=any(g["required"] for g in group)))
    return out


def _checks(contexts):
    """Counts for the required contexts when any exist (kind `required`), else for all; `all_*` always cover every
    deduplicated context, required or not (what a CI wait and check-in judge)."""
    contexts = _dedupe(contexts)
    states = [c["state"] for c in contexts]
    ordered = [c for c in contexts if c["required"]] + [c for c in contexts if not c["required"]]
    all_part = {"all_total": len(contexts), "all_passing": states.count("pass"), "all_pending": states.count("pend"),
                "all_failing": states.count("red"), "all_red": [c["name"] for c in ordered if c["state"] == "red"],
                "all_pend": [c["name"] for c in ordered if c["state"] == "pend"],
                "all_names": sorted((c["name"], c["state"]) for c in contexts),
                "all_required": sorted({c["name"] for c in contexts if c["required"]}),
                "all_outcomes": sorted([c["key"], c["outcome"], c["passed"]] for c in contexts)}
    if not contexts:
        return dict({"kind": "none", "total": 0, "passing": 0, "pending": 0, "failing": 0, "red": [], "red_keys": []},
                    **all_part)
    required = [c for c in contexts if c["required"]]
    kind, counted = ("required", required) if required else ("all", contexts)
    return dict({"kind": kind, "total": len(counted), "passing": sum(c["state"] == "pass" for c in counted),
                 "pending": sum(c["state"] == "pend" for c in counted), "failing": sum(c["state"] == "red" for c in counted),
                 "red": [c["name"] for c in counted if c["state"] == "red"],
                 "red_keys": [c["key"] for c in counted if c["state"] == "red"]}, **all_part)


def _page_info(conn, path):
    info = need(conn, "pageInfo", path)
    return need(info, "hasNextPage", path + ".pageInfo"), need(info, "endCursor", path + ".pageInfo")


def _rollup_fields(roll):
    """The rollup's own `state` and context count, read off any mode but "bare" (a head with no rollup: count 0)."""
    if roll is None:
        return 0, None
    return need(need(roll, "contexts", "statusCheckRollup"), "totalCount", "statusCheckRollup.contexts"), \
        need(roll, "state", "statusCheckRollup")


def _commit_object(repo, n, oid, after, run, env):
    """The commit `oid` with its rollup's contexts after the cursor `after`, or None when GitHub serves no such commit."""
    body = _graphql(repo, n, run, env, CONTEXTS_QUERY, (("oid", oid), ("after", after)))
    return need(need(need(body, "data", ""), "repository", "data"), "object", "data.repository")


def _all_contexts(repo, n, oid, conn, path, run, env):
    """The contexts of `conn` (one page of `oid`'s, at `path`) and of its later pages. A commit gone between pages is a
    `_Moved`."""
    contexts = [_context(x, path + ".nodes") for x in need(conn, "nodes", path)]
    more, cursor = _page_info(conn, path)
    pages = 1
    while more:
        if pages >= MAX_PAGES:
            raise ParseFail("more than 1000 contexts")
        obj = _commit_object(repo, n, oid, cursor, run, env)
        if obj is None:
            raise _Moved()
        conn = need(need(obj, "statusCheckRollup", "object"), "contexts", "object.statusCheckRollup")
        contexts += [_context(x, "contexts.nodes") for x in need(conn, "nodes", "contexts")]
        more, cursor = _page_info(conn, "contexts")
        pages += 1
    return contexts


def contexts_of(repo, n, oid, run, env=None):
    """`_checks`'s `all_outcomes` of any commit, the PR's head or not (`n` is what `isRequired` is asked against)."""
    gone = "commit %s is not served" % oid[:7]
    obj = _commit_object(repo, n, oid, "", run, env)
    if obj is None:
        raise ParseFail(gone)
    roll = need(obj, "statusCheckRollup", "object")
    if roll is None:
        return []
    conn = need(roll, "contexts", "object.statusCheckRollup")
    try:
        contexts = _all_contexts(repo, n, oid, conn, "contexts", run, env)
    except _Moved:
        raise ParseFail(gone)
    return _checks(contexts)["all_outcomes"]


def _login(node, path):
    author = need(node, "author", path)
    return None if author is None else need(author, "login", path + ".author")


def _is_bot(node, path):
    author = need(node, "author", path)
    return author is not None and need(author, "__typename", path + ".author") == "Bot"


def merge_facts(repo, n, run, env=None):
    """What a merge question is about beyond the core read: the head, `draft`, `title`, `body`, the comments edited or
    written last (`comments`: id, at, login; newest first, NEWEST_COMMENTS at most), whether the PR has more
    (`more_comments`), the first of them (`comment`; or None) and every submitted review (`reviews`: id, state, at,
    login, `bot`: whether the author is a Bot; a deleted author is not one)."""
    after, reviews, out = "", [], None
    for _page in range(MAX_PAGES):
        pr = _pull_request(_graphql(repo, n, run, env, MERGE_QUERY, (("after", after),)))
        p = "pullRequest"
        if out is None:
            for key in ("headRefOid", "isDraft", "title", "body"):
                need(pr, key, p)
            if not isinstance(pr["title"], str) or not isinstance(pr["body"], str):
                raise ParseFail("pullRequest.title or body")
            page = need(pr, "comments", p)
            at = p + ".comments.nodes"
            comments = [{"id": need(c, "databaseId", at), "at": need(c, "updatedAt", at), "login": _login(c, at)}
                        for c in need(page, "nodes", p + ".comments")]
            more_comments = need(need(page, "pageInfo", p + ".comments"), "hasNextPage", p + ".comments.pageInfo")
            out = {"head": pr["headRefOid"], "draft": bool(pr["isDraft"]), "title": pr["title"], "body": pr["body"],
                   "comment": comments[0] if comments else None, "comments": comments,
                   "more_comments": bool(more_comments), "reviews": reviews}
        conn = need(pr, "reviews", p)
        for r in need(conn, "nodes", p + ".reviews"):
            at = p + ".reviews.nodes"
            if need(r, "state", at) != "PENDING":
                reviews.append({"id": need(r, "databaseId", at), "state": r["state"], "at": need(r, "updatedAt", at),
                                "login": _login(r, at), "bot": _is_bot(r, at)})
        more, after = _page_info(conn, p + ".reviews")
        if not more:
            return out
    raise ParseFail("more than 1000 reviews")


def _read_once(repo, n, run, env, with_queue, mode="full"):
    pr = _pull_request(_graphql(repo, n, run, env, CORE_QUERIES[(mode, with_queue)]))
    p = "pullRequest"
    for key in ("state", "mergedAt", "mergeable", "mergeStateStatus", "reviewDecision", "headRefOid", "headRefName",
                "headRepository", "author", "baseRefName", "baseRefOid", "baseRef", "mergeQueueEntry", "commits", "head",
                "reviewThreads", "comments", "rr", "mq"):
        need(pr, key, p)
    state, merged_at, head = pr["state"], pr["mergedAt"], pr["headRefOid"]
    if state == "MERGED" and not merged_at:
        raise ParseFail("pullRequest.mergedAt (state MERGED)")
    head_repo = None if pr["headRepository"] is None else need(pr["headRepository"], "nameWithOwner", p + ".headRepository")
    author = None if pr["author"] is None else need(pr["author"], "login", p + ".author")
    base_tip = None
    if pr["baseRef"] is not None:
        target = need(pr["baseRef"], "target", p + ".baseRef")
        base_tip = None if target is None else need(target, "oid", p + ".baseRef.target")
    entry = None if pr["mergeQueueEntry"] is None else need(pr["mergeQueueEntry"], "state", p + ".mergeQueueEntry")
    commits = need(pr["commits"], "nodes", p + ".commits")
    total = need(pr["commits"], "totalCount", p + ".commits")
    oids = [need(need(c, "commit", p + ".commits.nodes"), "oid", p + ".commits.nodes.commit") for c in commits]
    # the head commit's checks
    hn = need(pr["head"], "nodes", p + ".head")
    if not hn:
        raise ParseFail("pullRequest.head.nodes[0]")
    commit = need(hn[0], "commit", p + ".head.nodes[0]")
    roll = None if mode == "bare" else need(commit, "statusCheckRollup", p + ".head.nodes[0].commit")
    if need(commit, "oid", p + ".head.nodes[0].commit") != head:
        raise _Moved("head commit is not the PR head yet")  # another commit's rollup would read as this head's checks
    contexts = []
    rollup_count, rollup_state = (None, None) if mode == "bare" else _rollup_fields(roll)
    if mode == "full" and roll is not None:
        conn = need(roll, "contexts", p + ".statusCheckRollup")
        contexts = _all_contexts(repo, n, head, conn, p + ".statusCheckRollup.contexts", run, env)
    # threads
    unresolved = 0
    conn = pr["reviewThreads"]
    pages = 1
    while True:
        for t in need(conn, "nodes", p + ".reviewThreads"):
            unresolved += 0 if need(t, "isResolved", p + ".reviewThreads.nodes") else 1
        more, cursor = _page_info(conn, p + ".reviewThreads")
        if not more:
            break
        if pages >= MAX_PAGES:
            raise ParseFail("more than 1000 threads")
        nxt = _pull_request(_graphql(repo, n, run, env, THREADS_QUERY, (("after", cursor),)))
        if need(nxt, "headRefOid", p) != head:
            raise _Moved()
        conn = need(nxt, "reviewThreads", p)
        pages += 1
    comments = []
    for c in need(pr["comments"], "nodes", p + ".comments"):
        cid = need(c, "databaseId", p + ".comments.nodes")
        body = need(c, "body", p + ".comments.nodes")
        auth = need(c, "author", p + ".comments.nodes")
        login = None if auth is None else need(auth, "login", p + ".comments.nodes.author")
        comments.append({"id": cid, "bot": _is_bot(c, p + ".comments.nodes"), "slash": (body or "").lstrip().startswith("/"),
                         "login": login})
    requests = []
    for e in need(pr["rr"], "nodes", p + ".rr"):
        at = need(e, "createdAt", p + ".rr.nodes")
        who = need(e, "requestedReviewer", p + ".rr.nodes")
        login = None if who is None else (who.get("login") or who.get("slug") or who.get("name"))  # a team reads as its slug
        if login:
            requests.append({"login": login, "at": at})
    queue_last = None
    for e in need(pr["mq"], "nodes", p + ".mq"):
        kind = {"AddedToMergeQueueEvent": "added", "RemovedFromMergeQueueEvent": "removed"}.get(need(e, "__typename", p + ".mq"))
        if kind:
            queue_last = {"type": kind, "at": need(e, "createdAt", p + ".mq.nodes")}
    return {"state": state, "merged_at": merged_at, "mergeable": pr["mergeable"], "merge_state": pr["mergeStateStatus"],
            "review_decision": pr["reviewDecision"], "head": head, "head_ref": pr["headRefName"], "head_repo": head_repo,
            "author": author, "base_ref": pr["baseRefName"], "base_oid": pr["baseRefOid"], "base_tip": base_tip,
            "checks": _rollup_checks(contexts, rollup_state) if mode == "full" else None,
            "rollup_count": rollup_count, "rollup_state": rollup_state, "unresolved": unresolved, "queue_entry": entry, "queue_last": queue_last,
            "commits": oids, "commits_total": total, "comments": comments, "requests": requests}


def _rollup_checks(contexts, rollup_state):
    """`_checks` of a full rollup read, with the fields a fallback read also carries: every context is visible."""
    return dict(_checks(contexts), src="rollup", invisible=0, unseen=[], missing=[], required_known=True,
                statuses_known=True, rollup_state=rollup_state)


def read_core(repo, n, run, env=None, with_queue=True, mode="full"):
    """The PR's facts from one GraphQL query (plus follow-up pages). A page whose head moved restarts the read once.
    `mode` is what it reads of the head's checks (see `_HEADS`): in "lite" and "bare" `checks` is None, and
    `rollup_count`/`rollup_state` are the rollup's own (None in "bare")."""
    try:
        return _read_once(repo, n, run, env, with_queue, mode)
    except _Moved:
        try:
            return _read_once(repo, n, run, env, with_queue, mode)
        except _Moved as again:
            raise GhFail(again.detail)


# --- review facts and when the head arrived -------------------------------------------------------------------------

def head_arrived(repo, core, run, env=None):
    """ISO time the head arrived on its branch, or None (unknown). One request of 100 activity rows; the newest
    non-deletion row whose `after` is the head. No fork lookup, no commit-date fallback: a guess would read as a fact."""
    head_repo = core.get("head_repo")
    if head_repo is None or head_repo.casefold() != repo.casefold():
        return None
    ref = quote("refs/heads/" + core["head_ref"], safe="")
    rows = gh_json(["api", "repos/%s/activity?ref=%s&per_page=100" % (repo, ref)], run, env)
    if not isinstance(rows, list):
        raise ParseFail("activity")
    best = None
    for row in rows:
        if not isinstance(row, dict) or row.get("activity_type") == "branch_deletion":
            continue
        if row.get("after") == core["head"] and row.get("timestamp"):
            if best is None or row["timestamp"] > best:
                best = row["timestamp"]
    return best


def _login_key(login):
    login = (login or "").casefold()
    return login[:-5] if login.endswith("[bot]") else login


def _same_login(a, b):
    a, b = _login_key(a), _login_key(b)
    return bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))


def _newest_request(requests, want, prefix=False):
    """(at, login) of the newest review request whose login matches `want` (any login when `want` is empty), else
    (None, None). `prefix`: `want` is a `--reviewer` prefix, matched one way as the review pool is (so a full login
    pins its own request); otherwise it is a review's login, matched either way round. With a prefix that matches two
    logins the one asked last is shown, by name."""
    asked = [q for q in requests if not want
             or (_login_key(q["login"]).startswith(_login_key(want)) if prefix else _same_login(q["login"], want))]
    if not asked:
        return None, None
    newest = max(asked, key=lambda q: q["at"])
    return newest["at"], newest["login"]


def review_facts(repo, n, core, run, env=None, reviewer=None):
    """Facts about the newest review by someone other than the PR's author (the author's thread replies are reviews
    too, and are not the review of anything). `review_ids` lists every submitted review, the author's included."""
    items = branchrules.flatten_pages(gh_json(["api", "--paginate", "--slurp", "repos/%s/pulls/%d/reviews" % (repo, n)],
                                              run, env))
    if items is None:
        raise ParseFail("reviews")
    reviews = []
    for r in items:
        if not isinstance(r, dict):
            raise ParseFail("reviews[]")
        if not r.get("submitted_at"):  # PENDING: not submitted yet
            continue
        for key in ("id", "state", "commit_id", "body"):
            need(r, key, "reviews[]")
        user = r.get("user")
        reviews.append({"id": r["id"], "login": user.get("login") if isinstance(user, dict) else None,
                        "state": r["state"], "commit": r["commit_id"], "at": r["submitted_at"], "body": r["body"] or ""})
    ids = [r["id"] for r in reviews]
    author = (core.get("author") or "").casefold()
    pool = [r for r in reviews if r["login"] and r["login"].casefold() != author
            and (not reviewer or r["login"].casefold().startswith(reviewer.casefold()))]
    if not pool:
        at, who = _newest_request(core["requests"], reviewer, prefix=True)
        return {"login": None, "review_ids": ids, "requested": at, "requested_by": who}
    top = max(pool, key=lambda r: r["at"])
    cid, oids = top["commit"], core["commits"]
    idx = next((i for i, o in enumerate(oids) if cid and o.startswith(cid)), None)
    if idx is not None:
        after = len(oids) - 1 - idx
    else:
        after = "gone" if core["commits_total"] <= 100 else "unknown"
    asked, _ = _newest_request(core["requests"], top["login"])
    return {"login": top["login"], "state": top["state"], "commit": (cid or "-")[:7], "commit_full": cid,
            "submitted": top["at"], "requested": asked, "commits_after": after,
            "body_chars": len(top["body"]), "review_ids": ids}


def valid_since(value):
    """True for a `--since` value: UTC, zero-padded, `YYYY-MM-DDTHH:MM:SSZ`, a real date. It is the form GitHub returns
    in `submitted_at`, so the strict-after test in `review_is_of_head` is a plain string compare."""
    return roster.valid_iso(value)


def review_is_of_head(core, rf, arrived, since=None):
    """True when the review is of the head (its commit is the head, submitted after the head arrived and after the
    reviewer was requested, when a request event exists, and strictly after `since`, when one is given); False when it
    is not; None when `arrived` is unknown, so nothing can be pinned. `since` only narrows: a reviewer re-run by a
    comment leaves no request event, so an earlier review of the head is told apart from the re-run by its time."""
    if arrived is None:
        return None
    if not rf.get("login"):
        return False
    cid = rf.get("commit_full") or ""
    if not cid or not (core["head"].startswith(cid) or cid.startswith(core["head"])):
        return False
    if rf["submitted"] <= arrived or (since is not None and rf["submitted"] <= since):
        return False
    return not (rf.get("requested") and rf["submitted"] <= rf["requested"])


# --- the whole read: mergeability by confirm-reads, the queue ---------------------------------------------------------

def _core_with_queue(repo, n, run, env, mode="full"):
    """(core, queue_unknown). An older server that doesn't know the merge-queue item types fails the whole query: the
    read is retried without them and the queue part says unknown."""
    try:
        return read_core(repo, n, run, env, mode=mode), False
    except ChecksRefused:
        raise
    except GhFail as exc:
        if "MERGE_QUEUE_EVENT" in ((exc.stdout or "") + exc.detail):
            return read_core(repo, n, run, env, with_queue=False, mode=mode), True
        raise


# Per-process state of the fallback, keyed by the `run` seam (a watch loop passes one for its whole life, each test its
# own) and never holding a failure: a refusal confirmed in this process, per repo; jobs of a completed run attempt (immutable);
# a base branch's required checks (RULES_TTL); the Actions app's id.
_CONFIRMED, _JOBS, _RULES, _APP = {}, {}, {}, {}


def reset_caches():
    for cache in (_CONFIRMED, _JOBS, _RULES, _APP):
        cache.clear()


def _core_or_lite(repo, n, run, env, rollup):
    confirmed = (run, repo)
    """(core, queue_unknown, refused). With `rollup`, the full read; a refusal is confirmed by one more full read the
    first time in a process (a just-opened PR can refuse for a moment), and a confirmed one reads "lite" instead. Not
    latched across processes, and a full read that succeeds clears it: a token that gains the permission reads full."""
    if rollup:
        try:
            core, unknown = _core_with_queue(repo, n, run, env)
            _CONFIRMED.pop(confirmed, None)
            return core, unknown, False
        except ChecksRefused:
            if not _CONFIRMED.get(confirmed):
                try:
                    core, unknown = _core_with_queue(repo, n, run, env)
                    return core, unknown, False
                except ChecksRefused:
                    _CONFIRMED[confirmed] = True
    try:
        core, unknown = _core_with_queue(repo, n, run, env, mode="lite")
    except ChecksRefused:  # the rollup's state and count refused too: nothing can say what the read misses
        core, unknown = _core_with_queue(repo, n, run, env, mode="bare")
    return core, unknown, True


def _runs_call(argv, run, env):
    """A fallback `gh` call. A failure keeps its exception object (class, `needs_confirm`, `not_installed`, stdout) and
    gains a `runs: ` prefix, so a GH-FAIL names the fallback read."""
    try:
        return gh_json(argv, run, env)
    except (GhFail, ParseFail) as exc:
        exc.detail = "runs: " + exc.detail
        raise


def _optional(argv, run, env):
    """A read the fallback can do without (statuses, rules, the app id): None when the token is refused it for good (a
    soft refusal is read once more first); any other failure propagates and is retried, so a 502 or a rate limit never
    turns into "unknown"."""
    try:
        return _runs_call(argv, run, env)
    except GhPermanentFail as exc:
        if not exc.needs_confirm:
            return None
    try:
        return _runs_call(argv, run, env)
    except GhPermanentFail:
        return None


def _shape(fn, *args):
    try:
        return fn(*args)
    except runsread.Malformed as exc:
        raise ParseFail("runs: " + exc.detail)


def _required(repo, base, run, env, max_age=None):
    """`branchrules.required_checks` of the base branch plus `lock` (`branchrules.update_lock`), or None when the token
    may not read its rules or the branch. A cached answer is reused while younger than `max_age` (RULES_TTL)."""
    key = (run, repo, base)
    hit = _RULES.get(key)
    if hit is not None and time.monotonic() - hit[0] < (RULES_TTL if max_age is None else max_age):
        return hit[1]
    ref = quote(base, safe="")
    rules = _optional(["api", "--paginate", "--slurp", "repos/%s/rules/branches/%s" % (repo, ref)], run, env)
    if rules is None:
        return None
    branch = _optional(["api", "repos/%s/branches/%s" % (repo, ref)], run, env)
    if branch is None:
        return None
    flat = branchrules.flatten_pages(rules)
    if flat is None or not isinstance(branch, dict):
        raise ParseFail("runs: rules of %s" % base)
    req = dict(branchrules.required_checks(branch, flat), lock=branchrules.update_lock(flat))
    _RULES[key] = (time.monotonic(), req)
    return req


def _actions_id(run, env):
    if run in _APP:
        return _APP[run]
    body = _optional(["api", "apps/github-actions"], run, env)
    if body is None:
        return None
    aid = body.get("id") if isinstance(body, dict) else None
    if not isinstance(aid, int) or isinstance(aid, bool):
        raise ParseFail("runs: apps/github-actions.id")
    _APP[run] = aid
    return aid


def _blocked_alone(core):
    """BLOCKED that no unresolved thread and no review reason explains."""
    return (core["merge_state"] == "BLOCKED" and core["unresolved"] == 0
            and core["review_decision"] not in ("REVIEW_REQUIRED", "CHANGES_REQUESTED"))


def _lock_facts(repo, core, run, env, max_age):
    """(lock, missing_required) of a rollup read: whether an `update` rule explains BLOCKED, and the required names with
    no context that GitHub marks required (None when the required set is not known). A rules or branch read that fails
    in any way gives (None, None), never an error: the wait then behaves as it does without them."""
    try:
        req = _required(repo, core["base_ref"], run, env, max_age)
        if req is None:
            return None, None
        present = set(core["checks"]["all_required"])
        missing = sorted({name for name, _app in req["checks"]} - present) if req["known"] else None
        return req["lock"], missing
    except Exception:  # every failure means "not known": the wait then holds, as it does with no lock
        return None, None


def runs_checks(repo, head, base_ref, rollup_count, rollup_state, run, env=None, rules_age=None):
    """The checks of `head` read from Actions: `_checks` over its runs' latest jobs and its statuses, with the base
    branch's required checks matched (`runsread.mark_required`), plus `src` "runs", `invisible` (the rollup's count less
    what this read sees; "?" when the count is unknown), `unseen` and `missing` (required check names), and whether the
    required set and the statuses could be read (`required_known`, `statuses_known`)."""
    pages = _runs_call(["api", "--paginate", "--slurp", "repos/%s/actions/runs?head_sha=%s&per_page=100" % (repo, head)],
                       run, env)
    runs = _shape(runsread.read_runs, pages)
    if len(runs) > MAX_RUNS:
        raise ParseFail("runs: more than %d runs" % MAX_RUNS)
    jobs_by_run = {}
    for r in runs:
        key = (run, repo, r["id"], r["run_attempt"])
        if key not in _JOBS:
            got = _runs_call(["api", "--paginate", "--slurp",
                              "repos/%s/actions/runs/%s/jobs?filter=latest&per_page=100" % (repo, r["id"])], run, env)
            _shape(runsread.job_total, {r["id"]: got})
            if r["status"] != "completed":
                jobs_by_run[r["id"]] = got
                continue
            _JOBS[key] = got
        jobs_by_run[r["id"]] = _JOBS[key]
    body = _optional(["api", "repos/%s/commits/%s/status?per_page=100" % (repo, head)], run, env)
    statuses = [] if body is None else _shape(runsread.status_contexts, body)
    required = _required(repo, base_ref, run, env, rules_age)
    pinned = required is not None and any(app is not None for _name, app in required["checks"])
    actions_id = _actions_id(run, env) if pinned else None
    contexts = _shape(runsread.run_contexts, pages, jobs_by_run) + statuses
    seen = _shape(runsread.job_total, jobs_by_run) + len(statuses)
    contexts, missing, unseen = runsread.mark_required(contexts, required, actions_id)
    return dict(_checks(contexts), src="runs", invisible=runsread.invisible(rollup_count, seen), unseen=unseen,
                missing=missing, required_known=bool(required and required["known"]), statuses_known=body is not None,
                rollup_state=rollup_state, lock=required["lock"] if required else None)


def _verdict(core):
    if core["mergeable"] == "CONFLICTING" or core["merge_state"] == "DIRTY":
        return "CONFLICTING"
    return "MERGEABLE" if core["mergeable"] == "MERGEABLE" else "UNKNOWN"


def _trust_mergeable(core, reread, sleep, spacing, cap, prior_age):
    """The read's mergeability: CONFLICTING at once; MERGEABLE only when two reads at least `spacing` seconds apart
    both say so (a first read can be the value from before a base push: observed, one PR); else `unknown`.
    `prior_age` is how long ago the previous loop read said MERGEABLE (under --watch), or None."""
    waited = 0
    first = None if prior_age is None else -prior_age
    cur = core
    while True:
        verdict = _verdict(cur)
        if verdict == "CONFLICTING":
            return cur, "CONFLICTING"
        if verdict == "MERGEABLE":
            if first is not None and waited - first >= spacing:
                return cur, "MERGEABLE"
            if first is None:
                first = waited
        else:
            first = None
        if waited >= cap:
            return cur, "unknown"
        sleep(spacing)
        waited += spacing
        cur = reread()


def read_pr(repo, n, run, sleep=time.sleep, env=None, reviewer=None, prior_mergeable_age=None, spacing=None, cap=None,
            queue_wait=None, checks_from="auto", since=None, green_settle=None):
    """Every fact about the PR: the core read, the queue, trusted mergeability, when the head arrived, the review.
    `checks_from` "runs" skips the rollup and reads the checks from Actions (a seat comparing both reads); "auto" reads
    the rollup, and Actions only when the rollup is refused. Once refused, this read's re-reads skip the rollup.
    `since` is `review_is_of_head`'s. `green_settle` is set for a CI wait only (its settle time): a BLOCKED that no
    thread or review explains then also reads the base branch's rules (`lock`, `missing_required`), no older than it."""
    spacing = REREAD_SPACING if spacing is None else spacing
    cap = REREAD_CAP if cap is None else cap
    queue_wait = QUEUE_WAIT if queue_wait is None else queue_wait
    refused = [checks_from == "runs"]

    def core_read():
        got, unknown, was = _core_or_lite(repo, n, run, env, not refused[0])
        refused[0] = refused[0] or was
        return got, unknown

    core, queue_unknown = core_read()
    last = core["queue_last"]
    left = False
    if (core["state"] == "OPEN" and not queue_unknown and last and last["type"] == "removed"
            and core["queue_entry"] is None):
        sleep(queue_wait)
        again, queue_unknown = core_read()
        core, last = again, again["queue_last"]
        left = (core["state"] == "OPEN" and core["queue_entry"] is None and bool(last) and last["type"] == "removed")
    if core["state"] in ("MERGED", "CLOSED"):
        mergeable = "-"
    else:
        def reread():
            return core_read()[0]
        core, mergeable = _trust_mergeable(core, reread, sleep, spacing, cap, prior_mergeable_age)
        last = core["queue_last"] if mergeable != "-" else last
    gate = green_settle is not None and _blocked_alone(core)
    lock, missing_required = None, None
    if core["checks"] is None:
        core = dict(core, checks=runs_checks(repo, core["head"], core["base_ref"], core["rollup_count"],
                                             core["rollup_state"], run, env, green_settle if gate else None))
        k = core["checks"]
        if gate:
            lock, missing_required = k["lock"], k["missing"] if k["required_known"] else None
    elif gate and core["checks"]["all_pending"] == 0 and core["checks"]["all_failing"] == 0:
        lock, missing_required = _lock_facts(repo, core, run, env, green_settle)
    arrived = head_arrived(repo, core, run, env)
    rf = review_facts(repo, n, core, run, env, reviewer)
    out = dict(core)
    out.update({"mergeable_read": mergeable, "head_arrived": arrived, "review": rf,
                "lock": lock, "missing_required": missing_required,
                "of_head": review_is_of_head(core, rf, arrived, since),
                "queue": {"entry": core["queue_entry"], "last": last["type"] if last else None,
                          "last_at": last["at"] if last else None, "left": left, "unknown": queue_unknown}})
    return out


# --- evaluate and the lines --------------------------------------------------------------------------------------------

# BASE is last: a moved base tip is the weakest news, and the seat that is woken for it reads every TRIGGER line anyway.
TRIGGER_ORDER = ("MERGED", "CLOSED", "HEAD", "CONFLICT", "CHECK", "REVIEW", "EJECTED", "BASE")
RED_CAP = 5


def same_head(a, b):
    """A full oid and a shorter prefix of it are the same head (the other way round too)."""
    a, b = (a or "").lower(), (b or "").lower()
    return bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))


def human_comments(facts, after):
    return [c for c in facts["comments"] if not c["bot"] and not c["slash"] and c["id"] > after]


def _src(k):
    """Where the checks were read: "rollup", or "runs" (Actions jobs and statuses). A checks dict built without the
    fallback's keys is a rollup read."""
    return k.get("src", "rollup")


def _invisible(k):
    return k.get("invisible", 0)


def _vouch_needs(k):
    """What a `src=runs` read cannot see, as `name=value` parts; empty when every context is visible (always empty in a
    rollup read). A non-empty list is why a GREEN needs a voucher (`green_end`)."""
    if _src(k) != "runs":
        return []
    needs = []
    inv = _invisible(k)
    if inv == "?" or inv > 0:
        needs.append("unseen=%s" % inv)
    if k.get("unseen"):
        needs.append("required-unseen=%s" % _names(k["unseen"]))
    if k.get("expect_unseen"):
        needs.append("expect-unseen=%s" % _names(k["expect_unseen"]))
    if not k.get("required_known", True):
        needs.append("required=unknown")
    if not k.get("statuses_known", True):
        needs.append("statuses=unknown")
    return needs


def _runs_gap(k):
    needs = _vouch_needs(k)
    return "src=runs: " + ", ".join(needs) if needs else "src=runs"


_UNSEEN_WHY = {"?": "the rollup's context count is refused too: what this read misses is unknown"}


def _runs_flags(k):
    """The `src=runs` flags. Each first token is distinct and at most 60 characters, so `orch-check-in`'s key (a flag's
    first token, its text cut to 60) tells them apart and changes when what is unseen changes."""
    if _src(k) != "runs":
        return []
    out = ["src=runs check runs not read; read from Actions jobs and statuses"]
    inv = _invisible(k)
    if inv != 0:
        why = _UNSEEN_WHY.get(inv) or ("a job appeared between the reads: not settled" if inv < 0
                                       else "check contexts that are not Actions jobs or statuses")
        out.append("src=runs/unseen=%s %s" % (inv, why))
    if k.get("unseen"):
        token = "src=runs/required-unseen=" + ",".join(clean(x) for x in k["unseen"])
        if len(token) > 60:  # two lists that share the first 60 characters still give two tokens
            token = token[:51] + "~" + hashlib.sha1(token.encode("utf-8")).hexdigest()[:8]
        out.append(token + " required checks this read cannot see")
    if not k.get("required_known", True):
        out.append("src=runs/required=unknown the base branch's required checks could not be read")
    if not k.get("statuses_known", True):
        out.append("src=runs/statuses=unknown the head's commit statuses could not be read")
    return out


def evaluate(facts, want_head, baseline, now=None):
    """Triggers (level-based: they hold until someone re-arms or the cause goes away), flags, and which triggers
    are "since the baseline" parts (a new review or comment, a moved base tip). A baseline taken for another head is never compared across heads."""
    state = "none" if not baseline else ("this" if same_head(baseline["head"], facts["head"]) else "other-head")
    base = baseline if state == "this" else None
    trig, flags, since = [], [], []
    if facts["merged_at"]:
        trig.append(("MERGED", "at=%s" % facts["merged_at"]))
    elif facts["state"] == "CLOSED":
        trig.append(("CLOSED", "unmerged"))
    if not same_head(facts["head"], want_head):
        trig.append(("HEAD", "head=%s wanted=%s" % (facts["head"][:7], want_head[:7])))
    if facts["mergeable_read"] == "CONFLICTING" or facts["merge_state"] == "DIRTY":
        trig.append(("CONFLICT", "mergeable=%s mss=%s" % (facts["mergeable_read"], facts["merge_state"])))
    k = facts["checks"]
    if k["kind"] == "required" and k["failing"] > 0:
        trig.append(("CHECK", "required red: %s" % ",".join(clean(x) for x in k["red"][:RED_CAP])))
    elif k["kind"] == "all" and base:
        stored = base.get("red_keys")
        if isinstance(stored, list) and all(isinstance(key, list) for key in stored):  # two checks that share a name are two baseline entries
            known = {tuple(key) for key in stored}
            fresh = [x for x, key in zip(k["red"], k["red_keys"]) if tuple(key) not in known]
        else:  # a baseline with names only (an older plugin armed it) is read by name until the next arm
            fresh = [x for x in k["red"] if x not in base["red"]]
        if fresh:
            trig.append(("CHECK", "new red: %s" % ",".join(clean(x) for x in fresh[:RED_CAP])))
    parts, since_parts = [], []
    if base:
        new_reviews = [i for i in facts["review"]["review_ids"] if i not in base["review_ids"]]
        new_comments = human_comments(facts, base["last_comment_id"])
        if new_reviews:
            parts.append("%d new review" % len(new_reviews))
        if new_comments:
            parts.append("%d new comment" % len(new_comments))
        if parts:
            since.append("REVIEW")
            since_parts = list(parts)
    if facts["review_decision"] == "CHANGES_REQUESTED":
        parts.append("changes-requested")
    if facts["unresolved"] > 0:
        parts.append("unresolved=%d" % facts["unresolved"])
    if parts:
        trig.append(("REVIEW", ", ".join(parts)))
    q = facts["queue"]
    if q["entry"] == "UNMERGEABLE":
        trig.append(("EJECTED", "queue entry UNMERGEABLE"))
    elif q["left"] and base and q["last_at"] and q["last_at"] > base["armed_at"]:
        trig.append(("EJECTED", "left the merge queue at %s" % q["last_at"]))
    # By tip comparison, never `mergeStateStatus=BEHIND`: GitHub reports that only when the ruleset requires up-to-date
    # branches, and a PR that merely fell behind reads CLEAN. A baseline with no tip (an older plugin armed it) or a
    # base ref that reads null never fires.
    old_tip, new_tip = (base or {}).get("base_tip"), facts["base_tip"]
    if isinstance(old_tip, str) and old_tip and new_tip and not same_head(old_tip, new_tip):  # a hand-edited state file may hold anything
        detail = "base %s -> %s" % (old_tip[:7], new_tip[:7])
        trig.append(("BASE", detail))
        since.append("BASE")
        since_parts.append(detail)
    trig.sort(key=lambda t: TRIGGER_ORDER.index(t[0]))
    if k["kind"] == "none":
        flags.append("checks=none" + (" (%s)" % _runs_gap(k) if _src(k) == "runs" else ""))
    flags += _runs_flags(k)
    if facts["head_arrived"] is None:
        flags.append("head-arrived=unknown")
    if facts["mergeable_read"] == "unknown":
        flags.append("mergeable=unknown")
    if q["unknown"]:
        flags.append("queue=unknown")
    if state == "other-head":
        flags.append("baseline=other-head")
    if state == "none":
        flags.append("baseline=none (review and comment triggers are off)")
    return {"triggers": trig, "flags": flags, "since": since, "since_detail": ", ".join(since_parts),
            "baseline": state}


def _t(value):
    return value if value else "-"


def render(repo, n, facts, ev, want_head, view):
    """{"fields", "line1", "line2"}: facts only, never a verdict. `fields` are the diffable parts of line 1.
    `view` carries `now`, the baseline, `read` (age of this reader's last read or None), the watch text, `prev_watch`,
    and `armed`."""
    k, q, rf = facts["checks"], facts["queue"], facts["review"]
    red = [clean(x) for x in k["red"]]
    red_text = ",".join(red[:RED_CAP]) + ("+%d" % (len(red) - RED_CAP) if len(red) > RED_CAP else "") if red else "-"
    queue = (q["entry"] or ("left" if q["left"] else "unknown" if q["unknown"] else "none"))
    fields = [("head", facts["head"][:7]), ("state", facts["state"]), ("merged", _t(facts["merged_at"])),
              ("mergeable", facts["mergeable_read"]), ("mss", facts["merge_state"]),
              ("base", (facts["base_tip"] or "gone")[:7]), ("checks", k["kind"]), ("src", _src(k)),
              ("unseen", _invisible(k)), ("total", k["total"]),
              ("passing", k["passing"]), ("pending", k["pending"]), ("failing", k["failing"]), ("red", red_text),
              ("all-total", k["all_total"]), ("all-pending", k["all_pending"]), ("all-failing", k["all_failing"]),
              ("unresolved", facts["unresolved"]), ("queue", queue)]
    fields = [(a, str(b)) for a, b in fields]
    bl = view["baseline"]
    now = view["now"]
    ages = [("baseline", "none" if ev["baseline"] == "none" else "other-head" if ev["baseline"] == "other-head"
             else age_text(now - _epoch(bl["armed_at"]))),
            ("read", "first" if view["read"] is None else age_text(view["read"])), ("watch", view["watch"])]
    if view.get("prev_watch"):
        ages.append(("prev-watch", view["prev_watch"]))
    head = facts["head"][:7] + ("" if same_head(facts["head"], want_head) else " (wanted %s)" % want_head[:7])
    parts = []
    for key, value in fields:
        parts.append("head=%s" % head if key == "head" else "%s=%s" % (key, value))
    parts += ["%s=%s" % kv for kv in ages]
    line1 = ("ARMED " if view.get("armed") else "") + "PR %s#%d " % (repo, n) + " ".join(parts)
    if ev["baseline"] == "this":
        new = "%d/%d" % (len([i for i in rf["review_ids"] if i not in bl["review_ids"]]),
                         len(human_comments(facts, bl["last_comment_id"])))
    else:
        new = "-"
    arrived = _t(facts["head_arrived"]) if facts["head_arrived"] else "unknown"
    if rf.get("login"):
        line2 = ("review=%s:%s@%s submitted=%s requested=%s head-arrived=%s commits-after=%s body=%d new-since-baseline=%s"
                 % (clean(rf["login"]), clean(rf["state"]), rf["commit"], rf["submitted"], _t(rf["requested"]), arrived,
                    rf["commits_after"], rf["body_chars"], new))
    else:
        line2 = ("review=none requested=%s requested-by=%s head-arrived=%s new-since-baseline=%s"
                 % (_t(rf.get("requested")), clean(rf.get("requested_by")) or "-", arrived, new))
    return {"fields": dict(fields), "line1": line1, "line2": line2}


def change_lines(fields, prev):
    """One `CHANGE <field> <old> -> <new>` per diffable field that differs from this reader's previous read."""
    if not prev:
        return []
    old = prev.get("fields", {})
    return ["CHANGE %s %s -> %s" % (key, old[key], value) for key, value in fields.items()
            if key in old and old[key] != value]


# --- the CI wait and the retry wait -------------------------------------------------------------------------------------

SETTLE = 60
BLOCKED_HOLD = 300
NO_CHECKS_WAIT = 600
HEAD_CATCHUP_READS = 3
RETRY_CAP = 300
DEFAULT_MAX_MINUTES = {"any": 720, "review": 720, "green": 60}
GREEN_GATES = ("MERGED", "CLOSED", "CONFLICT", "HEAD")
REVIEW_GATES = ("MERGED", "CLOSED", "HEAD")


def default_max_minutes(mode):
    return DEFAULT_MAX_MINUTES[mode]


def retry_wait(interval, fails, permanent, left=None):
    """Seconds to wait before the next read after a failed `gh` call: doubling from `interval` (a permanent failure waits
    one doubling, for its confirm read), capped at RETRY_CAP. At interval 90 and 10 allowed failures a watcher gives up
    after 180 + 8 x 300 s = 43 minutes of outage, then a seat is woken by GH-FAIL. Past the deadline a retrying watcher
    ends TIMEOUT instead. `left`, when given, is the seconds to the deadline: the wait never sleeps past it."""
    wait = min(interval * 2 ** (1 if permanent else min(fails, 5)), RETRY_CAP)
    return wait if left is None else max(0, min(wait, int(left)))


def review_end(facts):
    rf = facts["review"]
    return "review %s@%s submitted=%s" % (clean(rf["login"]), rf["commit"], rf["submitted"])


def wait_config(min_checks, settle=None, blocked_hold=None, no_checks_wait=None, expect=None):
    """The CI wait's tuning: the module defaults, any of the three waits overridden (tests shorten them)."""
    return {"settle": SETTLE if settle is None else settle,
            "blocked_hold": BLOCKED_HOLD if blocked_hold is None else blocked_hold,
            "no_checks_wait": NO_CHECKS_WAIT if no_checks_wait is None else no_checks_wait,
            "min_checks": min_checks or 1, "head_catchup": HEAD_CATCHUP_READS,
            "expect": tuple(dict.fromkeys(expect or ()))}


def any_start_note(mode, facts, since=None):
    """The first-read note of a watch that does not end on green while a check is pending, or of a review wait pinned
    by `since` (a pinned wait that shows nothing reads as stuck), else None."""
    if mode == "review" and since is not None:
        return "! since=%s (a review at or before it does not end this wait)" % since
    if mode == "any" and facts["checks"]["all_pending"] > 0:
        return "! this watch does not end on green; the CI wait is --watch --until green"
    return None


_SETTLE_KEYS = ("seen_key", "seen_since", "blocked_since", "vouch_since", "clean_since", "unvouched_since",
                "expect_since")


def new_wait_state():
    """The CI wait's carried state: the settled context set and since when, the BLOCKED hold, the zero-checks clock,
    reads without the wanted head, and in `src=runs` the voucher's hold (`vouch_since` for the rollup's state,
    `clean_since` for mss) and how long no voucher held (`unvouched_since`)."""
    return dict({key: None for key in _SETTLE_KEYS}, zero_since=None, absent=0)


def _unsettle(st):
    for key in _SETTLE_KEYS:
        st[key] = None


def _names(names, cap=RED_CAP):
    names = [clean(x) for x in names]
    return ",".join(names[:cap]) + ("+%d" % (len(names) - cap) if len(names) > cap else "")


def _expected(k, expect):
    """(missing, unseen): the `--expect` names, compared whole, that no context carries. Missing where the read sees
    every context; unseen in a `src=runs` read the rollup counts more than, or cannot count. Neither while a job
    appeared between the reads: that read is not settled."""
    seen = {name for name, _state in k["all_names"]}
    absent = [name for name in expect if name not in seen]
    inv = _invisible(k)
    if _src(k) != "runs" or inv == 0:
        return absent, []
    return [], absent if inv == "?" or inv > 0 else []


def _with_expected(k, expect):
    """(checks, missing): `checks` with the unseen `--expect` names, one more thing its read cannot see."""
    missing, unseen = _expected(k, expect)
    return dict(k, expect_unseen=unseen), missing


def _wanted_listed(facts, want_head):
    return any(same_head(o, want_head) for o in facts["commits"])


def green_end(facts, ev, want_head, st, now, cfg):
    """The end of a CI wait pinned to `want_head`, or None. `st` is the loop's carried state (see new_wait_state) and is
    changed in place; `cfg` holds settle, blocked_hold, no_checks_wait, min_checks. Order: the wait is void (merged,
    closed, conflict, another head), then zero checks, then anything pending (a red context does not end the wait while
    another is pending, so a failed run can be re-run), then the same context set on two reads `settle` apart, then red
    (CHECK) or all passing (GREEN)."""
    ends = [t for t in ev["triggers"] if t[0] in GREEN_GATES]
    # While the PR has not caught up with the push, the conflict and the head are both read off the old head: only a
    # merge or a close is real at once.
    catching_up = (any(t[0] == "HEAD" for t in ends) and not _wanted_listed(facts, want_head)
                   and st["absent"] < cfg["head_catchup"])
    for name, detail in ends:
        if name in ("MERGED", "CLOSED") or (name == "CONFLICT" and not catching_up):
            return (name, detail)
    k, absent = _with_expected(facts["checks"], cfg.get("expect", ()))
    if ends:
        if not catching_up:
            return ends[0]
        st["absent"] += 1  # the checks belong to another head
        _unsettle(st)
        return None
    st["absent"] = 0
    if k["kind"] == "none":
        held = st["unvouched_since"]
        _unsettle(st)  # a context set that vanished is not settled
        if _counted_unseen(k):  # the rollup counts contexts this read cannot see: not "none ran"
            st["zero_since"] = None
            return _unseen_only_end(facts, k, st, now, cfg, held)
        st["zero_since"] = now if st["zero_since"] is None else st["zero_since"]
        if now - st["zero_since"] >= cfg["no_checks_wait"]:
            gap = " (%s)" % _runs_gap(k) if _src(k) == "runs" else ""
            return ("NO-CHECKS", "no check context on %s for %s%s" % (want_head[:7], age_text(now - st["zero_since"]), gap))
        return None
    st["zero_since"] = None
    if k["all_pending"] > 0:
        _unsettle(st)
        return None
    if st["seen_key"] != k["all_names"]:
        _unsettle(st)
        st["seen_key"], st["seen_since"] = k["all_names"], now
        return None
    if now - st["seen_since"] < cfg["settle"]:
        return None
    if k["all_failing"] > 0:
        return ("CHECK", "red: %s" % _names(k["all_red"]))
    if absent:  # a named check never ran: no GREEN, and once the hold has passed the answer is its name
        st["expect_since"] = now if st["expect_since"] is None else st["expect_since"]
        if now - st["expect_since"] >= cfg["blocked_hold"]:
            required = facts.get("missing_required") or [] if _blocked_alone(facts) else []
            return ("TIMEOUT", "missing: %s" % _names(sorted(set(absent) | set(required))))
        return None
    if k["all_total"] < cfg["min_checks"]:
        return None
    blocked = _blocked_alone(facts)
    runs = _src(k) == "runs"
    if runs:
        inv = _invisible(k)
        if inv != "?" and inv < 0:  # a job appeared between the reads: this read is not settled
            return None
        needs = _vouch_needs(k)
        if needs:
            return _vouched_end(facts, k, st, now, cfg, needs, blocked)
    missing = facts.get("missing_required")
    locked = blocked and _lock_explains(facts)
    if not blocked:
        st["blocked_since"] = None
    else:
        st["blocked_since"] = now if st["blocked_since"] is None else st["blocked_since"]
        if not locked and now - st["blocked_since"] < cfg["blocked_hold"]:
            return None
        if missing:
            return ("TIMEOUT", "missing: %s" % _names(missing))
    detail = _green_detail(facts, k)
    if locked:
        detail += _lock_note(facts)
    elif blocked:
        detail += " (BLOCKED with no red check, no unresolved thread: a required check may not have reported)"
    return ("GREEN", ("src=runs " if runs else "") + detail)


def _lock_explains(facts):
    """An `update` rule is why the PR reads BLOCKED: every required check is known and reported."""
    return facts.get("lock") is True and facts.get("missing_required") == []


def _lock_note(facts):
    return " (an update rule on %s blocks every PR)" % clean(facts["base_ref"])


def _green_detail(facts, k):
    return ("checks=%s all-total=%d all-passing=%d mss=%s mergeable=%s names=%s"
            % (k["kind"], k["all_total"], k["all_passing"], facts["merge_state"], facts["mergeable_read"],
               _names([n for n, _ in k["all_names"]])))


def _voucher(facts, k, blocked):
    """(name, holds now) of what can stand for the contexts a `src=runs` read cannot see. The rollup's own `state`
    covers every context, the invisible ones included, so it is the voucher whenever it reads; a BLOCKED that no review
    or thread explains (a required check may not have reported) stops it, unless an `update` rule explains it and no
    required check is missing or unseen. A `missing` name still waits to the deadline here (it is a pending context),
    where a rollup read ends after the hold: a runs read cannot tell a late job from an absent one as early. Only when the rollup is unreadable does
    `mergeStateStatus` vouch: CLEAN or HAS_HOOKS with trusted mergeability. UNSTABLE never does."""
    if k.get("rollup_state") is not None:
        locked = _lock_explains(facts) and not k.get("unseen")
        return "rollup", k["rollup_state"] == "SUCCESS" and (not blocked or locked)
    return "mss", facts["merge_state"] in ("CLEAN", "HAS_HOOKS") and facts["mergeable_read"] == "MERGEABLE"


def _unvouched_reason(facts, k):
    if k.get("rollup_state") is not None:
        voucher = "rollup state=%s mss=%s" % (k["rollup_state"], facts["merge_state"])
    else:
        voucher = "mss=%s mergeable=%s" % (facts["merge_state"], facts["mergeable_read"])
    return "%s; %s" % (" ".join(_vouch_needs(k)), voucher)


_PENDING_ROLLUP = ("PENDING", "EXPECTED")


def _counted_unseen(k):
    inv = _invisible(k)
    return _src(k) == "runs" and inv != "?" and inv > 0


def _unseen_only_end(facts, k, st, now, cfg, held):
    """The end of a `src=runs` wait that sees no Actions job or status while the rollup counts contexts (all CI is
    another app's): never NO-CHECKS and never GREEN (nothing visible to settle on). While the rollup reads pending it
    waits; otherwise, after `no_checks_wait`, TIMEOUT naming what is unseen and the rollup's state."""
    if k.get("rollup_state") in _PENDING_ROLLUP:
        return None
    st["unvouched_since"] = now if held is None else held
    if now - st["unvouched_since"] >= cfg["no_checks_wait"]:
        return ("TIMEOUT", "src=runs unvouched: %s; no Actions job or status" % _unvouched_reason(facts, k))
    return None


def _vouched_end(facts, k, st, now, cfg, needs, blocked):
    """The end of a settled, passing `src=runs` wait that cannot see every context (`needs`): GREEN once a voucher has
    held for `settle`; TIMEOUT once none has held for `blocked_hold`, naming what is unseen and why nothing vouched (an
    answer in minutes, not at the deadline); else None. The BLOCKED hold never ends GREEN here."""
    if k.get("rollup_state") in _PENDING_ROLLUP:  # an unseen check is still running: wait for it as for any pending
        st["vouch_since"] = st["unvouched_since"] = None
        return None
    name, holds = _voucher(facts, k, blocked)
    since = "vouch_since" if name == "rollup" else "clean_since"
    if holds:
        st["unvouched_since"] = None
        st[since] = now if st[since] is None else st[since]
        if now - st[since] >= cfg["settle"]:
            note = " expect-unseen=%s" % _names(k["expect_unseen"]) if k.get("expect_unseen") else ""
            note += _lock_note(facts) if blocked and _lock_explains(facts) else ""
            return ("GREEN", "src=runs vouched-by=%s %s%s" % (name, _green_detail(facts, k), note))
        return None
    st[since] = None
    st["unvouched_since"] = now if st["unvouched_since"] is None else st["unvouched_since"]
    if now - st["unvouched_since"] >= cfg["blocked_hold"]:
        return ("TIMEOUT", "src=runs unvouched: " + _unvouched_reason(facts, k))
    return None


def watch_end(mode, facts, ev, want_head, st, now, cfg):
    """`(NAME, detail)` when the watch ends on this read, else None."""
    if mode == "green":
        return green_end(facts, ev, want_head, st, now, cfg)
    if mode == "review":
        names = [t for t in ev["triggers"] if t[0] in REVIEW_GATES]
        if names:
            return names[0]
        if facts["head_arrived"] is None:
            return ("CANNOT-PIN", "head-arrived unknown: the wait can't be pinned to this head")
        return ("REVIEW", review_end(facts)) if facts["of_head"] else None
    return ev["triggers"][0] if ev["triggers"] else None


def timeout_detail(mode, facts, st, want_head, reads, min_checks=1, since=None, expect=()):
    """What a deadline names: for a CI wait, what it was still waiting for; for a review wait with `since`, that it was pinned."""
    if mode != "green":
        return "no trigger in %d reads%s" % (reads, "" if since is None else " (since=%s)" % since)
    k, absent = _with_expected(facts["checks"], expect)
    detail = _green_timeout(facts, k, st, want_head, reads, min_checks, absent)
    return "src=runs " + detail if _src(k) == "runs" else detail


def _gap_parts(missing, absent, pending):
    """A deadline's `missing:` (required), `not seen:` (`--expect`; it may still start, so never `missing:`, which is
    final) and `pending:` parts."""
    named = (("missing", missing), ("not seen", absent), ("pending", pending))
    return "; ".join("%s: %s" % (label, _names(names)) for label, names in named if names)


def _green_timeout(facts, k, st, want_head, reads, min_checks, absent):
    if not _wanted_listed(facts, want_head) and not same_head(facts["head"], want_head):
        return "waiting for head %s (the PR lists %s)" % (want_head[:7], facts["head"][:7])
    if (k["all_pending"] == 0 and _vouch_needs(k) and k.get("rollup_state") in _PENDING_ROLLUP
            and (k["kind"] != "none" or _counted_unseen(k))):
        return "pending unseen: " + _unvouched_reason(facts, k)
    if k["kind"] == "none" and _counted_unseen(k) and st.get("unvouched_since") is not None:
        return "unvouched: %s; no Actions job or status" % _unvouched_reason(facts, k)
    if k["kind"] == "none":
        gone = "; not seen: %s" % _names(absent) if absent else ""
        return "no check context yet (%d reads)%s" % (reads, gone)
    if k["all_pending"] > 0:
        missing = k.get("missing") or []
        others = [x for x in k["all_pend"] if x not in missing]
        return _gap_parts(missing, absent, others)
    required = facts.get("missing_required") or [] if st.get("blocked_since") is not None else []
    if absent or required:
        return _gap_parts(required, absent, [])
    if st.get("unvouched_since") is not None:
        return "unvouched: " + _unvouched_reason(facts, k)
    if st.get("blocked_since") is not None:
        return "mss=BLOCKED held (no red check, no unresolved thread)"
    if k["all_total"] < min_checks:
        return "%d of %d checks seen" % (k["all_total"], min_checks)
    return "settling (%d reads)" % reads
