"""A fake `gh` for the orch-pr-watch tests: a script of responses per kind of call, replayed in order (the last one
repeats). Used in-process (prwatchfix.Handler) and as an executable on PATH (a small `gh` file that calls main())."""
import json
import os
import subprocess
import sys

KINDS = ("core", "lite", "bare", "merge", "ctx", "threads", "activity", "reviews", "runs", "jobs", "status", "rules", "branch",
         "app", "other")


def classify(argv):
    """The kind of a call. GraphQL: the core query by what it reads of the head's checks (`core` every context, `merge` the merge facts, `lite`
    the rollup's state and count, `bare` none), a contexts page, a threads page. REST: the fallback's Actions,
    status, rules, branch and app reads, the branch activity, the reviews."""
    text = " ".join(argv)
    if "graphql" in argv:
        if "isDraft title body" in text:
            return "merge"
        if "object(oid" in text:
            return "ctx"
        if "reviewThreads(first:100,after" in text:
            return "threads"
        if "contexts{totalCount}" in text:
            return "lite"
        if "head:commits(last:1){nodes{commit{oid}}}" in text:
            return "bare"
        return "core"
    if "/activity" in text:
        return "activity"
    if text.rstrip().endswith("/reviews"):
        return "reviews"
    if "/actions/runs?head_sha=" in text:
        return "runs"
    if "/actions/runs/" in text and "/jobs" in text:
        return "jobs"
    if "/commits/" in text and "/status" in text:
        return "status"
    if "/rules/branches/" in text:
        return "rules"
    if "/branches/" in text:
        return "branch"
    if text.rstrip().endswith("apps/github-actions"):
        return "app"
    return "other"


def respond(script, kind, index):
    """(returncode, stdout, stderr) for the index-th call of this kind, or raise what the script says."""
    seq = script.get(kind)
    if not seq:
        return 1, "", "no fixture for %s" % kind
    item = seq[min(index, len(seq) - 1)]
    if isinstance(item, dict) and "_raise" in item:
        if item["_raise"] == "OSError":
            raise OSError("gh not found")
        raise subprocess.TimeoutExpired("gh", 30)
    if isinstance(item, dict) and "_fail" in item:
        f = item["_fail"]
        return f.get("rc", 1), f.get("stdout", ""), f.get("stderr", "")
    if isinstance(item, dict) and "_text" in item:
        return 0, item["_text"], ""
    return 0, json.dumps(item), "eight-line hint on stderr\n" * 8


def main():
    d = os.environ["FAKE_GH_DIR"]
    script = json.load(open(os.path.join(d, "script.json")))
    kind = classify(sys.argv[1:])
    cpath = os.path.join(d, "count-%s" % kind)
    try:
        index = int(open(cpath).read())
    except (OSError, ValueError):
        index = 0
    with open(cpath, "w") as fh:
        fh.write(str(index + 1))
    with open(os.path.join(d, "calls.log"), "a") as fh:
        fh.write(kind + " " + " ".join(sys.argv[1:])[:300].replace("\n", " ") + "\n")
    try:
        rc, out, err = respond(script, kind, index)
    except OSError:
        sys.exit(127)
    except subprocess.TimeoutExpired:
        import time
        time.sleep(60)
        sys.exit(1)
    sys.stdout.write(out)
    sys.stderr.write(err)
    sys.exit(rc)
