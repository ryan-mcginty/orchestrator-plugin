"""Tests for merge questions on disk (orchlib.mergeask and `orch-questions add --merge`): what is read and stored, the
refusals, and the form's reply to a question whose file changed. `gh` is the fake of the prwatch tests."""
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import address, mergeask, questions
import prwatchfix as fx
from prwatchfix import Handler, core
from test_questions import QuestionsCase

HEAD = "0123456789abcdef0123456789abcdef01234567"
TITLE, BODY = "feat: a thing", "line one\r\nline two\n\n"
TD, BD = mergeask.digest(TITLE), mergeask.digest(BODY)
# The hand-off command as the carrying-a-pr skill gives it, filled in.
HANDOFF = """t=$(gh pr view 7 --repo example-org/example-repo --json title --jq .title) &&
  b=$(gh pr view 7 --repo example-org/example-repo --json body --jq '.body // ""') &&
  dt=$(printf %%s "$t" | git hash-object --stdin) &&
  d=$(printf %%s "$b" | git hash-object --stdin) &&
  if [ "$dt" = %s ] && [ "$d" = %s ]; then
    gh pr merge 7 --repo example-org/example-repo --squash --match-head-commit %s --subject "$t (#N)" --body "$b"
  else echo "the PR title or body changed since the question: re-ask" >&2; false; fi""" % (TD, BD, HEAD)


def merge_field(**kw):
    out = {"repo": fx.REPO, "pr": 7, "head": HEAD, "base": "main", "title": TD, "body": BD, "commented": None,
           "reviews": []}
    out.update(kw)
    return out


def ask(command=HANDOFF, question="Merge the change now?", header="Merge", label="Merge it", extra="Wait."):
    return {"question": question, "header": header, "multiSelect": False,
            "options": [{"label": label, "description": command}, {"label": "Wait", "description": extra}]}


def refusal(q=None, context=None, **kw):
    return mergeask.refusal(q or ask(), context, merge_field(**kw))


class RefusalTests(unittest.TestCase):
    def test_the_hand_off_command_passes(self):
        self.assertIsNone(refusal())
        self.assertIsNone(refusal(context="unblocks the next slice"))

    def test_the_command_in_prose_and_backticks(self):
        one = 'Run `gh pr merge 7 --squash --match-head-commit %s --subject="$t" --body "$b"`; titles %s and %s.' % (
            HEAD, TD, BD)
        self.assertIsNone(refusal(ask(one)))

    def refused(self, text, q=None, context=None, **kw):
        got = refusal(q, context, **kw)
        self.assertIsNotNone(got)
        self.assertIn(text, got)

    def test_a_pick_list(self):
        self.refused("pick list", dict(ask(), multiSelect=True))

    def test_no_pinned_squash_command(self):
        for command in ("Run ./merge.sh, which holds it. %s %s" % (TD, BD),
                        HANDOFF.replace(" --squash", ""),
                        HANDOFF.replace("--squash --match-head-commit", "--squash; x --match-head-commit"),
                        "gh pr merge 7 --match-head-commit %s # --squash %s %s" % (HEAD, TD, BD)):
            self.refused("with --squash in the same command", ask(command))

    def test_the_pin_in_the_context_alone(self):
        self.refused("with --squash in the same command", ask("titles %s %s" % (TD, BD)),
                     context="gh pr merge 7 --squash --match-head-commit %s" % HEAD)

    def test_another_value_after_the_flag(self):
        for value in ("abc", "f" * 40, HEAD + "0", "$SHA", ""):
            self.refused("something other than the full head",
                         ask(HANDOFF, extra="gh pr merge 7 --squash --match-head-commit %s" % value))

    def test_another_merge_method(self):
        for flag in ("--merge", "--rebase", "--auto", "--auto=true"):
            self.refused("--merge, --rebase or --auto",
                         ask(HANDOFF.replace("--squash", "--squash %s" % flag)))
        self.refused("--merge, --rebase or --auto",
                     ask(HANDOFF.replace('--body "$b"', '--subject "a; b" --auto')))

    def test_another_head_or_digest_is_not_one_to_copy(self):
        other = "f" * 40
        got = refusal(ask(HANDOFF.replace(HEAD, other)))
        self.assertIn("the head moved", got)
        self.assertNotIn("write that", got)
        got = refusal(ask(HANDOFF.replace(TD, "e" * 40)))
        self.assertIn("changed since you read it", got)

    def test_a_short_method_flag_or_one_behind_a_quoted_hash(self):
        for flags in ("-r", "-m", "-dm", '--subject "#7 x" --auto'):
            self.refused("--merge, --rebase or --auto",
                         ask(HANDOFF.replace("--squash", "--squash %s" % flags)))
        self.assertIsNone(refusal(ask(HANDOFF.replace("--squash", "--squash -d -tmerge"))))

    def test_a_squash_message_left_to_the_repo(self):
        for flag in ('--subject "$t (#N)" ', '--body "$b"'):
            self.refused("--subject and --body", ask(HANDOFF.replace(flag, "")))

    def test_a_repo_s_own_script_is_not_asked_for_the_message(self):
        command = "tools/land.sh 7 --squash --match-head-commit %s; titles %s %s" % (HEAD, TD, BD)
        self.assertIsNone(refusal(ask(command)))

    def test_a_command_that_cannot_be_read(self):
        self.refused("cannot be read", ask(HANDOFF.replace('--body "$b"', "--body it's")))

    def test_a_missing_digest(self):
        for name, value in (("title", TD), ("body", BD)):
            self.refused("the %s digest" % name, ask(HANDOFF.replace(value, value[:-1])))

    def test_a_short_head_anywhere(self):
        short = HEAD[:7]
        for q, context in ((ask(question="Merge %s?" % short), None), (ask(header=short), None),
                           (ask(label="Merge %s" % short), None), (ask(extra="was %s" % short.upper()), None),
                           (ask(), "head %s is ready" % HEAD[:12])):
            self.refused("short form", q, context)

    def test_the_head_in_upper_case(self):
        self.refused("upper case", ask(extra="head " + HEAD.upper()))

    def test_the_full_head_in_text_header_or_label(self):
        for q in (ask(question="Merge %s?" % HEAD), ask(label="Merge %s" % HEAD)):
            self.refused("question text, header or a label", q)


class DigestTests(unittest.TestCase):
    def test_as_git_hashes_the_shell_read(self):
        for text in ("t", "trailing\n\n\n", "crlf\r\nlines\r\n", "né ünï — 漢", "", "\n\n", " spaced \n"):
            want = subprocess.run(["git", "hash-object", "--stdin"], input=text.rstrip("\n").encode("utf-8"),
                                  capture_output=True, check=True).stdout.decode().strip()
            self.assertEqual(mergeask.digest(text), want, repr(text))


def script(state="OPEN", draft=False, head_repo=fx.REPO, facts_head=HEAD, **kw):
    pr = core(headRefOid=HEAD, state=state, headRepository={"nameWithOwner": head_repo})
    return {"core": [pr], "merge": [fx.merge_page(head=facts_head, title=TITLE, body=BODY, draft=draft, **kw)]}


class CaptureTests(unittest.TestCase):
    def test_what_is_stored(self):
        h = Handler(script(comments=[(5, "2026-12-01T00:00:09Z", "bad login\n")],
                           reviews=[(2, "APPROVED", "2026-12-01T00:00:02Z", "b"),
                                    (1, "COMMENTED", "2026-12-01T00:00:03Z", "a")]))
        merge, line = mergeask.capture(fx.REPO.upper() + "#7", h)
        self.assertEqual(merge, merge_field(commented="2026-12-01T00:00:09Z",
                                            reviews=[[1, "COMMENTED", "2026-12-01T00:00:03Z"],
                                                     [2, "APPROVED", "2026-12-01T00:00:02Z"]]))
        self.assertEqual(line, "merge: newest comment: 5 by bad_login_ at 2026-12-01T00:00:09Z; newest review: 1 by a "
                               "at 2026-12-01T00:00:03Z")

    def test_the_newer_of_two_comments_is_stored(self):
        h = Handler(script(comments=[(6, "2026-12-01T00:00:09Z", "b"), (5, "2026-12-01T00:00:01Z", "a")]))
        merge, line = mergeask.capture(fx.REPO + "#7", h)
        self.assertEqual(merge["commented"], "2026-12-01T00:00:09Z")
        self.assertIn("newest comment: 6 by b", line)

    def test_bad_values(self):
        for value in ("", "o/r", "o/r#0", "o/r#x", "h/o/r#1", "-o/r#1", "o/..#1", "o/r#" + "9" * 5000):
            with self.assertRaises(mergeask.BadInput, msg=value):
                mergeask.capture(value, Handler())

    def test_refused_states(self):
        for kw, text in ((dict(state="MERGED"), "not open"), (dict(state="CLOSED"), "not open"),
                         (dict(draft=True), "draft"), (dict(head_repo="other/fork"), "another repository")):
            s = script(**kw)
            if kw.get("state") == "MERGED":
                s["core"][0]["data"]["repository"]["pullRequest"]["mergedAt"] = "2026-12-01T00:00:00Z"
            with self.assertRaises(mergeask.BadInput) as cm:
                mergeask.capture(fx.REPO + "#7", Handler(s))
            self.assertIn(text, str(cm.exception))

    def test_cannot_judge(self):
        for s in (script(facts_head="f" * 40), {"core": [{"_fail": {"rc": 1, "stderr": "boom"}}]},
                  dict(script(), merge=[{"data": {"repository": {"pullRequest": None}}}]),
                  {"core": [fx.refusal()]}):
            with self.assertRaises(mergeask.CannotJudge):
                mergeask.capture(fx.REPO + "#7", Handler(s))


class CliTests(QuestionsCase):
    def fake(self, content):
        folder = os.path.join(self.tmp, "fake")
        shutil.rmtree(folder, True)
        os.makedirs(folder)
        with open(os.path.join(folder, "script.json"), "w") as fh:
            json.dump(content, fh)
        with open(os.path.join(folder, "gh"), "w") as fh:
            fh.write("#!%s\nimport sys\nsys.path.insert(0, %r)\nimport fakegh\nfakegh.main()\n" % (sys.executable, HERE))
        os.chmod(os.path.join(folder, "gh"), 0o700)
        self.env.update(PATH=folder + os.pathsep + os.environ["PATH"], FAKE_GH_DIR=folder)
        return folder

    def add_merge(self, q=None, expect=0):
        return self.cli("add", "--token", "tok", "--file", "-", "--merge", fx.REPO + "#7",
                        input=json.dumps(q or ask()), expect=expect)

    def test_filed_with_the_merge_field(self):
        self.fake(script())
        proc = self.add_merge()
        self.assertEqual(self.load(proc.stdout.strip())["merge"], merge_field())
        self.assertIn("merge: newest comment: none; newest review: none", proc.stderr)

    def test_a_refusal_and_an_unreadable_pr_write_nothing(self):
        self.fake(script())
        self.assertIn("short form", self.add_merge(ask(extra=HEAD[:8]), expect=2).stderr)
        self.fake({"core": [{"_fail": {"rc": 1, "stderr": "boom"}}]})
        proc = self.add_merge(expect=4)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertEqual(self.names("open"), [])

    def test_add_without_merge_reads_no_network(self):
        folder = self.fake({})
        self.add_q()
        self.assertFalse(os.path.exists(os.path.join(folder, "calls.log")))

    def test_a_merge_field_that_is_not_an_object_is_unreadable(self):
        path = self.add_q()
        with open(path) as fh:
            data = json.load(fh)
        data["merge"] = "x"
        with open(path, "w") as fh:
            json.dump(data, fh)
        with self.assertRaises(address.BadInput):
            questions._question_file(path)


class FormTests(QuestionsCase):
    def test_a_form_built_from_the_file_reuses_it_and_a_changed_file_records_nothing(self):
        self.online("tok", session="s1")
        path = questions.add(self.records, "tok", ask(), merge=merge_field())
        with open(path) as fh:
            given = json.load(fh)["question"]
        rows = questions.file_form(self.records, "s1", "toolu_1", [given])
        self.assertEqual(rows[0]["status"], "on disk")
        with open(path) as fh:
            data = json.load(fh)
        data["question"]["options"][0]["description"] = HANDOFF.replace(HEAD, "f" * 40)
        with open(path, "w") as fh:
            json.dump(data, fh)
        rows = questions.record_form(self.records, "s1", "toolu_1", [given], {given["question"]: "Merge it"})
        self.assertEqual(rows[0]["status"], "left open")
        self.assertIn("changed while the form was up", rows[0]["why"])
        self.assertEqual(len(self.names("open")), 1)
        self.assertEqual(self.names("answered"), [])


if __name__ == "__main__":
    unittest.main()
