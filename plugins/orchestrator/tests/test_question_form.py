"""Tests for the form path on disk: `questions.file_form` files the question tool's questions before the form shows,
`questions.record_form` records the replies when it returns, both bound by the tool call's id, and `hooks_verdict`
decides whether the commands say the hooks do it.

Every test runs against a scratch records root. HOME and CLAUDE_CONFIG_DIR point into the scratch dir, so nothing
reads or writes a real config.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import address, questioncount, questions

SESSION = "sess-1"


def item(text="Which way?", header="Pick", labels=("A", "B"), multi=False):
    return {"question": text, "header": header, "multiSelect": multi,
            "options": [{"label": l, "description": "the %s way" % l} for l in labels]}


class FormCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "effort")
        os.makedirs(self.records)
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg)
        self.env = {"HOME": self.tmp, "CLAUDE_CONFIG_DIR": cfg, "CLAUDE_CODE_SESSION_ID": SESSION}
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        address.set_state(self.records, "tok", 0, "online", name="orch-01", session=SESSION)

    def names(self, folder):
        d = os.path.join(self.records, "questions", folder)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def load(self, folder, qid):
        with open(os.path.join(self.records, "questions", folder, qid + ".json")) as fh:
            return json.load(fh)

    def file(self, items, call="toolu_1", session=SESSION):
        return questions.file_form(self.records, session, call, items)

    def record(self, items, answers, call="toolu_1", session=SESSION):
        return questions.record_form(self.records, session, call, items, answers)


class SessionHolderTests(FormCase):
    def test_online_matching_session(self):
        self.assertEqual(questions._session_holder(self.records, SESSION)["name"], "orch-01")

    def test_refusals(self):
        for session in ("other", None, ""):
            with self.assertRaises(address.Refused):
                questions._session_holder(self.records, session)

    def test_reseating_and_closed_refuse(self):
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=20)
        with self.assertRaises(address.Refused):
            questions._session_holder(self.records, SESSION)

    def test_no_address_refuses(self):
        os.unlink(address.address_path(self.records))
        with self.assertRaises(address.Refused):
            questions._session_holder(self.records, SESSION)

    def test_legacy_address_without_token_refuses(self):
        with open(address.address_path(self.records), "w") as fh:
            fh.write("orch-01\nstate: online\nsession: %s\n" % SESSION)
        with self.assertRaises(address.Refused):
            questions._session_holder(self.records, SESSION)


class HereRecordsTests(FormCase):
    def test_online_holder_is_here(self):
        self.assertEqual(questioncount.here_records(self.env, SESSION), self.records)

    def test_other_session_none_reseating(self):
        self.assertIsNone(questioncount.here_records(self.env, "other"))
        self.assertIsNone(questioncount.here_records(self.env, None))
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=20)
        self.assertIsNone(questioncount.here_records(self.env, SESSION))

    def test_no_root(self):
        shutil.rmtree(self.root)
        self.assertIsNone(questioncount.here_records(self.env, SESSION))


class FileFormTests(FormCase):
    def test_files_each_item_as_given(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        self.assertEqual([r["status"] for r in rows], ["filed", "filed"])
        self.assertEqual(len(self.names("open")), 2)
        data = self.load("open", rows[0]["id"])
        self.assertEqual(data["question"], item())
        self.assertIsNone(data["context"])
        self.assertEqual(sorted(data), ["blocking", "context", "created", "id", "notified_at", "question"])

    def test_same_call_twice_writes_nothing_new(self):
        first = self.file([item()])
        second = self.file([item()])
        self.assertEqual([r["id"] for r in first], [r["id"] for r in second])
        self.assertEqual(len(self.names("open")), 1)

    def test_an_added_question_is_reused(self):
        path = questions.add(self.records, "tok", item())
        rows = self.file([item()])
        self.assertEqual(rows[0]["status"], "on disk")
        self.assertEqual(rows[0]["id"] + ".json", os.path.basename(path))
        self.assertEqual(len(self.names("open")), 1)

    def test_same_text_other_options_is_a_new_file_that_names_the_old(self):
        old = os.path.basename(questions.add(self.records, "tok", item()))[:-5]
        rows = self.file([item(labels=("A", "C"))])
        self.assertEqual(rows[0]["status"], "filed")
        self.assertEqual(rows[0]["replaces"], old)
        self.assertEqual(len(self.names("open")), 2)

    def test_two_identical_items_bind_two_files(self):
        questions.add(self.records, "tok", item())
        questions.add(self.records, "tok", item())
        rows = self.file([item(), item()])
        self.assertEqual(len({r["id"] for r in rows}), 2)
        self.assertEqual(len(self.names("open")), 2)

    def test_malformed_item_skipped_others_filed(self):
        rows = self.file([{"question": "x"}, item()])
        self.assertEqual(rows[0]["status"], "skipped")
        self.assertTrue(rows[0]["reason"])
        self.assertEqual(rows[1]["status"], "filed")

    def test_validate_is_not_applied(self):
        rows = self.file([item(text="No question mark", header="A header over twelve")])
        self.assertEqual(rows[0]["status"], "filed")

    def test_other_session_refused_nothing_written(self):
        with self.assertRaises(address.Refused):
            self.file([item()], session="other")
        self.assertEqual(self.names("open"), [])

    def test_bad_call_id(self):
        for call in (None, "", "../x", "a" * 200):
            with self.assertRaises(address.BadInput):
                self.file([item()], call=call)
        self.assertEqual(self.names("open"), [])


class RecordFormTests(FormCase):
    def test_label_recorded_with_session_and_epoch(self):
        rows = self.file([item()])
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "recorded")
        data = self.load("answered", rows[0]["id"])
        self.assertEqual(data["answer"]["choice"], "A")
        self.assertEqual(data["answer"]["session_name"], "orch-01")
        self.assertEqual(data["answer"]["epoch"], 1)
        self.assertFalse(data["answer"]["other"])

    def test_only_the_bound_file_is_answered(self):
        a = os.path.basename(questions.add(self.records, "tok", item()))[:-5]
        b = os.path.basename(questions.add(self.records, "tok", item()))[:-5]
        rows = self.file([item()])
        self.assertEqual(rows[0]["id"], a)  # the oldest
        self.record([item()], {"Which way?": "B"})
        self.assertEqual(self.names("answered"), [a + ".json"])
        self.assertEqual(self.names("open"), [b + ".json"])

    def test_typed_text_on_single_select(self):
        rows = self.file([item()])
        out = self.record([item()], {"Which way?": "medium, please"})
        self.assertEqual(out[0]["status"], "typed")
        data = self.load("answered", rows[0]["id"])
        self.assertEqual(data["answer"]["choice"], "medium, please")
        self.assertTrue(data["answer"]["other"])

    def test_skip_and_unanswered_left_open(self):
        self.file([item(), item("Which colour?", "Colour")])
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": " Skip "})
        self.assertEqual([r["status"] for r in out], ["left open", "left open"])
        self.assertEqual(len(self.names("open")), 2)

    def test_pick_list(self):
        fruit = item("Which fruit?", "Fruit", ("Apple", "Pear", "Plum"), multi=True)
        rows = self.file([fruit])
        self.record([fruit], {"Which fruit?": "Plum, Apple, kiwi"})
        data = self.load("answered", rows[0]["id"])
        self.assertEqual(data["answer"]["choices"], ["Apple", "Plum"])
        self.assertEqual(data["answer"]["notes"], "kiwi")

    def test_pick_list_without_a_label_left_open(self):
        fruit = item("Which fruit?", "Fruit", ("Apple", "Pear"), multi=True)
        self.file([fruit])
        out = self.record([fruit], {"Which fruit?": "kiwi"})
        self.assertEqual(out[0]["status"], "left open")
        self.assertEqual(len(self.names("open")), 1)

    def test_no_binding_records_nothing(self):
        questions.add(self.records, "tok", item())
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "not bound")
        self.assertEqual(self.names("answered"), [])

    def test_second_post_reports_the_recorded_answer(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A"})
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "recorded")
        self.assertEqual(out[0]["choice"], "A")
        self.assertEqual(out[0]["id"], rows[0]["id"])

    def test_binding_kept_so_the_second_post_reports_the_answer(self):
        rows = self.file([item()])  # the other plugin's hook records the same call: it must read `recorded`, not
        self.record([item()], {"Which way?": "A"})  # `not bound` (re-verify M1)
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual((out[0]["status"], out[0]["id"], out[0]["choice"]), ("recorded", rows[0]["id"], "A"))

    def test_old_bindings_are_pruned_at_filing(self):
        self.file([item()], call="toolu_old")
        old = os.path.join(self.records, "questions", ".bind", "toolu_old.json")
        os.utime(old, (1, 1))
        self.file([item("Which colour?", "Colour")], call="toolu_new")
        self.assertEqual(self.names(".bind"), ["toolu_new.json"])

    def test_a_failing_item_does_not_undo_the_others(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        os.unlink(os.path.join(self.records, "questions", "open", rows[1]["id"] + ".json"))
        with open(os.path.join(self.records, "questions", "open", rows[1]["id"] + ".json"), "w") as fh:
            fh.write("{not json")
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A", "Which colour?": "B"})
        self.assertEqual(out[0]["status"], "recorded")
        self.assertEqual(out[1]["status"], "failed")
        self.assertTrue(out[1]["why"])

    def test_withdrawn_bound_id_not_open(self):
        rows = self.file([item()])
        questions.withdraw(self.records, rows[0]["id"], "gone", token="tok")
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "not open")
        self.assertEqual(out[0]["where"], "withdrawn")

    def test_other_session_refused(self):
        self.file([item()])
        with self.assertRaises(address.Refused):
            self.record([item()], {"Which way?": "A"}, session="other")
        self.assertEqual(self.names("answered"), [])


class LineTests(FormCase):
    def test_filed_line_names_ids_and_the_after_form_line(self):
        rows = self.file([item(), {"question": "x"}])
        line = questions.form_filed_line(self.records, rows)
        self.assertIn("on disk before the form showed", line)
        self.assertIn(rows[0]["id"], line)
        self.assertIn("NOT on disk", line)
        self.assertIn("if no form showed, withdraw", line)

    def test_filed_line_names_the_replaced_question(self):
        old = os.path.basename(questions.add(self.records, "tok", item()))[:-5]
        line = questions.form_filed_line(self.records, self.file([item(labels=("A", "C"))]))
        self.assertIn("withdraw %s if it replaces it" % old, line)

    def test_recorded_line_names_acted_and_typed_words(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A", "Which colour?": "teal?"})
        line = questions.form_recorded_line(self.records, out)
        self.assertIn("%s Pick = A" % rows[0]["id"], line)
        self.assertIn("then orch-questions acted <id>", line)
        self.assertIn('typed text "teal?"', line)
        self.assertIn("run orch-questions acted %s --dir %s" % (rows[1]["id"], self.records), line)
        self.assertIn("as a new question the way orch-questions how says", line)
        self.assertNotIn("orch-questions withdraw", line)

    def test_the_typed_line_command_runs(self):  # the command the typed line names exits 0 (ruling on M8 a)
        import re
        import subprocess
        rows = self.file([item()])
        line = questions.form_recorded_line(self.records, self.record([item()], {"Which way?": "which branch?"}))
        cmd = re.search(r"run (orch-questions acted \S+ --dir \S+) --token <yours>", line).group(1).split()
        proc = subprocess.run([sys.executable, os.path.join(PLUGIN, "bin", cmd[0])] + cmd[1:] + ["--token", "tok"],
                              capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.names("acted"), [rows[0]["id"] + ".json"])

    def test_recorded_line_names_left_open_and_not_bound(self):
        self.file([item()])
        line = questions.form_recorded_line(self.records, self.record([item()], {}))
        self.assertIn("Left open", line)
        line = questions.form_recorded_line(self.records, self.record([item()], {"Which way?": "A"}, call="toolu_9"))
        self.assertIn("NOT recorded", line)


class VerdictTests(FormCase):
    def install_preset(self, enabled=True, with_hook=True):
        path = os.path.join(self.tmp, "preset")
        os.makedirs(os.path.join(path, "hooks"), exist_ok=True)
        if with_hook:
            open(os.path.join(path, "hooks", "question_mark.py"), "w").close()
        plugins = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "plugins")
        os.makedirs(plugins, exist_ok=True)
        with open(os.path.join(plugins, "installed_plugins.json"), "w") as fh:
            json.dump({"plugins": {"orchestrator-paradev@m": [{"scope": "user", "installPath": path}]}}, fh)
        with open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"), "w") as fh:
            json.dump({"enabledPlugins": {"orchestrator-paradev@m": enabled}}, fh)

    def test_here_with_preset_hook(self):
        self.install_preset()
        questions.stamp_mark_hook(self.records)
        self.assertEqual(questions.hooks_verdict(self.records, self.env), (True, True, None))
        self.assertIn("hooks re-mark your sidebar row", questions.mark_step(self.records, self.env))

    def test_installed_but_not_seen_since_online(self):  # re-verify M2: a file on disk is not a loaded hook
        self.install_preset()
        filing, marking, reason = questions.hooks_verdict(self.records, self.env)
        self.assertEqual((filing, marking), (True, False))
        self.assertIn("has not run", reason)
        questions.stamp_mark_hook(self.records)
        os.utime(os.path.join(self.records, "mark-hook-seen"), (1, 1))  # stamped before this session went online
        self.assertFalse(questions.hooks_verdict(self.records, self.env)[1])

    def test_not_here(self):
        self.install_preset()
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="other")
        filing, marking, reason = questions.hooks_verdict(self.records, env)
        self.assertEqual((filing, marking), (False, False))
        self.assertIn("not the online holder", reason)
        step = questions.mark_step(self.records, env)
        self.assertIn("by hand", step)
        self.assertIn("not the online holder", step)

    def test_no_session_id(self):
        env = dict(self.env)
        del env["CLAUDE_CODE_SESSION_ID"]
        self.assertFalse(questions.hooks_verdict(self.records, env)[0])

    def test_here_without_the_preset_hook(self):
        for kwargs in ({"with_hook": False}, {"enabled": False}):
            self.install_preset(**kwargs)
            filing, marking, reason = questions.hooks_verdict(self.records, self.env)
            self.assertEqual((filing, marking), (True, False), kwargs)
            self.assertIn("mark hook is not installed", reason)

    def test_how_steps_form_both_ways(self):
        lines = ["form", "footer: seen 5s ago", "mode: auto (default)"]
        step = questions.how_steps(self.records, lines, False, env=self.env)[0]
        self.assertIn("hooks file each question", step)
        self.assertIn("orch-questions add", step)
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="other")
        step = questions.how_steps(self.records, lines, False, env=env)[0]
        self.assertIn("the hooks will not file", step)
        self.assertIn("orch-questions add first", step)


if __name__ == "__main__":
    unittest.main()
