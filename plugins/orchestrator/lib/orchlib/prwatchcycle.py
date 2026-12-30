"""One read of a PR, evaluated and rendered: the part of `orch-pr-watch` both its one-shot read and its watch loop run.

Lives in `lib/` so the rules it applies (arming, the lines it prints) are testable and changeable apart from the
script's argument parsing and loop. The test-only hooks (`ORCH_PR_WATCH_TEST_*`) and the clock are read here and
imported back by the script."""
import os
import subprocess
import time

from orchlib import prwatch, prwatchstate

TEST_PREFIX = "ORCH_PR_WATCH_TEST_"  # test-only hooks: SPACING, QUEUE_WAIT, NOW, SETTLE, BLOCKED_HOLD, NO_CHECKS_WAIT (seconds), MAX_READS


def hook(name, cast=float):
    value = os.environ.get(TEST_PREFIX + name)
    return None if value is None else cast(value)


def clock():
    forced = hook("NOW")
    return time.time() if forced is None else forced


def arm_note(armed, view_text, record, head):
    """The `!` line for an arm that no post-readiness watcher backs, else None. `--arm` without `--watch` only takes
    the baseline, and its `ARMED` line shows the same whether a watcher exists or not; the view of the watcher record
    (`watch_view`'s text) says whether one does, and the record's head whether it watches this head."""
    if not armed:
        return None
    if not prwatchstate.is_post_readiness(view_text):
        return "armed with no watcher: run --watch"
    watched = (record or {}).get("head")
    if watched and not prwatch.same_head(watched, head):  # a record with no head cannot be compared: no claim
        return "armed on %s, the watcher is on %s: run --watch on this head" % (head[:7], watched[:7])
    return None


def other_home_note(ctx, script_path):
    """A baseline missing from this home may sit in the plugin data dir (the seat armed without --dir).
    `script_path` is the running script's real path: the data dir is found from the install layout it sits in."""
    if not ctx.store.records:
        return ""
    found = prwatchstate.pointer.data_dir_for(ctx.args.data_dir, os.environ, script_path)
    if not found:
        return ""
    other = prwatchstate.Store(os.path.join(found, "pr-watch"), None, ctx.repo, ctx.n)
    return "; a state file for this PR exists in the plugin data dir" if os.path.exists(other.path) else ""


def cycle(ctx, arm_mode, reader, script_path, prior_age=None, prev_watch=None, sleep=time.sleep):
    """One read, evaluated and rendered. Returns {"lines", "ev", "facts", "refused", "armed", "now"}.
    Raises prwatch.GhFail / prwatch.ParseFail / ValueError (an unreadable state file), and whatever `sleep` raises: the
    read's own waits (mergeability, the merge queue) call it, before any state is written."""
    args, store = ctx.args, ctx.store
    now = clock()
    # Every state write is below this call: a `Stopped` raised from `sleep` inside it leaves the state file unchanged.
    settle = hook("SETTLE")
    green_settle = None
    if args.until == "green":
        green_settle = prwatch.SETTLE if settle is None else settle
    facts = prwatch.read_pr(ctx.repo, ctx.n, subprocess.run, sleep=sleep, reviewer=args.reviewer,
                            prior_mergeable_age=prior_age, spacing=hook("SPACING"), queue_wait=hook("QUEUE_WAIT"),
                            checks_from=args.checks_from, since=args.since, green_settle=green_settle)
    state = store.load()
    ev = prwatch.evaluate(facts, ctx.head, state["baseline"], now)
    armed, note, refused = False, None, False
    if arm_mode:
        if not prwatch.same_head(facts["head"], ctx.head):
            note, refused = "NOT ARMED head moved: head=%s wanted=%s" % (facts["head"][:7], ctx.head[:7]), True
        elif arm_mode == "arm" and ev["since"]:
            note = "NOT ARMED unhandled %s; --rearm to acknowledge" % ev["since_detail"]
        else:
            last = max([c["id"] for c in prwatch.human_comments(facts, 0)] or [0])
            store.arm(facts["head"], facts["review"]["review_ids"], last, facts["checks"]["red"], now,
                      red_keys=facts["checks"]["red_keys"], base_tip=facts["base_tip"])
            state = store.load()
            ev = prwatch.evaluate(facts, ctx.head, state["baseline"], now)
            armed = True
    record = state["watch"]
    text, watch_flag = prwatchstate.watch_view(record, now, bool(record) and prwatchstate.pid_alive(record["pid"]))
    prev = state["readers"].get(reader)
    view = {"now": now, "baseline": state["baseline"], "watch": text, "prev_watch": prev_watch, "armed": armed,
            "read": None if not prev else now - prwatchstate.epoch(prev["at"])}
    shown = prwatch.render(ctx.repo, ctx.n, facts, ev, ctx.head, view)
    lines = [shown["line1"], shown["line2"]] + ["TRIGGER %s %s" % (n, d) for n, d in ev["triggers"]]
    if note:
        lines.append(note)
    flags = list(ev["flags"])
    if ev["baseline"] == "none":
        flags = [f + other_home_note(ctx, script_path) if f.startswith("baseline=none") else f for f in flags]
    if watch_flag:
        flags.append(watch_flag)
    # asked on every cycle, not only a one-shot's: a `--watch --arm` run writes its own record before its first read
    # (`watch_started`), so it reads `running` on its own head and the note stays silent for it
    unwatched = arm_note(armed, text, record, ctx.head)
    if unwatched:
        flags.append(unwatched)
    lines += ["! " + f for f in flags] + prwatch.change_lines(shown["fields"], prev)
    if not refused:
        store.record_read(reader, shown["fields"], now)
    return {"lines": lines, "ev": ev, "facts": facts, "refused": refused, "armed": armed, "now": now}
