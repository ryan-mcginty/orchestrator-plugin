"""Tests for the Paradev preset's prompt-wait: what of a dialog a question quotes, and `orch-prompt-wait ask|clear`
against a fake `superset` and the real core commands. The fake logs every call and fails on a send of any kind, so a
test that reaches a terminal fails loudly."""
import json
import os
import subprocess
import sys
import textwrap
import time
import unittest

from waitfix import CORE_BIN, SID, TOKEN, WaitFixture

from orchlib import pointer

HERE = os.path.dirname(os.path.abspath(__file__))
PARADEV = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev")
SCREENS = os.path.join(HERE, "fixtures", "screens")
sys.path.insert(0, os.path.join(PARADEV, "lib"))

import orcname
import promptdialog
import shown
import workspacemark

PROMPT_WAIT = os.path.join(PARADEV, "bin", "orch-prompt-wait")

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, shutil, sys
    with open(os.environ["STUB_LOG"], "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
    args = sys.argv[1:]
    mode = os.environ.get("STUB_MODE", "")
    def rows():
        with open(os.environ["STUB_WORKSPACES"]) as fh:
            return json.load(fh)
    def save(data):
        with open(os.environ["STUB_WORKSPACES"], "w") as fh:
            json.dump(data, fh)
    if args[:2] == ["workspaces", "list"]:
        print(json.dumps(rows()))
        sys.exit(0)
    if args[:2] == ["workspaces", "update"]:
        name = args[args.index("--name") + 1]
        if mode == "drops-selector":
            name = name.replace("\ufe0f", "")
        data = rows()
        for row in data:
            if row["id"] == args[2]:
                row["name"] = name
                if mode == "race" and not os.path.exists(os.environ["STUB_LOG"] + ".raced"):
                    open(os.environ["STUB_LOG"] + ".raced", "w").close()
                    row["name"] = os.environ["STUB_RACE_NAME"]
        save(data)
        print(json.dumps({"id": args[2], "name": name}))
        sys.exit(0)
    if args[:2] == ["terminals", "read"]:
        if mode == "claims-at-read":  # another run sends this wait's key while this one reads the screen
            with open(os.environ["STUB_ASKS"]) as fh:
                asks = json.load(fh)
            for record in asks["asks"].values():
                record["sent_at"] = 1
            with open(os.environ["STUB_ASKS"], "w") as fh:
                json.dump(asks, fh)
        if mode == "ends-at-read":
            shutil.copyfile(os.environ["STUB_AFTER_REG"], os.environ["STUB_REG"])
        with open(os.environ["STUB_SCREEN"], encoding="utf-8") as fh:
            print(json.dumps({"text": fh.read(), "rows": 32, "cols": 120}))
        sys.exit(0)
    if args[:2] == ["terminals", "send"]:
        # The one send this plugin may make: one Esc, once. Text, another key or a second send fails loudly.
        exact = ["terminals", "send", "--workspace", "ws1", "--local", "--terminal", "T-1", "--keys", "esc", "--json"]
        sent = os.environ["STUB_LOG"] + ".sent"
        if args == exact and not os.path.exists(sent):
            open(sent, "w").close()
            for source, target in (("STUB_AFTER_REG", "STUB_REG"), ("STUB_AFTER_SCREEN", "STUB_SCREEN")):
                if os.environ.get(source):
                    shutil.copyfile(os.environ[source], os.environ[target])
            print("{}")
            sys.exit(1 if mode == "send-fails" else 0)
        open(os.environ["STUB_LOG"] + ".forbidden", "w").close()
    sys.stderr.write("stub: forbidden call %r\n" % args)
    sys.exit(99)
''').lstrip()


def screen(name):
    with open(os.path.join(SCREENS, name), encoding="utf-8") as fh:
        return fh.read()


def context(name):
    return promptdialog.context(promptdialog.read(screen(name)))


class DialogTests(unittest.TestCase):
    def test_a_one_row_command(self):
        self.assertEqual(context("prompt-wait-one-row.txt"),
                         "at a prompt: `Bash command`: `uname -a` (as drawn; \u23ce can be a wrap)")

    def test_a_wrapped_command_joins_to_what_was_sent(self):
        dialog = promptdialog.read(screen("prompt-wait-wrapped.txt"))
        sent = ('uname -a && echo "probe one two three four five six seven eight nine ten eleven twelve thirteen '
                'fourteen fifteen sixteen seventeen eighteen nineteen twenty twenty-one twenty-two twenty-three '
                'END-OF-COMMAND"')
        self.assertEqual("".join(dialog.rows), sent)
        self.assertIn(" \u23ce ", context("prompt-wait-wrapped.txt"))

    def test_the_dialog_of_the_real_capture(self):
        self.assertIn("`touch <dir>/t3p.permtarget`", context("prompt-permission-real.txt"))

    def test_a_subagents_title_and_one_of_two(self):
        self.assertIn("`Bash command \u00b7 from the general-purpose agent`: `uname -r`",
                      context("prompt-wait-subagent.txt"))
        out = context("prompt-wait-one-of-two.txt")
        self.assertIn("`Bash command`: `uname -s`", out)
        self.assertIn("read as 1 of 2 when asked", out)

    def test_another_dialog_quotes_its_path_and_never_its_content(self):
        out = context("prompt-wait-create-file.txt")
        self.assertIn("`Create file`", out)
        self.assertIn("<dir>/plans/probe-plan.md", out)
        self.assertNotIn("Probe plan, do nothing", out)

    def test_what_is_not_all_there_is_not_quoted(self):
        whole = screen("prompt-wait-one-row.txt")
        first_dash = whole.index("\u254c")
        without = whole[:first_dash] + whole[whole.index("\n", first_dash) + 1:]
        for text in (screen("prompt-wait-form.txt"), without, "uname -a\n"):
            out = promptdialog.context(promptdialog.read(text))
            self.assertEqual(out, "at a prompt: " + promptdialog.UNREAD)
        self.assertIsNotNone(promptdialog.read(whole))  # control

    def test_a_credential_split_by_a_wrap_quotes_nothing(self):
        out = context("prompt-wait-credential-split.txt")
        self.assertEqual(out, "at a prompt: `Bash command`; " + promptdialog.CREDENTIAL_NOTE)

    def test_each_credential_shape_quotes_nothing(self):
        for text in ("export Token=1", "x SECRET", "--passwd", "api key", "API_KEY=1", "Authorization: x", "Bearer x",
                     "credentials", "ghp_abc", "github_pat_1", "sk-abc", "xoxb-1", "AKIAABCD", "-----BEGIN KEY",
                     "https://me:pw@host/x"):
            dialog = promptdialog.Dialog("Bash command", None, [text], True)
            self.assertNotIn(text, promptdialog.context(dialog), text)
        dialog = promptdialog.Dialog("Bash command", None, ["git push https://host/x"], True)
        self.assertIn("git push", promptdialog.context(dialog))  # control

    def test_the_wider_shapes_quote_nothing_and_ordinary_commands_are_quoted(self):
        for text in ("sshpass -p hunter2 ssh deploy@host", "DB_PASS=1 x", "MYSQL_PWD=1 x", "curl -H 'Cookie: a=1'",
                     "curl -H 'X-Auth: 1'", "curl -u me:pw https://host", "curl -ume:pw https://host",
                     "mysql -phunter2 db", "mariadb -phunter2", "mysqldump -phunter2 db", "mongo -phunter2"):
            out = promptdialog.context(promptdialog.Dialog("Bash command", None, [text], True))
            self.assertIn(promptdialog.CREDENTIAL_NOTE, out, text)
        for text in ("find . -print", "mkdir -p x", 'cd "$(pwd)"', "git push -u origin main"):
            out = promptdialog.context(promptdialog.Dialog("Bash command", None, [text], True))
            self.assertIn("`%s`" % text, out)

    def test_a_command_starting_with_a_bang_cannot_be_a_bang_to_do(self):
        dialog = promptdialog.Dialog("Bash command", None, ["! test -f x && rm -rf dist"], True)
        out = promptdialog.context(dialog)
        self.assertTrue(out.startswith("at a prompt: "))
        self.assertIn("! test -f x", out)

    def test_a_long_command_is_cut_with_a_mark_counting_only_the_cut(self):
        dialog = promptdialog.Dialog("Bash command", None, ["a" * 600], True)
        out = promptdialog.context(dialog)
        self.assertIn("a" * 500 + "` [cut, 100 more]", out)
        self.assertNotIn("a" * 501, out)

    def test_hidden_text_is_escaped_and_controls_are_out(self):
        dialog = promptdialog.Dialog("Bash command", None, ["echo \U000e0041\u202e hi"], True)
        out = promptdialog.context(dialog)
        self.assertNotIn("\u202e", out)
        self.assertNotIn("\U000e0041", out)
        self.assertNotIn("\x1b", promptdialog.context(promptdialog.read(
            screen("prompt-wait-one-row.txt").replace("uname -a\n", "uname \x1b[31m-a\n"))))

    def test_the_shown_copy_agrees_with_the_cores(self):
        for text in ("plain", "a\u202eb", "\ufe0f\ufe0f\ufe0f", "x" * 300 + "\x00", "\U0001F4AC ok", "a\nb"):
            self.assertEqual(shown.shown(text), pointer.shown(text), ascii(text))


class AskCase(WaitFixture):
    def setUp(self):
        super().setUp()
        self.stubdir = os.path.join(self.tmp, "stub")
        os.makedirs(self.stubdir)
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write(STUB.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(stub, 0o755)
        self.log = os.path.join(self.tmp, "calls.jsonl")
        self.workspaces = os.path.join(self.tmp, "workspaces.json")
        self.screen_file = os.path.join(SCREENS, "prompt-wait-one-row.txt")
        self.set_rows("slice")
        self.roster(("slice-1", "seat-1", "T-1", "ws1"))
        self.start = subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True,
                                    env=dict(os.environ, LC_ALL="C", TZ="UTC")).stdout.strip()
        self.state(pid=os.getpid(), pid_start=self.start)
        self.waiting()

    def set_rows(self, seat_name, tags="dom"):
        rows = [{"id": "own", "name": "? [orc] dom", "tags": ["dom"], "worktreePath": self.tmp},
                {"id": "ws1", "name": seat_name, "tags": [t for t in tags.split(",") if t], "worktreePath": self.tmp}]
        with open(self.workspaces, "w") as fh:
            json.dump(rows, fh)

    def name(self):
        with open(self.workspaces) as fh:
            return next(r["name"] for r in json.load(fh) if r["id"] == "ws1")

    def rename(self, name):
        with open(self.workspaces) as fh:
            rows = json.load(fh)
        rows[1]["name"] = name
        with open(self.workspaces, "w") as fh:
            json.dump(rows, fh)

    def waiting(self, status="waiting", ago=600):
        body = {"pid": os.getpid(), "sessionId": SID, "procStart": self.start, "pidDomain": sys.platform,
                "startedAt": 1, "status": status, "statusUpdatedAt": int((time.time() - ago) * 1000),
                "waitingFor": "permission prompt"}
        with open(os.path.join(self.registry, "%d.json" % os.getpid()), "w") as fh:
            json.dump(body, fh)

    def run_cmd(self, action, *extra, seat="slice-1", token=TOKEN, **env):
        full = dict(os.environ)
        full.pop("SUPERSET_TERMINAL_ID", None)
        full.update({"PATH": os.pathsep.join([self.stubdir, CORE_BIN, os.environ.get("PATH", "")]),
                     "STUB_LOG": self.log, "STUB_WORKSPACES": self.workspaces, "STUB_SCREEN": self.screen_file,
                     "CLAUDE_PLUGIN_DATA": self.data, "SUPERSET_WORKSPACE_ID": "own"})
        full.update(env)
        return subprocess.run([sys.executable, PROMPT_WAIT, action, "--dir", self.records, "--token", token,
                               "--seat", seat] + list(extra), capture_output=True, text=True, env=full, timeout=120)

    def calls(self, head=()):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return [c for c in map(json.loads, fh) if c[:len(head)] == list(head)]

    def questions(self, folder="open"):
        path = os.path.join(self.records, "questions", folder)
        out = []
        for name in sorted(os.listdir(path)) if os.path.isdir(path) else []:
            with open(os.path.join(path, name)) as fh:
                out.append(json.load(fh))
        return out


class AskTests(AskCase):
    def test_ask_files_one_question_with_the_command_and_signs_the_row(self):
        proc = self.run_cmd("ask")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        question, = self.questions()
        self.assertEqual(question["context"],
                         "at a prompt: `Bash command`: `uname -a` (as drawn; \u23ce can be a wrap)")
        self.assertEqual([o["label"] for o in question["question"]["options"]],
                         ["Answer in the pane", "Leave it for 2 hours"])
        self.assertIn("slice-1", question["question"]["question"])
        self.assertNotIn("uname", question["question"]["question"])
        self.assertEqual(self.name(), orcname.SIGN + "slice")
        again = self.run_cmd("ask")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already asked", again.stdout)
        self.assertEqual(len(self.questions()), 1)
        self.assertEqual(self.calls(("terminals", "send")), [])

    def test_the_sign_goes_after_the_seat_mark(self):
        self.set_rows(orcname.SEAT_MARK + "slice")
        self.assertEqual(self.run_cmd("ask").returncode, 0)
        self.assertEqual(self.name(), orcname.SEAT_MARK + orcname.SIGN + "slice")

    def test_ask_refuses_a_seat_that_does_not_wait_or_is_not_this_efforts(self):
        self.waiting("busy")
        proc = self.run_cmd("ask")
        self.assertEqual((proc.returncode, self.questions()), (3, []), proc.stderr)
        self.waiting()
        self.assertEqual(self.run_cmd("ask").returncode, 0)  # control

    def test_a_row_that_may_not_be_signed_still_gets_its_question(self):
        for n, (name, tags, why) in enumerate((("slice", "other", "tag"), ("[orc] dom", "dom", "not a seat's row"),
                                               ("-fix", "dom", "starts with"))):
            with self.subTest(name):
                self.waiting(ago=600 + n)
                self.set_rows(name, tags=tags)
                proc = self.run_cmd("ask")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("not signed: ", proc.stdout)
                self.assertIn(why, proc.stdout)
                self.assertEqual(self.name(), name)
                self.assertEqual(len(self.questions()), n + 1)
        for question in self.questions():
            self.assertEqual(question["context"], "at a prompt: " + promptdialog.UNREAD)
            self.assertIn("the pane of seat slice-1", question["question"]["options"][0]["description"])
        self.assertEqual(self.calls(("workspaces", "update")) + self.calls(("terminals", "read")), [])

    def test_ask_refuses_a_token_that_does_not_hold(self):
        self.assertEqual(self.run_cmd("ask", token="other").returncode, 3)
        self.assertEqual(self.calls(("workspaces", "update")), [])

    def test_an_unreadable_screen_still_asks_and_quotes_nothing(self):
        self.screen_file = os.path.join(SCREENS, "prompt-wait-form.txt")
        self.assertEqual(self.run_cmd("ask").returncode, 0)
        self.assertEqual(self.questions()[0]["context"], "at a prompt: " + promptdialog.UNREAD)

    def test_a_host_that_drops_the_emoji_selector_fails_once_and_does_not_loop(self):
        proc = self.run_cmd("ask", STUB_MODE="drops-selector")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(len(self.calls(("workspaces", "update"))), 1)


class UnsignableTests(AskCase):
    def test_a_rename_that_fails_still_says_the_question_was_filed(self):
        proc = self.run_cmd("ask", STUB_MODE="drops-selector")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("asked: %s" % self.questions()[0]["id"], proc.stdout)

    def test_clear_leaves_a_row_that_is_not_this_efforts(self):
        for tags, name in (("other", orcname.SIGN + "slice"), ("dom", orcname.SIGN + "[orc] other")):
            self.set_rows(name, tags=tags)
            proc = self.run_cmd("clear")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("left:", proc.stdout)
            self.assertEqual(self.name(), name)
        self.assertEqual(self.calls(("workspaces", "update")), [])

    def test_the_option_names_the_row_without_its_marks(self):
        self.set_rows(orcname.SIGN + orcname.SEAT_MARK + "slice")
        self.assertEqual(self.run_cmd("ask").returncode, 0)
        self.assertIn("row slice and", self.questions()[0]["question"]["options"][0]["description"])


class ClearTests(AskCase):
    def test_clear_takes_the_sign_off_and_withdraws_the_ended_waits_question(self):
        self.run_cmd("ask")
        self.waiting("busy")
        proc = self.run_cmd("clear")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.name(), "slice")
        self.assertEqual((self.questions(), len(self.questions("withdrawn"))), ([], 1))
        with open(os.path.join(self.records, "prompt-asks.json")) as fh:
            self.assertEqual(json.load(fh)["asks"], {})

    def test_clear_keeps_the_question_of_a_wait_that_still_stands(self):
        self.run_cmd("ask")
        self.assertEqual(self.run_cmd("clear").returncode, 0)
        self.assertEqual((self.name(), len(self.questions())), ("slice", 1))

    def test_clear_withdraws_nothing_when_it_cannot_tell(self):
        self.run_cmd("ask")
        with open(os.path.join(self.registry, "%d.json" % os.getpid()), "w") as fh:
            fh.write("{half")
        proc = self.run_cmd("clear")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertEqual(len(self.questions()), 1)

    def test_clear_strips_every_form_and_place_of_the_sign(self):
        old, bare = orcname.SIGNS
        for name, want in ((old + "? slice", "? slice"), (bare + "slice", "slice"),
                           ("? " + orcname.SEAT_MARK + old + "slice", "? " + orcname.SEAT_MARK + "slice")):
            self.rename(name)
            self.assertEqual(self.run_cmd("clear").returncode, 0)
            self.assertEqual(self.name(), want, ascii(name))

    def test_clear_reads_again_when_another_rename_won(self):
        self.rename(orcname.SIGN + "slice")
        proc = self.run_cmd("clear", STUB_MODE="race", STUB_RACE_NAME=orcname.SEAT_MARK + orcname.SIGN + "slice")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.name(), orcname.SEAT_MARK + "slice")
        self.assertEqual(len(self.calls(("workspaces", "update"))), 2)

    def test_a_row_that_is_gone_is_no_error_and_a_retired_seat_is_cleared(self):
        self.run_cmd("ask")
        with open(self.workspaces) as fh:
            rows = [r for r in json.load(fh) if r["id"] != "ws1"]
        with open(self.workspaces, "w") as fh:
            json.dump(rows, fh)
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("retired name=slice-1 workspace=ws1\n")
        proc = self.run_cmd("clear")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("row gone", proc.stdout)
        self.assertEqual(self.questions(), [])


class UnchangedMarkTests(unittest.TestCase):
    """The two older marks are put on and taken off a signed name as they were (`mark`, `seat_mark`)."""

    def setUp(self):
        self.renamed = []
        real = workspacemark.rename
        workspacemark.rename = lambda entry, name, timeout=60: self.renamed.append(name)
        self.addCleanup(setattr, workspacemark, "rename", real)

    def test_every_combination(self):
        sign = orcname.SIGN
        for bare in ("slice", "[orc] dom"):
            for marked, signed in ((False, False), (False, True), (True, False), (True, True)):
                name = ("? " if marked else "") + (sign if signed else "") + bare
                entry = [{"id": "w", "name": name}]
                workspacemark.mark(1, "w", listing=entry)
                if not marked:
                    self.assertEqual(self.renamed.pop(), "? " + name)
                workspacemark.mark(0, "w", listing=entry)
                if marked:
                    self.assertEqual(self.renamed.pop(), name[2:])
                self.assertEqual(self.renamed, [])


if __name__ == "__main__":
    unittest.main()
