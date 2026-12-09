"""The close guard hook is registered: `hooks/hooks.json` of the paradev plugin runs `close_guard.py` through the marked-session gate on PreToolUse / Bash,
inside the hook's own timeout, and the manifest declares the mode option with the log-only default.

A hook nobody registers guards nothing, and a registration that is not the exact entry the plugin ships is the thing the
planted violations below remove.
"""
import copy
import json
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PARADEV = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev")
SCRIPT = "${CLAUDE_PLUGIN_ROOT}/hooks/close_guard.py"


def load(*parts):
    with open(os.path.join(PARADEV, *parts), encoding="utf-8") as fh:
        return json.load(fh)


def entries(hooks, event, matcher):
    """The commands of every `event` entry whose matcher is `matcher`."""
    return [h for e in hooks["hooks"].get(event, []) if e.get("matcher") == matcher for h in e.get("hooks", [])]


def registered(hooks):
    """The close guard's registrations on PreToolUse / Bash."""
    return [h for h in entries(hooks, "PreToolUse", "Bash") if SCRIPT in h.get("args", [])]


class Wiring(unittest.TestCase):
    def test_close_guard_runs_on_pretooluse_bash(self):
        found = registered(load("hooks", "hooks.json"))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["type"], found[0]["command"], found[0]["args"], found[0]["timeout"]),
                         ("command", "sh", ["${CLAUDE_PLUGIN_ROOT}/hooks/gate.sh", "marked", SCRIPT], 10))

    def test_the_script_exists_and_the_question_hooks_are_still_registered(self):
        self.assertTrue(os.path.isfile(os.path.join(PARADEV, "hooks", "close_guard.py")))
        hooks = load("hooks", "hooks.json")
        self.assertTrue(entries(hooks, "PreToolUse", "AskUserQuestion"))
        self.assertTrue(entries(hooks, "PostToolUse", "Bash"))

    def test_the_finder_timeout_fits_inside_the_hook_timeout(self):
        import sys
        sys.path.insert(0, os.path.join(PARADEV, "lib"))
        import guardsession
        self.assertLess(guardsession.TIMEOUT, registered(load("hooks", "hooks.json"))[0]["timeout"])

    def test_the_manifest_option_ships_log_only(self):
        option = load(".claude-plugin", "plugin.json")["userConfig"]["close_guard_mode"]
        self.assertEqual((option["type"], option["default"]), ("string", "log"))

    def test_a_hooks_file_without_the_entry_fails_the_check(self):
        """Planted violation: the same file with the entry removed, on another event, or on another matcher."""
        hooks = load("hooks", "hooks.json")
        without = copy.deepcopy(hooks)
        without["hooks"]["PreToolUse"] = [e for e in without["hooks"]["PreToolUse"] if e.get("matcher") != "Bash"]
        self.assertEqual(registered(without), [])
        moved = copy.deepcopy(hooks)
        moved["hooks"]["PostToolUse"] = moved["hooks"]["PreToolUse"][-1:]
        moved["hooks"]["PreToolUse"] = [e for e in moved["hooks"]["PreToolUse"] if e.get("matcher") != "Bash"]
        self.assertEqual(registered(moved), [])
        wrong = copy.deepcopy(hooks)
        wrong["hooks"]["PreToolUse"][-1]["matcher"] = "Edit"
        self.assertEqual(registered(wrong), [])


if __name__ == "__main__":
    unittest.main()
