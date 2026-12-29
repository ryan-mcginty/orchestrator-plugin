"""CI read from GitHub Actions when a token may not read check runs: workflow runs, their latest jobs and a commit's
statuses, mapped to the contexts `prwatch` judges (the shape and dedupe key of `prwatch._context`), and the branch's
required checks matched on them. Pure functions over parsed REST bodies; the reads are `prwatch`'s.

A job is its check run: the same id, the same name, the run's check suite (read live), so a job's key equals the
rollup's key for the same check, and a stored baseline's `red_keys` compare across both reads. What this read cannot
see is checks from apps other than Actions; the caller counts them (`invisible`) against the rollup's own count.
"""
from __future__ import annotations

RED = ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR", "STALE")
PASSING = ("SUCCESS", "NEUTRAL", "SKIPPED")
STATUS_RED = ("FAILURE", "ERROR")
ACTIONS_SLUG = "github-actions"
RUN_SUFFIX = "#run"  # the key of a context that stands for a whole run, never a check name GitHub lists


class Malformed(Exception):
    """A body lacks a field the read needs."""

    def __init__(self, detail):
        Exception.__init__(self, detail)
        self.detail = detail


def check_state(conclusion):
    """A check run's or job's conclusion (either case) as pass, red or pend (no conclusion yet: pend)."""
    c = (conclusion or "").upper()
    return "red" if c in RED else "pass" if c in PASSING else "pend"


def status_state(state):
    """A commit status's state (either case) as pass, red or pend."""
    s = (state or "").upper()
    return "red" if s in STATUS_RED else "pass" if s == "SUCCESS" else "pend"


def check_outcome(conclusion):
    """`check_state` without folding the passes together: success, neutral, skipped, red or pend."""
    c = (conclusion or "").upper()
    return c.lower() if c in PASSING else check_state(c)


def status_outcome(state):
    """A commit status's state as an outcome: success, red or pend."""
    return OUTCOME_OF_STATE[status_state(state)]


OUTCOME_OF_STATE = {"pass": "success", "red": "red", "pend": "pend"}


def ts(started, state):
    """Sort key of a run's age. A queued run has no start time yet and is the newest; a settled run with no start time (one
    cancelled before it started) is the oldest, so it can't outrank the run that replaced it."""
    if started:
        return started
    return "9999" if state == "pend" else ""


def _field(obj, key, where):
    if not isinstance(obj, dict) or key not in obj:
        raise Malformed("%s.%s" % (where, key))
    return obj[key]


def _items(pages, key, where):
    """The `key` lists of `--paginate --slurp` pages, joined."""
    if not isinstance(pages, list):
        raise Malformed(where)
    out = []
    for page in pages:
        got = _field(page, key, where)
        if not isinstance(got, list):
            raise Malformed("%s.%s" % (where, key))
        out += got
    return out


_RUN_KEYS = ("id", "name", "event", "status", "conclusion", "workflow_id", "check_suite_id", "run_started_at",
             "run_attempt")


def is_read(run):
    """False for a run this read leaves out. A `dynamic`-event run (Copilot code review, Dependabot updates, a dependency
    graph update) is listed by the runs API, but none of its jobs is in the head's check rollup (probed: 9 such runs on
    8 heads, 0 of their jobs in any rollup); read, a failed Copilot review would be a red the rollup never shows. Left
    out, a dynamic job that is in some rollup only raises `invisible`, which the vouch rule then covers."""
    return run.get("event") != "dynamic"


def read_runs(runs_pages):
    """The runs of `actions/runs?head_sha=` pages that this read maps (see `is_read`), each checked for its fields."""
    runs = _items(runs_pages, "workflow_runs", "runs")
    for r in runs:
        for key in _RUN_KEYS:
            _field(r, key, "runs.workflow_runs")
    return [r for r in runs if is_read(r)]


def _run_state(run):
    return "pend" if run["status"] != "completed" else check_state(run["conclusion"])


def _run_context(run):
    state = _run_state(run)
    return {"name": run["name"], "state": state, "outcome": OUTCOME_OF_STATE[state], "required": False,
            "key": ("run", ACTIONS_SLUG, "id:%s" % run["workflow_id"], run["event"], run["name"] + RUN_SUFFIX),
            "ts": ts(run["run_started_at"], state), "suite": run["check_suite_id"]}


def _newer(a, b):
    """True when run `a` started after run `b` (a tie goes to the higher id)."""
    return (a["run_started_at"] or "", a["id"]) > (b["run_started_at"] or "", b["id"])


def job_total(jobs_by_run):
    """How many jobs the pages hold: what the rollup lists for these runs (one check run per latest-attempt job)."""
    return sum(len(_items(pages, "jobs", "jobs")) for pages in jobs_by_run.values())


def run_contexts(runs_pages, jobs_by_run):
    """Contexts for the read runs: one per latest-attempt job, plus one `#run` context for a run with no job yet (a
    queued run, one awaiting approval, a workflow file that failed to parse), unless a newer run of the same workflow
    and event replaced it, and one pending `#run` context for an unfinished run none of whose listed jobs is pending
    (a `needs:` gap, a late matrix leg, a re-run's first seconds), so such a run never reads settled.
    `jobs_by_run` maps each read run's id to its jobs pages."""
    runs = read_runs(runs_pages)
    out = []
    for run in runs:
        if run["id"] not in jobs_by_run:
            raise Malformed("jobs of run %s" % run["id"])
        jobs = _items(jobs_by_run[run["id"]], "jobs", "jobs")
        wf = "id:%s" % run["workflow_id"]
        pending = False
        for j in jobs:
            for key in ("name", "status", "conclusion", "started_at"):
                _field(j, key, "jobs.jobs")
            state = "pend" if j["status"] != "completed" else check_state(j["conclusion"])
            outcome = "pend" if state == "pend" else check_outcome(j["conclusion"])
            pending = pending or state == "pend"
            out.append({"name": j["name"], "state": state, "outcome": outcome, "required": False,
                        "key": ("run", ACTIONS_SLUG, wf, run["event"], j["name"]),
                        "ts": ts(j["started_at"], state), "suite": run["check_suite_id"]})
        if not jobs:
            replaced = any(o is not run and (o["workflow_id"], o["event"]) == (run["workflow_id"], run["event"])
                           and _newer(o, run) for o in runs)
            if not replaced:
                out.append(_run_context(run))
        elif run["status"] != "completed" and not pending:
            out.append(dict(_run_context(run), state="pend", outcome="pend", ts="9999"))
    return out


def status_contexts(status_body):
    """Contexts for `commits/<sha>/status`'s `statuses` (the newest status per context). Its top-level `state` is not
    read: it is "pending" when the commit has no status at all. More statuses than one page lists is Malformed."""
    statuses = _field(status_body, "statuses", "status")
    total = _field(status_body, "total_count", "status")
    if not isinstance(statuses, list) or not isinstance(total, int) or total > len(statuses):
        raise Malformed("status: more than %s statuses" % (len(statuses) if isinstance(statuses, list) else 0))
    out = []
    for s in statuses:
        for key in ("context", "state", "created_at"):
            _field(s, key, "status.statuses")
        state = status_state(s["state"])
        out.append({"name": s["context"], "state": state, "outcome": status_outcome(s["state"]), "required": False,
                    "key": ("status", s["context"]),
                    "ts": ts(s["created_at"], state), "suite": None})
    return out


def _check_name(c):
    """The check name a required check is matched on: a job's or a status's; None for a `#run` or missing context."""
    key = c["key"]
    if key[0] == "status" or (key[0] == "run" and c["name"] == key[-1]):
        return key[-1]
    return None


def mark_required(contexts, required, actions_id):
    """(contexts, missing, unseen). `required` is `branchrules.required_checks(...)`, or None when it could not be read
    (nothing is marked). Per required (context, app):
    - pinned to the Actions app: satisfied by a job or a status of that name (a workflow posting a status with its
      token posts as the Actions app); none seen is **missing**, added as a pending required context, so a CI wait
      waits for it as GitHub waits for an expected check;
    - not pinned: satisfied by a job or a status of that name; none seen is **unseen** (it may be another app's check);
    - pinned to another app, or to an app while the Actions app's id is unknown: **unseen**, whatever jobs share its
      name.
    Every satisfying context is marked required. The input list is not changed."""
    if required is None:
        return list(contexts), [], []
    out = [dict(c) for c in contexts]
    missing, unseen = [], []
    for name, app in required["checks"]:
        if app is not None and (actions_id is None or app != actions_id):
            unseen.append(name)
            continue
        hits = [c for c in out if _check_name(c) == name]
        for c in hits:
            c["required"] = True
        if hits:
            continue
        if app is None:
            unseen.append(name)
        else:
            missing.append(name)
            out.append({"name": name, "state": "pend", "outcome": "pend", "required": True, "key": ("missing", name),
                        "ts": "9999", "suite": None})
    return out, sorted(set(missing)), sorted(set(unseen))


def invisible(rollup_count, seen):
    """How many of the rollup's contexts this read cannot see: its count less the jobs and statuses read (before dedupe;
    `#run` and missing contexts are not counted). "?" when the rollup's count is unknown. Below zero, a job appeared
    between the reads: the read is not settled."""
    return "?" if rollup_count is None else rollup_count - seen
