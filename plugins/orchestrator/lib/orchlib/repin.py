"""Move an open merge question to its PR's new head, when the head is the approved change on a newer base and nothing
about the PR that was read when the question was filed has changed.

Order, so that no lock is held while the network is read: the question is copied under the lock; the PR is read, the
commits compared (`prsame`), and the PR read again at least SETTLE seconds later; then, under the lock again, the file
must still be the copy, and only the commit in it changes. Every path that is not a full pass writes nothing.

The exit codes are the exceptions: `Final` 1 (withdraw and ask again), `address.BadInput` 2, `address.Refused` 3,
`mergeask.CannotJudge` 4 (the question stays; run again).
"""
from __future__ import annotations

import copy
import os
import subprocess
import time

from . import address, config, mergeask, private, profilelines, prsame, prwatch, questions, repoid, roster

BadInput = address.BadInput
Refused = address.Refused
CannotJudge = mergeask.CannotJudge
SETTLE = 60
POLICY_KEY, POLICY_ON = "question-survives", "identical-rebase"
TRAIL = "same change, rebased:"
_GREEN = ("success", "neutral", "skipped")


class Final(Exception):
    """A final no: the change differs, a check is red or missing, or something about the PR changed."""


def _valid_merge(merge):
    if not isinstance(merge, dict):
        return False
    commented, reviews, number = merge.get("commented"), merge.get("reviews"), merge.get("pr")
    return (repoid.valid_owner_repo(merge.get("repo")) and type(number) is int and number > 0
            and all(prsame.is_sha(merge.get(k)) for k in ("head", "title", "body"))
            and isinstance(merge.get("base"), str) and bool(merge["base"])
            and (commented is None or (isinstance(commented, str) and roster.valid_iso(commented)))
            and isinstance(reviews, list)
            and all(isinstance(r, list) and len(r) == 3 and type(r[0]) is int and isinstance(r[1], str)
                    and isinstance(r[2], str) for r in reviews))


def _policy_text(path):
    """The file's text, or None when there is none. One that exists and cannot be read refuses: it may say off."""
    text, ok = config.read_optional(path)
    if not ok:
        raise Refused("%s is off: %s cannot be read" % (POLICY_KEY, path))
    return text


def require_policy(env, repo):
    """Raise Refused unless the person's `question-survives` line for `repo` (`<owner>/<repo>`) says to re-pin: the
    global policy, or the repo's personal file over it."""
    owner, name = repo.split("/", 1)
    personal = repoid.profile_path_of_key(env, {"host": "github.com", "owner": owner, "repo": name})
    choice = profilelines.policy_choice(_policy_text(config.policy_path(env)), _policy_text(personal))
    value = choice.get(POLICY_KEY, (None, "off"))[1].strip().lower()
    if value != POLICY_ON:
        unknown = "" if value == "off" else " (%s is not a value of it)" % prwatch.clean(value)
        raise Refused("the %s policy is off%s: ask again, or set `- %s: %s`" % (POLICY_KEY, unknown, POLICY_KEY,
                                                                               POLICY_ON))


def _locked_copy(records, name, token):
    """(path, bytes, data) of the open question, for a caller that holds the lock: the holder, and repaired."""
    questions._holder(records, token)
    questions.repair(records)
    folder, path = questions._find(records, name, ("open",))
    if folder is None:
        raise Refused("%s is not open" % name)
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        data = questions._question_file(path)
    except BadInput as exc:
        raise Refused(str(exc))
    return path, raw, data


def _read(merge, to, read_through, run, env, sleep):
    """One read of the PR against the question's facts: the snapshot two reads must agree on."""
    repo, number = merge["repo"], merge["pr"]
    try:
        core = prwatch.read_pr(repo, number, run, sleep=sleep, env=env)
        facts = prwatch.merge_facts(repo, number, run, env)
    except (prwatch.GhFail, prwatch.ParseFail) as exc:
        raise CannotJudge("cannot read %s#%d: %s" % (repo, number, exc.detail))
    if core["state"] != "OPEN":
        raise Final("the PR is not open (%s)" % prwatch.clean(core["state"]))
    if facts["draft"]:
        raise Final("the PR is a draft")
    if core["head"] != to or facts["head"] != to:
        raise Final("the PR's head is %s, not --to" % prwatch.clean(core["head"])[:7])
    if (core["head_repo"] or "").lower() != repo:
        raise Final("the head is in another repository")
    if core["base_ref"] != merge["base"]:
        raise Final("the PR's base branch changed")
    for field in ("title", "body"):
        if mergeask.digest(facts[field]) != merge[field]:
            raise Final("the PR's %s changed since the question" % field)
    if core["unresolved"]:
        raise Final("the PR has %d unresolved threads" % core["unresolved"])
    if core["mergeable_read"] == "CONFLICTING":
        raise Final("the PR conflicts with its base")
    if core["mergeable_read"] != "MERGEABLE":
        raise CannotJudge("GitHub does not know yet whether the PR is mergeable: run again")
    if core["base_tip"] is None:
        raise CannotJudge("the tip of the base branch cannot be read")
    if core["checks"].get("src") != "rollup":
        raise CannotJudge("this token cannot read check runs: a re-pin needs them")
    _reviews_stand(merge, facts["reviews"], core["author"])
    if any(r["state"] == "APPROVED" and not r["bot"] for r in facts["reviews"]):
        raise Final("a human approval exists: its count in the question would no longer be true")
    _comment_read(merge, facts["comments"], facts["more_comments"], read_through)
    return {"base_tip": core["base_tip"], "unresolved": core["unresolved"],
            "title": facts["title"], "body": facts["body"], "comments": [(c["id"], c["at"]) for c in facts["comments"]],
            "reviews": sorted((r["id"], r["state"], r["at"]) for r in facts["reviews"]),
            "outcomes": core["checks"]["all_outcomes"]}


def _reviews_stand(merge, reviews, author):
    """Only the PR's author may have added or changed a review. A stored one that is gone has no login to show it was
    the author's."""
    stored = {r[0]: (r[1], r[2]) for r in merge["reviews"]}
    for r in reviews:
        if stored.get(r["id"]) == (r["state"], r["at"]):
            continue
        if not author or (r["login"] or "").casefold() != author.casefold():
            raise Final("review %s by %s is new or changed since the question"
                        % (prwatch.clean(r["id"]), prwatch.clean(r["login"] or "-")))
    gone = set(stored) - {r["id"] for r in reviews}
    if gone:
        raise Final("review %d of the question is gone" % min(gone))


def _comment_read(merge, comments, more, read_through):
    """A refusal names every comment newer than the stored one, and --read-through passes them all by the newest one's
    time. It is stored, so it must be that comment's own time: a later one would mark every comment up to it as read."""
    if not comments:
        if read_through is not None:
            raise CannotJudge("the PR has no comment: run again without --read-through")
        return
    if not all(isinstance(c["at"], str) and roster.valid_iso(c["at"]) for c in comments):
        raise CannotJudge("a comment's time cannot be read")
    new = [c for c in comments if merge["commented"] is None or c["at"] > merge["commented"]]
    if more and len(new) == len(comments):
        # before the --read-through match: a comment past the page was never named, so no value can cover it
        raise Final("the %d newest comments are all new and the PR has more: too many to name"
                    % prwatch.NEWEST_COMMENTS)
    at = comments[0]["at"]
    if at == read_through:
        return
    if not new and read_through is None:
        return
    named = "; ".join("comment %s by %s, updated %s"
                      % (prwatch.clean(c["id"]), prwatch.clean(c["login"] or "-"), prwatch.clean(c["at"]))
                      for c in new or comments[:1])
    if len(new) > 1:
        verdict = "are new: read each; if none bears on the merge"
    else:
        state = "is new" if new else "is the newest and --read-through does not name it"
        verdict = "%s: read it; if it does not bear on the merge" % state
    raise CannotJudge("%s, %s, run again with --read-through %s" % (named, verdict, prwatch.clean(at)))


def _check_rule(approved, outcomes):
    """The new head's checks (`[key, outcome, passed]` rows) against the approved head's. A key that reads skipped
    but had a passing leg needs a passing leg again: its outcome cannot read success while a leg is still skipped."""
    new = {tuple(k): o for k, o, _ in outcomes}
    passed = {tuple(k): p for k, _, p in outcomes}
    red = sorted(k for k, o in new.items() if o == "red")
    if red:
        raise Final("a check on the new head is red: %s" % prwatch.clean(red[0][-1]))
    if any(o == "pend" for o in new.values()):
        raise CannotJudge("checks on the new head are still pending")
    if not new:
        raise Final("the new head has no checks")
    for key, was, had_passed in sorted((tuple(k), o, p) for k, o, p in approved):
        now = new.get(key)
        if was == "skipped":
            if had_passed and not passed.get(key):
                raise Final("check %s is %s on the new head" % (prwatch.clean(key[-1]), now or "missing"))
            continue
        if now != "success" and not (was == "neutral" and now == "neutral"):
            raise Final("check %s is %s on the new head" % (prwatch.clean(key[-1]), now or "missing"))


def _repinned(data, old, new, read_through, now):
    """`data` moved from `old` to `new`: only the commit changes, and the context gains one trail line."""
    out = copy.deepcopy(data)
    for option in out["question"]["options"]:
        option["description"] = option["description"].replace(old, new)
    context = out.get("context")
    parts = [p if p.startswith(TRAIL) else p.replace(old, new) for p in context.split("; ")] if context else []
    parts.append("%s %s -> %s (%s)" % (TRAIL, old, new, address.stamp(now)))
    out["context"] = "; ".join(parts)
    out["merge"]["head"] = new
    if read_through is not None:
        out["merge"]["commented"] = read_through
    return out


def repin(records, qid, token, to, clone, read_through=None, check=False, run=subprocess.run, sleep=time.sleep,
          env=None, clock=time.monotonic, progress=lambda line: None, normalise=None, now=None):
    """Re-pin question `qid` to the head `to`; return the line that says what was done. `check` writes nothing."""
    name = questions._name(qid)
    env = os.environ if env is None else env
    if not prsame.is_sha(to):
        raise BadInput("--to takes the new head in full: 40 lower-case hex digits")
    if read_through is not None and not roster.valid_iso(read_through):
        raise BadInput("--read-through takes the newest comment's updatedAt, the value the refusal ends with")
    with address.locked(records):
        _path, raw, data = _locked_copy(records, name, token)
    merge = data.get("merge")
    if not _valid_merge(merge) or not isinstance(data.get("question"), dict):
        raise Refused("%s is not a merge question filed with --merge" % name)
    old = merge["head"]
    if to == old:
        raise BadInput("%s is already pinned to it" % name)
    require_policy(env, merge["repo"])

    progress("reading the PR twice: this takes about two minutes")
    first = _read(merge, to, read_through, run, env, sleep)
    started = clock()
    try:
        approved = prwatch.contexts_of(merge["repo"], merge["pr"], old, run, env)
    except (prwatch.GhFail, prwatch.ParseFail) as exc:
        refused = isinstance(exc, prwatch.ChecksRefused)
        raise CannotJudge("this token cannot read check runs: a re-pin needs them" if refused
                          else "cannot read the approved head's checks: %s" % exc.detail)
    verdict, reason = prsame.same_change(clone, merge["repo"], old, to, first["base_tip"], run=run, env=env,
                                         normalise=normalise)
    if verdict == prsame.DIFFERS:
        raise Final(reason)
    if verdict != prsame.SAME:
        raise CannotJudge(reason)
    sleep(max(0, SETTLE - (clock() - started)))
    second = _read(merge, to, read_through, run, env, sleep)
    changed = sorted(k for k in first if first[k] != second[k])
    if changed:
        raise CannotJudge("the PR changed between the two reads (%s): run again" % ", ".join(changed))
    _check_rule(approved, second["outcomes"])

    with address.locked(records):
        path, raw_now, data = _locked_copy(records, name, token)
        if raw_now != raw:
            raise Refused("%s changed while the PR was read: run again" % name)
        moved = _repinned(data, old, to, read_through, now)
        problem = mergeask.refusal(moved["question"], moved["context"], moved["merge"])
        if problem:
            raise Final("the re-pinned question would be refused: %s" % problem)
        if check:
            return "would re-pin %s: %s -> %s" % (path, old, to)
        private.make_dirs(questions._tmp(records))
        private.write_replace(path, questions._dump(moved), stage_dir=questions._tmp(records))
    return "re-pinned %s: %s -> %s" % (path, old, to)
