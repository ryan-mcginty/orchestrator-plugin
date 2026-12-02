"""Tests for tools/acceptance-settings-compare.py, the settings.json compare `tools/acceptance.sh` runs after it
uninstalls what it installed. The cases are the states a config dir can be in after a plugin uninstall."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
COMPARE = os.environ.get("ACCEPTANCE_COMPARE_UNDER_TEST") or os.path.join(ROOT, "tools", "acceptance-settings-compare.py")
SUFFIX = "@example-marketplace"


class CompareCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", self.tmp])

    def run_compare(self, before, after):
        """`None` means the file does not exist. Returns (exit code, output)."""
        paths = []
        for name, data in (("before.json", before), ("settings.json", after)):
            d = os.path.join(self.tmp, name.split(".")[0])
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, "settings.json")
            if os.path.exists(path):
                os.remove(path)
            if data is not None:
                with open(path, "w") as fh:
                    json.dump(data, fh)
            paths.append(path)
        proc = subprocess.run([sys.executable, COMPARE, paths[0], paths[1], SUFFIX], capture_output=True, text=True)
        return proc.returncode, proc.stdout + proc.stderr

    def test_identical_files_are_equal(self):
        self.assertEqual(self.run_compare({"a": 1}, {"a": 1})[0], 0)

    def test_no_file_before_and_empty_objects_after_is_equal(self):
        """What a fresh config dir holds after an install and an uninstall: the two keys as empty objects."""
        code, out = self.run_compare(None, {"enabledPlugins": {}, "extraKnownMarketplaces": {}})
        self.assertEqual(code, 0, out)

    def test_empty_object_before_and_absent_after_is_equal(self):
        self.assertEqual(self.run_compare({"enabledPlugins": {}}, {})[0], 0)

    def test_empty_objects_are_equal_to_absent_on_each_key_separately(self):
        self.assertEqual(self.run_compare({"x": 1}, {"x": 1, "enabledPlugins": {}})[0], 0)
        self.assertEqual(self.run_compare({"x": 1}, {"x": 1, "extraKnownMarketplaces": {}})[0], 0)

    def test_a_surviving_plugin_entry_for_this_marketplace_fails_with_its_own_message(self):
        code, out = self.run_compare(None, {"enabledPlugins": {"orchestrator" + SUFFIX: True}})
        self.assertEqual(code, 1, out)
        self.assertIn("survived the uninstall", out)
        self.assertIn("orchestrator" + SUFFIX, out)

    def test_a_surviving_marketplace_entry_fails_with_its_own_message(self):
        code, out = self.run_compare(None, {"extraKnownMarketplaces": {"example-marketplace": {"source": {}}}})
        self.assertEqual(code, 1, out)
        self.assertIn("survived the uninstall", out)

    def test_another_marketplaces_entries_that_were_there_before_are_unchanged(self):
        data = {"enabledPlugins": {"other@elsewhere": True}, "extraKnownMarketplaces": {"elsewhere": {}}}
        self.assertEqual(self.run_compare(data, data)[0], 0)

    def test_an_entry_for_this_marketplace_that_was_there_before_is_not_a_survivor(self):
        data = {"enabledPlugins": {"orchestrator" + SUFFIX: True}, "extraKnownMarketplaces": {"example-marketplace": {}}}
        self.assertEqual(self.run_compare(data, data)[0], 0)

    def test_another_marketplaces_entry_that_appeared_is_a_diff(self):
        code, out = self.run_compare({}, {"enabledPlugins": {"other@elsewhere": True}})
        self.assertEqual(code, 1, out)
        self.assertIn("DIFF top-level keys changed: enabledPlugins", out)

    def test_any_other_key_changed_is_a_diff(self):
        code, out = self.run_compare({"model": "a"}, {"model": "b", "enabledPlugins": {}})
        self.assertEqual(code, 1, out)
        self.assertIn("model", out)
        self.assertNotIn("enabledPlugins", out)

    def test_a_new_top_level_key_is_a_diff(self):
        self.assertEqual(self.run_compare(None, {"hooks": {}})[0], 1)

    def test_option_values_for_this_marketplace_are_info_not_a_diff(self):
        code, out = self.run_compare({}, {"pluginConfigs": {"orchestrator" + SUFFIX: {"k": "v"}}})
        self.assertEqual(code, 0, out)
        self.assertIn("INFO option values left", out)

    def test_an_existing_option_value_that_changed_is_a_diff(self):
        code, out = self.run_compare({"pluginConfigs": {"p" + SUFFIX: {"k": "v"}}},
                                     {"pluginConfigs": {"p" + SUFFIX: {"k": "w"}}})
        self.assertEqual(code, 1, out)
        self.assertIn("existing option values changed", out)

    def test_unreadable_json_exits_2(self):
        d = os.path.join(self.tmp, "bad")
        os.makedirs(d)
        path = os.path.join(d, "settings.json")
        with open(path, "w") as fh:
            fh.write("{not json")
        proc = subprocess.run([sys.executable, COMPARE, path, path, SUFFIX], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
