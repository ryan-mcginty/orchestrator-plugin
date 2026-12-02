"""Tests for the plugin-skill rows `orch-prereqs --profile` prints (`skill:<plugin>:<skill>`)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PREREQS = os.path.join(PLUGIN, "bin", "orch-prereqs")


class PrereqSkillRows(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(os.path.join(self.cfg, "plugins"))
        self.entries, self.enabled = {}, {}

    def install(self, plugin, market, skills, scope="user", enabled=True):
        path = os.path.join(self.tmp, "cache", plugin)
        for skill in skills:
            os.makedirs(os.path.join(path, "skills", skill), exist_ok=True)
            with open(os.path.join(path, "skills", skill, "SKILL.md"), "w") as fh:
                fh.write("---\nname: %s\n---\n" % skill)
        key = "%s@%s" % (plugin, market)
        self.entries.setdefault(key, []).append({"scope": scope, "installPath": path})
        self.enabled[key] = enabled
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"version": 2, "plugins": self.entries}, fh)
        with open(os.path.join(self.cfg, "settings.json"), "w") as fh:
            json.dump({"enabledPlugins": self.enabled}, fh)

    def rows(self, role_map, extra=""):
        path = os.path.join(self.tmp, "profile.md")
        with open(path, "w") as fh:
            fh.write("## Role map\n\n%s\n\n## Plan contracts\n\n%s\n\n## Required MCP servers\n\n```text\n```\n" % (role_map, extra))
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.cfg, PATH=os.environ.get("PATH", ""))
        proc = subprocess.run([sys.executable, PREREQS, "--profile", path], capture_output=True, text=True, env=env,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [l for l in proc.stdout.splitlines() if " skill:" in l or l.startswith("skill:")]

    def test_installed_plugin_skill_ok(self):
        self.install("shep", "mkt", ["carry"])
        self.assertEqual(self.rows("- Default: pr-skill: `shep:carry`"), ["ok skill:shep:carry plugin skill installed"])

    def test_missing_plugin_skill_hint(self):
        (row,) = self.rows("- Default: pr-skill: `shep:carry` (`shep@mkt`)")
        self.assertTrue(row.startswith("missing skill:shep:carry "), row)
        self.assertIn("claude plugin install shep@mkt", row)

    def test_missing_without_marketplace_says_so(self):
        (row,) = self.rows("- Default: pr-skill: `shep:carry`")
        self.assertTrue(row.startswith("missing skill:shep:carry "), row)
        self.assertIn("does not name its marketplace", row)
        self.assertNotIn("<marketplace>", row)

    def test_port_in_backticks_no_line(self):
        self.assertEqual(self.rows("- Default: ui-look: open `localhost:8443` in a browser"), [])

    def test_name_outside_role_map_ignored(self):
        self.assertEqual(self.rows("- Default: pr-skill: none", extra="Run `test:e2e` first."), [])

    def test_installed_plugin_without_skill_missing(self):
        self.install("shep", "mkt", ["other"])
        (row,) = self.rows("- Default: pr-skill: `shep:carry`")
        self.assertIn("is installed but has no skill carry", row)

    def test_plugin_installed_for_other_scope_missing(self):
        self.install("shep", "mkt", ["carry"], scope="project")
        (row,) = self.rows("- Default: pr-skill: `shep:carry`")
        self.assertTrue(row.startswith("missing "), row)
        self.assertIn("installed for another scope", row)

    def test_disabled_plugin_missing(self):
        self.install("shep", "mkt", ["carry"], enabled=False)
        (row,) = self.rows("- Default: pr-skill: `shep:carry`")
        self.assertIn("disabled", row)

    def test_bin_script_imports_on_python_39(self):
        proc = subprocess.run([sys.executable, PREREQS], capture_output=True, text=True,
                              env=dict(os.environ, CLAUDE_CONFIG_DIR=self.cfg), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(PREREQS) as fh:
            self.assertIn("from __future__ import annotations", fh.read())

    def test_row_name_is_skill_prefixed(self):
        self.install("shep", "mkt", ["carry"])
        self.assertTrue(all(r.split(" ")[1].startswith("skill:") for r in self.rows("- Default: pr-skill: `shep:carry`")))


if __name__ == "__main__":
    unittest.main()
