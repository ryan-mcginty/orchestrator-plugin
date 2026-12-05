"""Tests for orchlib.pluginskills: the role map's plugin-skill tokens and the installed-plugin lookup.

The installed-plugin shapes are the ones read from a real install: `<config dir>/plugins/installed_plugins.json` maps
`<plugin>@<marketplace>` to a list of entries `{scope, installPath, ...}`, and `<config dir>/settings.json` carries
`enabledPlugins` (`<plugin>@<marketplace>`: bool). No project-scope entry has been seen on a real install, so a scope
other than `user` is treated as not installed here.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import pluginskills

ROLE_MAP = """---
name: orchestrator-profile
---

# Profile

## Role map

| Work | Skill or tool |
| --- | --- |
| Debugging | `debugpkg:systematic` (`debugpkg@example-market`) before any fix |
| Browser | `localhost:8443` and `high` and `main` |
| Review | `acme-review`, `reviewpkg:deep` |

```text
| fenced | `fencepkg:ignored` |
```

- Rule: pr-skill: `prpkg:carry`, installed with `prpkg@other-market`
  wrapped line naming `wrapped:skill`.

## Plan contracts

- Run `test:e2e` and `plug:outside`.
"""


class PluginSkillsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(os.path.join(self.cfg, "plugins"))
        self.env = {"CLAUDE_CONFIG_DIR": self.cfg}
        self.entries = {}
        self.enabled = {}

    def install(self, plugin, market, skills, scope="user", enabled=True, write_enabled=True):
        path = os.path.join(self.tmp, "cache", plugin)
        for skill in skills:
            os.makedirs(os.path.join(path, "skills", skill), exist_ok=True)
            with open(os.path.join(path, "skills", skill, "SKILL.md"), "w") as fh:
                fh.write("---\nname: %s\n---\n" % skill)
        key = "%s@%s" % (plugin, market)
        self.entries.setdefault(key, []).append({"scope": scope, "installPath": path, "version": "1"})
        if write_enabled:
            self.enabled[key] = enabled
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"version": 2, "plugins": self.entries}, fh)
        with open(os.path.join(self.cfg, "settings.json"), "w") as fh:
            json.dump({"enabledPlugins": self.enabled}, fh)

    def role_map(self):
        path = os.path.join(self.tmp, "profile.md")
        with open(path, "w") as fh:
            fh.write(ROLE_MAP)
        return path

    def test_role_map_tokens_only_in_role_map(self):
        got = pluginskills.role_map_skills(self.role_map())
        self.assertEqual(got, [("debugpkg", "systematic", "example-market"), ("reviewpkg", "deep", None),
                               ("prpkg", "carry", "other-market"), ("wrapped", "skill", None)])
        names = [(p, s) for p, s, _m in got]
        for absent in (("localhost", "8443"), ("test", "e2e"), ("plug", "outside"), ("fencepkg", "ignored")):
            self.assertNotIn(absent, names)

    def test_bare_tokens_only_in_role_map(self):
        got = pluginskills.role_map_bare_tokens(self.role_map())
        self.assertIn("acme-review", got)
        self.assertIn("high", got)
        self.assertNotIn("systematic", got)
        self.assertNotIn("debugpkg:systematic", got)

    def test_installed_skill_found(self):
        self.install("debugpkg", "example-market", ["systematic"])
        self.assertEqual(pluginskills.skill_status(self.env, "debugpkg", "systematic"), "ok")
        self.assertEqual(pluginskills.skill_status(self.env, "debugpkg", "systematic", "example-market"), "ok")
        self.assertEqual(pluginskills.installed_skills(self.env), [("debugpkg", "systematic")])

    def test_missing_plugin_and_missing_skill_distinguished(self):
        self.install("debugpkg", "example-market", ["systematic"])
        self.assertEqual(pluginskills.skill_status(self.env, "nopkg", "x"), "not-installed")
        self.assertEqual(pluginskills.skill_status(self.env, "debugpkg", "other"), "no-skill")
        self.assertEqual(pluginskills.skill_status(self.env, "debugpkg", "systematic", "different-market"),
                         "not-installed")

    def test_non_user_scope_not_found(self):
        self.install("projpkg", "example-market", ["s"], scope="project")
        self.assertEqual(pluginskills.skill_status(self.env, "projpkg", "s"), "other-scope")
        self.assertEqual(pluginskills.installed_skills(self.env), [])

    def test_disabled_plugin_not_found(self):
        self.install("offpkg", "example-market", ["s"], enabled=False)
        self.assertEqual(pluginskills.skill_status(self.env, "offpkg", "s"), "disabled")
        self.assertEqual(pluginskills.installed_skills(self.env), [])

    def test_hook_status(self):
        self.install("hookpkg", "example-market", [])
        self.assertEqual(pluginskills.hook_status(self.env, "hookpkg", "hooks/h.py"), "no-file")
        os.makedirs(os.path.join(self.tmp, "cache", "hookpkg", "hooks"))
        open(os.path.join(self.tmp, "cache", "hookpkg", "hooks", "h.py"), "w").close()
        self.assertEqual(pluginskills.hook_status(self.env, "hookpkg", "hooks/h.py"), "ok")
        self.assertEqual(pluginskills.hook_status(self.env, "nopkg", "hooks/h.py"), "not-installed")
        self.install("hookpkg", "example-market", [], enabled=False)
        self.assertEqual(pluginskills.hook_status(self.env, "hookpkg", "hooks/h.py"), "disabled")

    def test_no_enabled_entry_counts_as_enabled(self):
        self.install("quietpkg", "example-market", ["s"], write_enabled=False)
        self.assertEqual(pluginskills.skill_status(self.env, "quietpkg", "s"), "ok")

    def test_unreadable_install_file_finds_nothing(self):
        self.assertEqual(pluginskills.skill_status(self.env, "any", "x"), "not-installed")
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
            fh.write("not json")
        self.assertEqual(pluginskills.skill_status(self.env, "any", "x"), "not-installed")
        self.assertEqual(pluginskills.installed_skills(self.env), [])

    def test_a_skill_folder_needs_a_skill_file(self):
        self.install("hollowpkg", "m", ["real"])
        os.makedirs(os.path.join(self.tmp, "cache", "hollowpkg", "skills", "ghost"))
        self.assertEqual(pluginskills.skill_status(self.env, "hollowpkg", "ghost"), "no-skill")
        self.assertEqual(pluginskills.installed_skills(self.env), [("hollowpkg", "real")])

    def test_json_that_is_not_an_object_finds_nothing(self):
        for text in ("[]", '"x"', "3"):
            for name in (os.path.join("plugins", "installed_plugins.json"), "settings.json"):
                with open(os.path.join(self.cfg, name), "w") as fh:
                    fh.write(text)
            self.assertEqual(pluginskills.skill_status(self.env, "any", "x"), "not-installed")
            self.assertEqual(pluginskills.installed_skills(self.env), [])

    def test_user_scope_wins_over_other_scope_entry(self):
        self.install("twopkg", "m", ["s"], scope="project")
        self.install("twopkg", "m", ["s"], scope="user")
        self.assertEqual(pluginskills.skill_status(self.env, "twopkg", "s"), "ok")


if __name__ == "__main__":
    unittest.main()
