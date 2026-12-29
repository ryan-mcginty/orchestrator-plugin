"""Tests for orchlib.repin and `orch-questions repin`: the commits are real ones in a local source repo and its clone
(test_prsame's), `gh` is the prwatch tests' fake, and no time passes (the sleeps are recorded)."""
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-questions")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import address, mergeask, profilelines, prwatch, questions, repin
import prwatchfix as fx
from prwatchfix import Handler, check_run, core, status_ctx
from test_prsame import REPO, SameCase

TITLE, BODY = "feat: a thing", "the body\r\n"
AT = "2026-12-01T00:00:00Z"
LATER = "2026-12-02T00:00:00Z"
MIDDLE = "2026-12-01T12:00:00Z"


def ask(head):
    command = 'gh pr merge 7 --repo %s --squash --match-head-commit %s --subject "$t" --body "$b"; pins %s %s' % (
        REPO, head, mergeask.digest(TITLE), mergeask.digest(BODY))
    return {"question": "Merge the change now?", "header": "Merge", "multiSelect": False,
            "options": [{"label": "Merge it", "description": command}, {"label": "Wait", "description": "later"}]}


class RepinCase(SameCase):
    def setUp(self):
        super().setUp()
        self.records = os.path.join(self.tmp, "root", "effort")
        os.makedirs(self.records)
        address.set_state(self.records, "tok", 0, "online", name="orch-01")
        self.a, self.h, self.base = self.rebased()
        self.path = self.file(self.a)
        self.green = [check_run("unit"), check_run("docs", conclusion="SKIPPED")]
        self.sleeps = []
        self.policy("- question-survives: identical-rebase\n")

    def policy(self, text):
        self.write(os.environ["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md", text)

    def personal(self, text):
        return self.write(os.environ["CLAUDE_CONFIG_DIR"],
                          "orchestrator-profiles/github.com/%s.md" % REPO, text)

    def file(self, head, context="unblocks the next slice", **kw):
        merge = dict({"repo": REPO, "pr": 7, "head": head, "base": "main", "title": mergeask.digest(TITLE),
                      "body": mergeask.digest(BODY), "commented": None, "reviews": []}, **kw)
        return questions.add(self.records, "tok", ask(head), context=context, merge=merge)

    def pr(self, **kw):
        kw.setdefault("headRefOid", self.h)
        kw.setdefault("baseRef", {"target": {"oid": self.base}})
        kw.setdefault("headRepository", {"nameWithOwner": REPO})
        kw.setdefault("contexts", self.green)
        return core(**kw)

    def facts(self, head=None, **kw):
        kw.setdefault("title", TITLE)
        kw.setdefault("body", BODY)
        return fx.merge_page(head=head or self.h, **kw)

    def script(self, cores=None, merges=None, approved=None, **extra):
        out = {"core": cores or [self.pr()], "merge": merges or [self.facts()],
               "ctx": [fx.contexts_page(approved if approved is not None else self.green, oid=self.a)],
               "activity": [[]], "reviews": [[[]]]}
        out.update(extra)
        return out

    def repin(self, script=None, to=None, path=None, sleep=None, **kw):
        gh = Handler(script or self.script())
        kw.setdefault("normalise", self.match)
        kw.setdefault("token", "tok")
        token = kw.pop("token")

        def run(argv, **more):
            return gh(argv, **more) if os.path.basename(argv[0]) == "gh" else subprocess.run(argv, **more)

        def pause(seconds):
            self.sleeps.append(seconds)
            if sleep:
                sleep(seconds)

        prwatch.reset_caches()
        return repin.repin(self.records, os.path.basename(path or self.path), token, to or self.h, self.clone,
                           run=run, sleep=pause, env=dict(os.environ), **kw)

    def load(self, path=None):
        with open(path or self.path) as fh:
            return json.load(fh)

    def refused(self, kind, text, script=None, **kw):
        with open(self.path, "rb") as fh:
            before = fh.read()
        with self.assertRaises(kind) as cm:
            self.repin(script, **kw)
        self.assertIn(text, str(cm.exception))
        with open(self.path, "rb") as fh:
            if kw.get("sleep") is None:
                self.assertEqual(fh.read(), before)
        return str(cm.exception)


class Passes(RepinCase):
    def test_only_the_commit_changes(self):
        before = self.load()
        self.assertIn("re-pinned", self.repin())
        after = self.load()
        for option, old in zip(after["question"]["options"], before["question"]["options"]):
            self.assertEqual(option["description"], old["description"].replace(self.a, self.h))
            self.assertEqual(option["label"], old["label"])
        for key in ("question", "header", "multiSelect"):
            self.assertEqual(after["question"][key], before["question"][key])
        self.assertEqual(after["merge"], dict(before["merge"], head=self.h))
        self.assertRegex(after["context"], "^unblocks the next slice; same change, rebased: %s -> %s \\(.*Z\\)$"
                         % (self.a, self.h))
        self.assertEqual(after["id"], before["id"])
        self.assertGreater(max(self.sleeps), 50)

    def test_a_null_context_and_a_stale_base_oid(self):
        path = self.file(self.a, context=None)
        self.repin(self.script([self.pr(baseRefOid=self.c0)]), path=path)
        self.assertTrue(self.load(path)["context"].startswith(repin.TRAIL))

    def test_check_writes_nothing(self):
        with open(self.path, "rb") as fh:
            before = fh.read()
        self.assertIn("would re-pin", self.repin(check=True))
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_two_in_a_row(self):
        self.repin()
        base2 = self.commit([self.base], {"other.txt": "z\n"})
        h2 = self.commit([base2], {"f.txt": "one\nTWO\nthree\nfour\nfive\n"})
        first = self.h
        script = self.script([self.pr(headRefOid=h2, baseRef={"target": {"oid": base2}})], [self.facts(h2)])
        script["ctx"] = [fx.contexts_page(self.green, oid=first)]
        self.repin(script, to=h2)
        data = self.load()
        self.assertEqual(data["merge"]["head"], h2)
        trail = data["context"].split("; ")[1:]
        self.assertEqual([t.split(" (")[0] for t in trail],
                         ["%s %s -> %s" % (repin.TRAIL, self.a, first), "%s %s -> %s" % (repin.TRAIL, first, h2)])
        self.assertEqual(data["merge"]["title"], mergeask.digest(TITLE))

    def test_the_author_s_own_review(self):
        self.repin(self.script(merges=[self.facts(reviews=[(3, "COMMENTED", AT, "Example-User")])]))


class Checks(RepinCase):
    def case(self, approved, on_head):
        self.green = on_head
        return self.script([self.pr()], approved=approved)

    def test_passes(self):
        for approved, on_head in (
                ([check_run("u", conclusion="SKIPPED")], [check_run("u")]),
                ([check_run("u", conclusion="NEUTRAL")], [check_run("u", conclusion="NEUTRAL")]),
                ([check_run("u", conclusion="NEUTRAL")], [check_run("u")]),
                ([check_run("u", conclusion="SKIPPED")], [check_run("v")]),
                ([check_run("u", status="IN_PROGRESS", conclusion=None)], [check_run("u")]),
                ([check_run("u", conclusion="CANCELLED")], [check_run("u")])):
            self.repin(self.case(approved, on_head), check=True)

    def test_final(self):
        ok = [check_run("u")]
        for approved, on_head, text in (
                ([check_run("u", conclusion="SKIPPED")], [check_run("u", conclusion="FAILURE")], "red"),
                (ok, [check_run("u", conclusion="SKIPPED")], "is skipped"),
                (ok, [check_run("u", conclusion="NEUTRAL")], "is neutral"),
                (ok, [check_run("v")], "is missing"),
                (ok + [status_ctx("u")], ok, "is missing"),
                ([check_run("u", conclusion="FAILURE")], [check_run("v")], "is missing"),
                ([], [], "no checks"),
                ([], [check_run("u", conclusion="FAILURE"), check_run("v", "QUEUED", None)], "red")):
            self.refused(repin.Final, text, self.case(approved, on_head))

    def test_a_check_with_a_skipped_leg_beside_a_passed_one(self):
        def legs(*conclusions):
            return [check_run("u", conclusion=c, suite="S") for c in conclusions]

        both = legs("SUCCESS", "SKIPPED")
        self.repin(self.case(both, both), check=True)
        self.repin(self.case(legs("SKIPPED", "SKIPPED"), legs("SKIPPED")), check=True)
        self.repin(self.case(legs("SKIPPED"), [check_run("v")]), check=True)
        for on_head, text in (([check_run("v")], "is missing"), (legs("SKIPPED", "SKIPPED"), "is skipped")):
            self.refused(repin.Final, text, self.case(both, on_head))

    def test_pending(self):
        for on_head in ([check_run("u", "IN_PROGRESS", None)], [check_run("v", "QUEUED", None)]):
            self.refused(repin.CannotJudge, "pending", self.case([check_run("u")], on_head))

    def test_only_a_rollup_is_judged(self):
        refusal = {"_fail": {"rc": 1, "stdout": json.dumps(fx.refusal_body(1)), "stderr": "gh: Resource not "
                             "accessible by personal access token"}}
        self.refused(repin.CannotJudge, "cannot read check runs", self.script(ctx=[refusal]))
        lite = fx.core_lite(headRefOid=self.h, baseRef={"target": {"oid": self.base}},
                            headRepository={"nameWithOwner": REPO})
        runs = self.script([fx.refusal(1)], lite=[lite], runs=[fx.runs_pages()], status=[fx.status_body()],
                           rules=[[[]]], branch=[{"protected": False}])
        self.refused(repin.CannotJudge, "cannot read check runs", runs)


class Facts(RepinCase):
    def test_each_fact(self):
        for core_kw, facts_kw, kind, text in (
                (dict(state="CLOSED"), {}, repin.Final, "not open"),
                ({}, dict(draft=True), repin.Final, "draft"),
                (dict(headRefOid="f" * 40), {}, repin.Final, "head is"),
                (dict(headRepository={"nameWithOwner": "other/fork"}), {}, repin.Final, "another repository"),
                (dict(baseRefName="release"), {}, repin.Final, "base branch changed"),
                ({}, dict(title="feat: another"), repin.Final, "title changed"),
                ({}, dict(body="another"), repin.Final, "body changed"),
                (dict(threads=[False]), {}, repin.Final, "1 unresolved"),
                (dict(mergeable="CONFLICTING"), {}, repin.Final, "conflicts"),
                (dict(mergeable="UNKNOWN"), {}, repin.CannotJudge, "mergeable"),
                (dict(baseRef=None), {}, repin.CannotJudge, "tip of the base"),
                ({}, dict(reviews=[(3, "COMMENTED", AT, "copilot-pull-request-reviewer")]), repin.Final,
                 "review 3")):
            with self.subTest(text):
                self.refused(kind, text, self.script([self.pr(**core_kw)], [self.facts(**facts_kw)]))

    def test_a_human_approval(self):
        for login in ("r", None):
            path = self.file(self.a, reviews=[[3, "APPROVED", AT]])
            with self.assertRaises(repin.Final) as cm:
                self.repin(self.script(merges=[self.facts(reviews=[(3, "APPROVED", AT, login)])]), path=path)
            self.assertIn("a human approval exists", str(cm.exception))
        path = self.file(self.a, reviews=[[3, "APPROVED", AT]])
        self.repin(self.script(merges=[self.facts(reviews=[(3, "APPROVED", AT, "b")], bots=("b",))]), path=path,
                   check=True)

    def test_the_same_change_verdicts(self):
        other = self.commit([self.base], {"f.txt": "other\n"})
        self.refused(repin.Final, "tree", self.script([self.pr(headRefOid=other)], [self.facts(other)]), to=other)
        gone = "1" * 40
        self.refused(repin.CannotJudge, "fetching the new head", self.script(
            [self.pr(headRefOid=gone)], [self.facts(gone)]), to=gone)

    def test_a_stored_review(self):
        path = self.file(self.a, reviews=[[3, "APPROVED", AT]])
        self.repin(self.script(merges=[self.facts(reviews=[(3, "APPROVED", AT, "r")], bots=("r",))]), path=path,
                   check=True)
        for reviews, text in (([(3, "DISMISSED", AT, "r")], "new or changed"), ([], "review 3 of the question is gone"),
                              ([(3, "APPROVED", LATER, None)], "new or changed")):
            with self.assertRaises(repin.Final) as cm:
                self.repin(self.script(merges=[self.facts(reviews=reviews)]), path=path)
            self.assertIn(text, str(cm.exception))

    def test_comments(self):
        for author in ("someone", "example-user"):
            script = self.script(merges=[self.facts(comments=[(9, LATER, author)])])
            got = self.refused(repin.CannotJudge, "--read-through " + LATER, script)
            self.assertIn("comment 9 by %s, updated %s" % (author, LATER), got)
        self.refused(repin.CannotJudge, "is new", script, read_through=AT)
        self.repin(script, read_through=LATER)
        self.assertEqual(self.load()["merge"]["commented"], LATER)

    def two_new(self, *more):
        return self.script(merges=[self.facts(comments=list(more) + [(10, LATER, "b"), (9, MIDDLE, "a")])])

    def test_every_new_comment_is_named(self):
        script = self.two_new()
        got = self.refused(repin.CannotJudge, "--read-through " + LATER, script)
        self.assertIn("comment 10 by b, updated %s" % LATER, got)
        self.assertIn("comment 9 by a, updated %s" % MIDDLE, got)
        self.assertTrue(got.endswith("--read-through " + LATER), got)
        self.repin(script, read_through=LATER)
        self.assertEqual(self.load()["merge"]["commented"], LATER)

    def test_a_comment_read_before_is_not_named(self):
        path = self.file(self.a, commented=MIDDLE)
        with self.assertRaises(repin.CannotJudge) as cm:
            self.repin(self.two_new(), path=path)
        self.assertIn("comment 10 by b", str(cm.exception))
        self.assertNotIn("comment 9 ", str(cm.exception))

    def test_a_third_comment_after_the_first_refusal(self):
        self.refused(repin.CannotJudge, "--read-through " + LATER, self.two_new())
        newer = "2026-12-03T00:00:00Z"
        got = self.refused(repin.CannotJudge, "--read-through " + newer, self.two_new((11, newer, "c")),
                           read_through=LATER)
        for ident in ("comment 11 by c", "comment 10 by b", "comment 9 by a"):
            self.assertIn(ident, got)

    def page(self, times, **kw):
        rows = [(100 + i, at, "u") for i, at in enumerate(times)]
        return self.script(merges=[self.facts(comments=rows, **kw)])

    def test_too_many_new_to_name(self):
        times = ["2026-12-02T00:00:%02dZ" % s for s in range(19, -1, -1)]
        for read_through in (None, times[0]):
            got = self.refused(repin.Final, "too many to name", self.page(times, more_comments=True),
                               read_through=read_through)
            self.assertIn("the 20 newest comments are all new", got)

    def test_a_full_page_with_an_old_comment_is_not_final(self):
        times = ["2026-12-02T00:00:%02dZ" % s for s in range(19, 0, -1)] + [AT]
        path = self.file(self.a, commented=AT)
        self.repin(self.page(times, more_comments=True), path=path, read_through=times[0], check=True)

    def test_a_full_page_with_nothing_behind_is_named(self):
        times = ["2026-12-02T00:00:%02dZ" % s for s in range(19, -1, -1)]
        got = self.refused(repin.CannotJudge, "--read-through " + times[0], self.page(times))
        for i in range(20):
            self.assertIn("comment %d by u" % (100 + i), got)

    def test_a_comment_no_later_than_the_stored_one(self):
        path = self.file(self.a, commented=LATER)
        for at in (LATER, AT):
            self.repin(self.script(merges=[self.facts(comments=[(9, at, "u")])]), path=path, check=True)


class ReadThrough(RepinCase):
    def test_a_value_later_than_the_newest_comment_with_nothing_new(self):
        path = self.file(self.a, commented=AT)
        script = self.script(merges=[self.facts(comments=[(9, AT, "u")])])
        with self.assertRaises(repin.CannotJudge) as cm:
            self.repin(script, path=path, read_through=LATER)
        self.assertIn("comment 9 by u, updated %s" % AT, str(cm.exception))
        self.assertEqual(self.load(path)["merge"]["commented"], AT)

    def test_a_value_on_a_pr_with_no_comment(self):
        self.refused(repin.CannotJudge, "the PR has no comment", read_through=LATER)

    def test_the_second_read_is_compared_too(self):
        script = self.script(merges=[self.facts(comments=[(9, LATER, "u")]), self.facts()])
        self.refused(repin.CannotJudge, "the PR has no comment", script, read_through=LATER)


class StoredCommentTime(RepinCase):
    def test_it_stays_without_read_through(self):
        path = self.file(self.a, commented=LATER)
        self.repin(path=path)
        self.assertEqual(self.load(path)["merge"]["commented"], LATER)


class BetweenTheReads(RepinCase):
    def test_a_comment_in_the_newest_one_s_second(self):
        script = self.script(merges=[self.facts(comments=[(9, LATER, "u")]),
                                     self.facts(comments=[(9, LATER, "u"), (8, LATER, "v")])])
        self.refused(repin.CannotJudge, "between the two reads (comments)", script, read_through=LATER)

    def two(self, core_kw=None, facts_kw=None):
        first = self.pr()
        cores = [first, first, self.pr(**(core_kw or {}))]
        return self.script(cores, [self.facts(), self.facts(**(facts_kw or {}))])

    def test_what_changed(self):
        moved = self.commit([self.base], {"other.txt": "moved\n"})
        for core_kw, facts_kw, kind, text in (
                (dict(contexts=[check_run("unit"), check_run("new")]), None,
                 repin.CannotJudge, "outcomes"),
                (None, dict(comments=[(9, LATER, "u")]), repin.CannotJudge, "is new"),
                (None, dict(reviews=[(4, "APPROVED", AT, "r")]), repin.Final, "review 4"),
                (None, dict(reviews=[(4, "COMMENTED", AT, "example-user")]), repin.CannotJudge, "reviews"),
                (None, dict(title="retitled"), repin.Final, "title changed"),
                (dict(baseRef={"target": {"oid": moved}}), None, repin.CannotJudge, "base_tip")):
            with self.subTest(text):
                self.refused(kind, text, self.two(core_kw, facts_kw))

    def test_the_holder_or_the_file_changes(self):
        def new_holder(seconds):
            if seconds > 50:
                address.set_state(self.records, "tok2", address.read(self.records)["epoch"], "online", name="o2")

        with self.assertRaises(address.Refused):
            self.repin(sleep=new_holder)
        self.assertEqual(self.load()["merge"]["head"], self.a)

    def test_the_question_answered_meanwhile(self):
        def answered(seconds):
            if seconds > 50:
                questions.answer(self.records, os.path.basename(self.path), "tok", "Wait")

        with self.assertRaises(address.Refused) as cm:
            self.repin(sleep=answered)
        self.assertIn("is not open", str(cm.exception))

    def test_the_file_rewritten_meanwhile(self):
        def noted(seconds):
            if seconds > 50:
                questions.mark_notified(self.records, os.path.basename(self.path), "tok")

        with self.assertRaises(address.Refused) as cm:
            self.repin(sleep=noted)
        self.assertIn("changed while", str(cm.exception))
        self.assertEqual(self.load()["merge"]["head"], self.a)


class Policy(RepinCase):
    def off(self, text="policy is off"):
        self.refused(address.Refused, text)

    def test_off_without_a_line_or_with_another_value(self):
        for text in ("", "- question-survives: off\n"):
            self.policy(text)
            self.off()
        self.policy("- question-survives: yes\n")
        self.off("(yes is not a value of it)")
        os.unlink(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md"))
        self.off()

    def test_the_value_is_stripped_and_lower_cased(self):
        self.policy("- question-survives:   Identical-Rebase  \n")
        self.repin(check=True)

    def test_the_personal_file_overrides_in_either_direction(self):
        self.personal("- question-survives: off\n")
        self.off()
        self.policy("")
        self.personal("- question-survives: identical-rebase\n")
        self.repin(check=True)

    def test_a_mixed_case_repo_finds_its_lower_case_personal_file(self):
        self.personal("- question-survives: off\n")
        with self.assertRaises(address.Refused):
            repin.require_policy(dict(os.environ), mergeask.parse_target("Example-Org/Example-Repo#1")[0])

    def test_a_file_that_cannot_be_read(self):
        path = self.personal("x")
        with open(path, "wb") as fh:
            fh.write(b"\xff\xfe")
        self.off("cannot be read")
        os.unlink(path)
        os.makedirs(path)
        self.off("cannot be read")

    def test_a_shared_line_is_reported_and_not_applied(self):
        shared = "## Review channel\n\n- Default: question-survives: identical-rebase\n"
        view, warnings = profilelines.effective(shared, None, None)
        self.assertIn("personal-only key", " ".join(warnings))
        self.assertNotIn("question-survives", " ".join(view))

    def test_nothing_is_read_when_it_is_off(self):
        self.policy("")
        gh = self.script([{"_raise": "OSError"}])
        with self.assertRaises(address.Refused):
            self.repin(gh)
        self.assertEqual(self.sleeps, [])


class Input(RepinCase):
    def test_bad_input(self):
        for kw, text in ((dict(to="abc"), "--to"), (dict(to=self.a), "already pinned"),
                         (dict(read_through="yesterday"), "--read-through")):
            self.refused(address.BadInput, text, **kw)
        self.refused(address.BadInput, "pass --clone", normalise=lambda url: None)

    def test_not_the_holder(self):
        self.refused(address.Refused, "token", token="other")

    def test_no_valid_merge_field(self):
        for change in ({"pr": 0}, {"pr": True}, {"repo": "h/o/r"}, {"head": "abc"}, {"base": ""},
                       {"commented": "x"}, {"reviews": [[1, 2, 3]]}, None):
            with self.subTest(change=change):
                data = self.load()
                if change is None:
                    del data["merge"]
                else:
                    data["merge"] = dict(data["merge"], **change)
                path = os.path.join(os.path.dirname(self.path), "q-20261201T000000.000000Z-1-abcdef01.json")
                data["id"] = os.path.basename(path)[:-5]
                with open(path, "w") as fh:
                    json.dump(data, fh)
                with self.assertRaises(address.Refused):
                    self.repin(path=path)
                os.unlink(path)

    def test_a_result_add_would_refuse_is_not_written(self):
        data = self.load()
        data["question"]["options"][1]["description"] = "was " + self.h[:9]
        with open(self.path, "w") as fh:
            json.dump(data, fh)
        self.refused(repin.Final, "would be refused")


class Cli(RepinCase):
    def cli(self, script, *args, expect):
        folder = os.path.join(self.tmp, "fake")
        shutil.rmtree(folder, True)
        os.makedirs(folder)
        with open(os.path.join(folder, "script.json"), "w") as fh:
            json.dump(script, fh)
        with open(os.path.join(folder, "gh"), "w") as fh:
            fh.write("#!%s\nimport sys\nsys.path.insert(0, %r)\nimport fakegh\nfakegh.main()\n" % (sys.executable, HERE))
        os.chmod(os.path.join(folder, "gh"), 0o700)
        env = dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"], FAKE_GH_DIR=folder)
        proc = subprocess.run([sys.executable, CLI, "repin", os.path.basename(self.path), "--dir", self.records,
                               "--clone", self.clone] + list(args), capture_output=True, text=True, timeout=120,
                              env=env)
        self.assertEqual(proc.returncode, expect, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        return proc.stderr

    def test_each_exit(self):
        args = ("--token", "tok", "--to", self.h)
        script = self.script([self.pr(state="CLOSED")])
        self.assertIn("withdraw and ask again", self.cli(script, *args, expect=1))
        self.assertIn("about two minutes", self.cli(script, *args, expect=1))
        self.cli(script, "--token", "tok", "--to", "abc", expect=2)
        self.cli(script, "--token", "no", "--to", self.h, expect=3)
        self.cli({"core": [{"_fail": {"rc": 1, "stderr": "boom"}}]}, *args, expect=4)


if __name__ == "__main__":
    unittest.main()
