"""A JSON file nested too deep for the parser is unreadable like any other bad one, never a traceback."""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import address, config, handhook, prwatchstate, questions, settingsmerge

DEEP = "[" * 100000 + "]" * 100000


class DeepJsonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def put(self, rel, text=DEEP):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_the_parser_cannot_read_this_input(self):
        """The control for every case here."""
        with self.assertRaises(RecursionError):
            json.loads(DEEP)

    def test_load_json_object_reads_it_as_unreadable(self):
        self.assertIsNone(config.load_json_object(self.put("a.json")))

    def test_a_question_file_is_refused_as_bad_input(self):
        with self.assertRaises(address.BadInput):
            questions._question_file(self.put("questions/open/q-20261228T000000.000000Z-1-0123abcd.json"))

    def test_a_watch_state_file_is_left_as_it_is(self):
        store = prwatchstate.Store(self.tmp, None, "o/r", 1)
        os.makedirs(os.path.dirname(store.path), exist_ok=True)
        self.put(os.path.relpath(store.path, self.tmp))
        with self.assertRaisesRegex(ValueError, "is not JSON; left as it is"):
            store.load()

    def test_settings_are_refused_as_not_valid_json(self):
        with self.assertRaisesRegex(settingsmerge.Refused, "is not valid JSON"):
            settingsmerge.parse_settings("settings.json", DEEP)

    def test_the_hand_hook_scan_skips_such_a_settings_file(self):
        path = self.put("settings.json")
        self.assertEqual(handhook.find([path], self.tmp), [])
        self.assertEqual(handhook.candidate_scripts([path], self.tmp), [])

    def test_the_autocompact_override_skips_such_a_project_file(self):
        self.put("project/.claude/settings.json")
        self.put("project/.claude/settings.local.json", '{"autoCompactEnabled": false}')
        project = os.path.join(self.tmp, "project")
        env = {"CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "config")}
        managed = os.path.join(self.tmp, "none.json")
        found = settingsmerge.autocompact_override(env, project, managed, True)
        self.assertEqual(found, (os.path.join(project, ".claude", "settings.local.json"), False))
        self.put("project/.claude/settings.local.json")  # the deep file is now the first one read
        self.assertIsNone(settingsmerge.autocompact_override(env, project, managed, True))

    def test_the_leftover_scan_skips_such_a_settings_file(self):
        env = {"CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "config")}
        self.assertEqual(settingsmerge.leftover_scripts(env, self.tmp, [self.put("managed.json")], [], []), [])


if __name__ == "__main__":
    unittest.main()
