"""Tests for `orch-prompt-wait reject` and the "Reject it" offer, against the fake `superset` of `test_promptwait`,
which accepts one send of one Esc and fails on anything else."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

from test_promptwait import AskCase, screen
from waitfix import CORE_BIN, TOKEN, iso

import promptdialog
import promptreject

MESSAGE = ("Rejected by the human. Do not get the same effect another way (another tool, a script, a subagent). Go on "
           "with what does not need it, or use a way that does not do what was refused; if there is none, report that. If "
           "the call had already started, check what it did.")
RULE = "\u2500" * 120
IDLE_BOX = "  \u23bf  Interrupted\n\n%s\n\u276f \n%s\n  \u23f5\u23f5 auto mode on (shift+tab to cycle)\n" % (RULE, RULE)
PLAN_BOX = IDLE_BOX.replace("\u23f5\u23f5 auto mode on", "\u23f8 plan mode on")
REWIND = "%s\n  Rewind\n\n  Restore to the point before\u2026\n\n  Enter to continue \u00b7 Esc to cancel\n" % RULE
NAMES = ("prompt-wait-one-row.txt", "prompt-wait-create-file.txt", "prompt-wait-subagent.txt",
         "prompt-wait-one-of-two.txt", "prompt-wait-wrapped.txt", "prompt-permission-real.txt")


class DigestTests(unittest.TestCase):
    def test_each_dialog_a_probe_saw_gives_a_digest(self):
        for name in NAMES:
            self.assertIsNotNone(promptdialog.reject_digest(screen(name)), name)

    def test_what_is_not_such_a_dialog_gives_none(self):
        whole = screen("prompt-wait-one-row.txt")
        plan = whole.replace(" Bash command\n", " Ready to code?\n")
        cases = {
            "a form": screen("prompt-wait-form.txt"),
            "a plan approval": plan,
            "no esc to cancel": whole.replace(" \u00b7 esc to cancel", ""),
            "a row under the footer": whole + "  something else\n",
            "one choice": whole.replace("   2. No\n", ""),
            "the last choice is not No": whole.replace("   2. No\n", "   2. No, and say why\n"),
            "choices out of order": whole.replace("   2. No\n", "   3. No\n"),
            # the title stands on the second row, so only the missing rule stops this one
            "no rule above the title (a read that lost it)": "\u23fa Running\n" + whole[whole.index(" Bash command\n"):],
            "another file title": screen("prompt-wait-create-file.txt").replace(" Create file\n", " Edit file\n"),
            "a file title from an agent": screen("prompt-wait-create-file.txt").replace(
                " Create file\n", " Create file \u00b7 from the x agent\n"),
        }
        self.assertIsNotNone(promptdialog.reject_digest(whole))  # control
        for what, text in cases.items():
            self.assertNotEqual(text, whole, what)
            self.assertIsNone(promptdialog.reject_digest(text), what)

    def test_the_report_hint_on_the_title_row_does_not_change_the_digest(self):
        whole = screen("prompt-wait-one-row.txt")
        hinted = whole.replace(" Bash command\n", " Bash command    ctrl+x r to report unwanted prompt\n")
        self.assertNotEqual(hinted, whole)
        self.assertEqual(promptdialog.reject_digest(hinted), promptdialog.reject_digest(whole))

    def test_the_digest_covers_the_dialog_and_not_what_is_above_it(self):
        whole = screen("prompt-wait-one-row.txt")
        same = promptdialog.reject_digest(whole)
        self.assertEqual(promptdialog.reject_digest("\u00b7 Cooking\u2026 (3s)\n" + whole), same)
        self.assertEqual(promptdialog.reject_digest(whole.replace("ctrl+x r to report unwanted prompt \u00b7 ", "")), same)
        for old, new in (("uname -a\n\u254c", "uname -b\n\u254c"), ("Run shell command", "Run a shell command"),
                         ("\u276f 1. Yes\n   2. No", "  1. Yes\n \u276f 2. No")):
            changed = whole.replace(old, new)
            self.assertNotEqual(changed, whole, old)
            self.assertNotEqual(promptdialog.reject_digest(changed), same, old)


class RejectCase(AskCase):
    def setUp(self):
        super().setUp()
        self.screen_file = os.path.join(self.tmp, "screen.txt")
        self.show(screen("prompt-wait-one-row.txt"))
        self.registry_file = os.path.join(self.registry, "%d.json" % os.getpid())

    def show(self, text):
        with open(self.screen_file, "w", encoding="utf-8") as fh:
            fh.write(text)

    def waiting(self, status="waiting", ago=600, reason="permission prompt"):
        super().waiting(status, ago)
        path = os.path.join(self.registry, "%d.json" % os.getpid())
        with open(path) as fh:
            body = json.load(fh)
        body.update(version="2.1.358", waitingFor=reason)
        with open(path, "w") as fh:
            json.dump(body, fh)

    def after(self, status="idle", ago=0, reason="permission prompt", text=IDLE_BOX):
        """The environment of a run whose send turns the registry and the screen into these."""
        kept = shutil.copyfile(self.registry_file, os.path.join(self.tmp, "reg.kept"))
        self.waiting(status, ago, reason)
        after_reg = shutil.copyfile(self.registry_file, os.path.join(self.tmp, "reg.after"))
        shutil.copyfile(kept, self.registry_file)
        after_screen = os.path.join(self.tmp, "screen.after")
        with open(after_screen, "w", encoding="utf-8") as fh:
            fh.write(text)
        return {"STUB_AFTER_REG": after_reg, "STUB_REG": self.registry_file, "STUB_AFTER_SCREEN": after_screen}

    def offer(self):
        proc = self.run_cmd("ask", "--offer-reject")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return self.questions()[-1]["id"]

    def answer(self, qid, choice="Reject it", *extra):
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-questions"), "answer", qid, "--dir",
                               self.records, "--token", TOKEN, "--choice", choice] + list(extra),
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def reject(self, qid, **env):
        return self.run_cmd("reject", "--question", qid, **env)

    def asks(self):
        with open(os.path.join(self.records, "prompt-asks.json")) as fh:
            return json.load(fh)["asks"]

    def assert_no_key(self, proc, why):
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("nothing was sent: ", proc.stderr)
        self.assertIn(why, proc.stderr)
        self.assertEqual(self.calls(("terminals", "send")), [])

    def reset_sends(self):
        for name in (self.log, self.log + ".sent"):
            if os.path.exists(name):
                os.unlink(name)

    def assert_look(self, proc):
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("look in the pane", proc.stderr)
        self.assertNotIn("Rejected by the human", proc.stdout)
        self.assert_one_esc()

    def assert_one_esc(self):
        self.assertEqual(self.calls(("terminals", "send")), [
            ["terminals", "send", "--workspace", "ws1", "--local", "--terminal", "T-1", "--keys", "esc", "--json"]])
        self.assertFalse(os.path.exists(self.log + ".forbidden"))


class OfferTests(RejectCase):
    def test_reject_is_offered_only_with_the_flag(self):
        self.assertEqual(self.run_cmd("ask").returncode, 0)
        question, = self.questions()
        self.assertNotIn("Reject it", [o["label"] for o in question["question"]["options"]])
        self.assertNotIn("digest", list(self.asks().values())[0])

    def test_the_option_says_what_a_reject_does(self):
        for text, said in (("prompt-wait-one-row.txt", "Every stacked call of the turn is denied and the turn ends"),
                           ("prompt-wait-subagent.txt", "not observed for a subagent in the foreground")):
            self.waiting(ago=700 if "sub" in text else 600)
            self.show(screen(text))
            self.offer()
            option = self.questions()[-1]["question"]["options"][-1]
            self.assertEqual(option["label"], "Reject it")
            self.assertIn(said, option["description"])
            self.assertIn("plan mode", option["description"])

    def test_no_offer_without_the_dialog_or_the_reason(self):
        for n, (text, reason, why) in enumerate((
                ("prompt-wait-form.txt", "permission prompt", "no dialog"),
                ("prompt-wait-one-row.txt", "dialog open", "not a permission prompt"))):
            self.waiting(ago=600 + n, reason=reason)
            self.show(screen(text))
            proc = self.run_cmd("ask", "--offer-reject")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("reject not offered: ", proc.stdout)
            self.assertIn(why, proc.stdout)
            self.assertEqual(len(self.questions()[-1]["question"]["options"]), 2)


class RejectTests(RejectCase):
    def test_one_esc_and_the_fixed_message(self):
        qid = self.offer()
        self.answer(qid)
        proc = self.reject(qid, **self.after())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assert_one_esc()
        self.assertEqual(proc.stdout.splitlines(),
                         ["esc sent", "rejected", "message for the seat, send it as it is:", MESSAGE])

    def test_plan_mode_adds_one_sentence(self):
        qid = self.offer()
        self.answer(qid)
        proc = self.reject(qid, **self.after(text=PLAN_BOX))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines()[-1], MESSAGE + promptreject.PLAN_SENTENCE)

    def test_each_outcome_of_a_denial_reads_as_rejected(self):
        # `busy` only after a subagent's dialog: its parent works on
        cases = (("prompt-wait-subagent.txt", dict(status="busy")),
                 ("prompt-wait-one-row.txt", dict(status="waiting", ago=1)),
                 ("prompt-wait-one-row.txt", dict(status="shell")))
        for n, (dialog, after) in enumerate(cases):
            with self.subTest(dialog=dialog, **after):
                self.reset_sends()
                self.waiting(ago=600 + n)
                self.show(screen(dialog))
                qid = self.offer()
                self.answer(qid)
                proc = self.reject(qid, **self.after(**after))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(proc.stdout.splitlines()[-1], MESSAGE)
                self.assert_one_esc()

    def test_any_other_outcome_says_look_in_the_pane_and_sends_no_second_key(self):
        cases = (dict(status="waiting", reason="dialog open", text=REWIND),
                 dict(status="waiting", reason="input needed"),
                 dict(status="waiting", reason="something new"),
                 dict(status="busy"),  # after a main session's dialog: can be a call approved in the same second
                 dict(status="shell", text=REWIND),  # no input box
                 dict(status="idle", text=REWIND),
                 dict(status="waiting", ago=600))  # the same wait still stands
        for n, after in enumerate(cases):
            with self.subTest(n):
                self.reset_sends()
                self.waiting(ago=600 + n * 5)
                if after.get("ago") == 600:
                    after = dict(after, ago=600 + n * 5)
                self.show(screen("prompt-wait-one-row.txt"))
                qid = self.offer()
                self.answer(qid)
                env = self.after(**after)
                if after.get("ago") == 600 + n * 5:
                    del env["STUB_AFTER_REG"], env["STUB_AFTER_SCREEN"]  # the key changed nothing
                self.assert_look(self.reject(qid, **env))

    def test_a_second_run_for_the_same_wait_sends_nothing(self):
        qid = self.offer()
        self.answer(qid)
        self.assertEqual(self.reject(qid).returncode, 1)  # the key changed nothing
        self.assert_one_esc()
        proc = self.reject(qid)
        self.assertEqual(proc.returncode, 3, proc.stdout)
        self.assertIn("already sent", proc.stderr)
        self.assert_one_esc()
        subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-questions"), "acted", qid, "--dir", self.records,
                        "--token", TOKEN], check=True, capture_output=True)
        again = self.run_cmd("ask", "--offer-reject")
        self.assertIn("reject not offered: the key was already sent", again.stdout)
        self.assertEqual(len(self.questions()[-1]["question"]["options"]), 2)
        self.assertIn("sent_at", list(self.asks().values())[0])

    def test_a_send_that_fails_is_not_judged_and_not_repeated(self):
        # each session would read as rejected had the send gone
        for n, (dialog, status) in enumerate((("prompt-wait-one-row.txt", "idle"),
                                              ("prompt-wait-subagent.txt", "busy"))):
            with self.subTest(status):
                self.reset_sends()
                self.waiting(ago=600 + n)
                self.show(screen(dialog))
                qid = self.offer()
                self.answer(qid)
                proc = self.reject(qid, STUB_MODE="send-fails", **self.after(status=status))
                self.assertIn("the send of esc failed; it may have arrived", proc.stdout)
                self.assert_look(proc)


class NoKeyTests(RejectCase):
    """Each planted difference alone stops the key; `test_one_esc_and_the_fixed_message` is the control."""

    def test_an_answer_that_is_not_reject(self):
        qid = self.offer()
        self.assert_no_key(self.reject(qid), "recorded answer")  # not answered at all
        self.answer(qid, "Answer in the pane")
        self.assert_no_key(self.reject(qid), "recorded answer")

    def test_typed_text_that_reads_reject_it(self):
        qid = self.offer()
        self.answer(qid, "Reject it", "--other")
        self.assert_no_key(self.reject(qid), "recorded answer")

    def test_an_older_question_answered_for_a_new_wait(self):
        old = self.offer()
        self.answer(old)
        self.waiting(ago=100)
        self.offer()
        self.assert_no_key(self.reject(old), "not asked for the prompt the seat waits at now")

    def test_a_record_of_another_seat(self):
        qid = self.offer()
        self.answer(qid)
        path = os.path.join(self.records, "prompt-asks.json")
        with open(path) as fh:
            body = json.load(fh)
        record, = body["asks"].values()
        record["seat"] = "other"
        with open(path, "w") as fh:
            json.dump(body, fh)
        self.assert_no_key(self.reject(qid), "not asked for the prompt the seat waits at now")

    def test_a_question_that_offered_no_reject(self):
        self.assertEqual(self.run_cmd("ask").returncode, 0)
        qid = self.questions()[0]["id"]
        self.answer(qid, "Reject it", "--other")
        self.assert_no_key(self.reject(qid), "offered no reject")

    def test_a_screen_that_differs_from_the_one_asked_about(self):
        qid = self.offer()
        self.answer(qid)
        for text in (screen("prompt-wait-one-row.txt").replace("uname -a\n\u254c", "uname -b\n\u254c"),
                     screen("prompt-wait-form.txt"), IDLE_BOX):
            self.show(text)
            self.assert_no_key(self.reject(qid), "not the one that was asked about")

    def test_a_terminal_that_is_not_the_rows(self):
        qid = self.offer()
        self.answer(qid)
        # the session moved: the row still names its previous terminal, so the watch finds it and `locate` does not
        self.state(pid=os.getpid(), pid_start=self.start, terminal="T-2",
                   terminals_before=[{"id": "T-1", "until": iso(time.time())}])
        self.assert_no_key(self.reject(qid), "not located in the terminal")

    def test_a_reason_that_changed_under_the_same_stamp(self):
        qid = self.offer()
        self.answer(qid)
        with open(self.registry_file) as fh:
            body = json.load(fh)
        body["waitingFor"] = "dialog open"
        with open(self.registry_file, "w") as fh:
            json.dump(body, fh)
        self.assert_no_key(self.reject(qid), "does not wait at a permission prompt")

    def test_a_run_that_claimed_the_key_meanwhile(self):
        qid = self.offer()
        self.answer(qid)
        proc = self.reject(qid, STUB_MODE="claims-at-read", STUB_ASKS=os.path.join(self.records, "prompt-asks.json"))
        self.assert_no_key(proc, "another run holds")

    def test_a_status_that_could_not_judge_the_outcome(self):
        qid = self.offer()
        self.answer(qid)
        with open(self.registry_file) as fh:
            body = json.load(fh)
        del body["version"]
        with open(self.registry_file, "w") as fh:
            json.dump(body, fh)
        self.assert_no_key(self.reject(qid), "does not read the session as waiting")
        self.assertNotIn("sent_at", list(self.asks().values())[0])

    def test_a_seat_that_no_longer_waits(self):
        qid = self.offer()
        self.answer(qid)
        self.waiting("idle")
        self.assert_no_key(self.reject(qid), "does not wait now")

    def test_a_row_that_is_not_this_efforts(self):
        qid = self.offer()
        self.answer(qid)
        self.set_rows("slice", tags="other")
        proc = self.reject(qid)
        self.assertEqual(proc.returncode, 3, proc.stdout)
        self.assertIn("does not carry this effort's tag", proc.stderr)
        self.assertEqual(self.calls(("terminals", "send")), [])

    def test_a_token_that_does_not_hold(self):
        qid = self.offer()
        self.answer(qid)
        self.assertEqual(self.run_cmd("reject", "--question", qid, token="other").returncode, 3)
        self.assertEqual(self.calls(("terminals", "send")), [])

    def test_the_flags_belong_to_their_actions(self):
        for args in (("reject",), ("ask", "--question", "q"), ("clear", "--offer-reject")):
            proc = self.run_cmd(args[0], *args[1:])
            self.assertEqual(proc.returncode, 2, args)
        self.assertEqual(self.calls(), [])


class AskBesideRejectTests(RejectCase):
    def test_ask_keeps_the_mark_of_a_key_sent_while_it_read_the_screen(self):
        first = self.offer()
        self.answer(first)
        proc = self.run_cmd("ask", "--offer-reject", STUB_MODE="claims-at-read",
                            STUB_ASKS=os.path.join(self.records, "prompt-asks.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        record, = self.asks().values()
        self.assertNotEqual(record["question"], first)
        self.assertEqual((record["sent_at"], "digest" in record), (1, False))


class WaitEndedBeforeTheKeyTests(RejectCase):
    def test_the_wait_is_read_again_directly_before_the_key(self):
        """The wait ends while the screen is read: the read of the wait between the screen and the key sees it."""
        qid = self.offer()
        self.answer(qid)
        env = self.after()
        proc = self.reject(qid, STUB_MODE="ends-at-read", STUB_AFTER_REG=env["STUB_AFTER_REG"],
                           STUB_REG=self.registry_file)
        self.assert_no_key(proc, "the wait that was asked about is over")


if __name__ == "__main__":
    unittest.main()
