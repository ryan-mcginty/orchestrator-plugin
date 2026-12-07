"""Manifest and marketplace shape checks, plus the single-place rule for seam thresholds."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PLUGINS = ["orchestrator", "orchestrator-nx", "orchestrator-paradev", "orchestrator-superpowers"]
PRESETS = PLUGINS[1:]

# Built at runtime so this file itself never holds a threshold literal.
SOFT = "25" + "0000"
HARD = "40" + "0000"
LITERAL = re.compile(
    r"(?<![0-9])(%s|%s)(?![0-9])|(?<![0-9])(250|400)[,_]000(?![0-9])|(?<![0-9])(250|400)\s?k\b"
    % (SOFT, HARD),
    re.I,
)
SKIP_DIRS = {".git", "docs", "__pycache__"}
# CHANGELOG.md quotes released commit descriptions, which may mention any number; the leak check still scans it.
SKIP_FILES = {"CHANGELOG.md"}
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def plugin_json(name, root=ROOT):
    return os.path.join(root, "plugins", name, ".claude-plugin", "plugin.json")


def literal_hits(root):
    """Relative paths of files (outside .git and docs/) that hold a threshold literal."""
    hits = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name in SKIP_FILES:
                continue
            path = os.path.join(base, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except (UnicodeDecodeError, OSError):
                continue
            if LITERAL.search(text):
                hits.append(os.path.relpath(path, root))
    return sorted(hits)


class ManifestTests(unittest.TestCase):
    def test_every_manifest_parses(self):
        load(os.path.join(ROOT, ".claude-plugin", "marketplace.json"))
        for name in PLUGINS:
            load(plugin_json(name))

    def test_marketplace_shape(self):
        mp = load(os.path.join(ROOT, ".claude-plugin", "marketplace.json"))
        self.assertTrue(mp.get("name"))
        self.assertTrue(mp.get("owner", {}).get("name"))
        entries = {p["name"]: p for p in mp["plugins"]}
        self.assertEqual(sorted(entries), sorted(PLUGINS))
        for name, entry in entries.items():
            src = entry["source"]
            self.assertTrue(src.startswith("./"), name)
            self.assertTrue(os.path.isdir(os.path.join(ROOT, src)), "%s source missing" % name)
            self.assertNotIn("version", entry, "%s entry must not pin a version" % name)

    def test_core_user_config(self):
        cfg = load(plugin_json("orchestrator"))["userConfig"]
        self.assertEqual(sorted(cfg), ["prose_ask_check", "seam_hard", "seam_soft", "seam_warn_enabled"])
        self.assertEqual((cfg["prose_ask_check"]["type"], cfg["prose_ask_check"]["default"]), ("boolean", True))
        self.assertEqual((cfg["seam_soft"]["type"], cfg["seam_soft"]["default"]), ("number", int(SOFT)))
        self.assertEqual((cfg["seam_hard"]["type"], cfg["seam_hard"]["default"]), ("number", int(HARD)))
        self.assertEqual(
            (cfg["seam_warn_enabled"]["type"], cfg["seam_warn_enabled"]["default"]), ("boolean", True)
        )
        for key, opt in cfg.items():
            self.assertTrue(opt.get("title"), key)
            self.assertTrue(opt.get("description"), key)

    def test_presets_depend_on_core(self):
        for name in PRESETS:
            deps = load(plugin_json(name)).get("dependencies", [])
            names = [d if isinstance(d, str) else d.get("name") for d in deps]
            self.assertIn("orchestrator", names, name)
            cfg = load(plugin_json(name)).get("userConfig", {})
            self.assertFalse({"seam_soft", "seam_hard", "seam_warn_enabled", "prose_ask_check"} & set(cfg), name)

    def test_every_plugin_carries_the_same_semver_version(self):
        versions = {name: load(plugin_json(name)).get("version") for name in PLUGINS}
        for name, version in versions.items():
            self.assertRegex(version or "", SEMVER, "%s needs a x.y.z version" % name)
        self.assertEqual(len(set(versions.values())), 1, "the four plugins share one version: %r" % versions)

    def test_changelog_heading_matches_the_manifest_after_a_release(self):
        """Once a release commit exists in history, the newest CHANGELOG heading is the manifests' version. Before the
        first one it checks nothing: the bootstrap tags v1.0.0 without writing a heading. It returns rather than skips, so
        the suite's skip count (pinned in ci.yml) does not change when the first release commit lands."""
        log = subprocess.run(["git", "-C", ROOT, "log", "--format=%s"], capture_output=True, text=True)
        if log.returncode != 0:
            return  # no git history here
        if not any(line.startswith("chore(release): v") for line in log.stdout.splitlines()):
            return  # no release commit in history yet
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as fh:
            m = re.search(r"^## v?(\d+\.\d+\.\d+)\b", fh.read(), re.M)
        self.assertIsNotNone(m, "CHANGELOG.md has no version heading")
        self.assertEqual(m.group(1), load(plugin_json("orchestrator"))["version"])

    def test_names_and_descriptions(self):
        for name in PLUGINS:
            manifest = load(plugin_json(name))
            self.assertEqual(manifest["name"], name)
            self.assertTrue(manifest.get("description"), name)

    def test_prose_ask_hook_registered_on_stop_only(self):
        hooks = load(os.path.join(ROOT, "plugins", "orchestrator", "hooks", "hooks.json"))["hooks"]
        script = "${CLAUDE_PLUGIN_ROOT}/hooks/prose_ask.py"
        for event, group in hooks.items():
            found = [h for g in group for h in g["hooks"] if h.get("args") == [script]]
            if event == "Stop":
                self.assertEqual(len(found), 1, "Stop must run the prose-ask hook once")
                self.assertEqual(found[0]["command"], "python3")
                self.assertTrue(found[0].get("timeout"), "the hook needs a timeout")
            else:
                self.assertEqual(found, [], "the prose-ask hook runs only at Stop, not %s" % event)

    def test_session_state_hook_registered_on_five_events(self):
        hooks = load(os.path.join(ROOT, "plugins", "orchestrator", "hooks", "hooks.json"))["hooks"]
        script = "${CLAUDE_PLUGIN_ROOT}/hooks/session_state.py"
        for event in ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd"):
            entries = [h for group in hooks[event] for h in group["hooks"]
                       if h.get("command") == "python3" and h.get("args") == [script]]
            self.assertEqual(len(entries), 1, event)
            self.assertEqual(entries[0].get("timeout"), 15, event)
        groups = [g for g in hooks["SessionStart"] if g.get("matcher") == "clear"]
        self.assertEqual(len(groups), 1)  # the resume-pointer entry stays

    def test_thresholds_single_place(self):
        hits = literal_hits(ROOT)
        core = os.path.join("plugins", "orchestrator", ".claude-plugin", "plugin.json")
        self.assertIn(core, hits, "positive control: the core manifest must hold the defaults")
        self.assertEqual([h for h in hits if h != core], [], "threshold literal outside userConfig")

    def test_changelog_is_skipped_by_the_threshold_scan(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "CHANGELOG.md"), "w", encoding="utf-8") as fh:
                fh.write("- raise the warning to %s tokens\n" % SOFT)
            with open(os.path.join(tmp, "NOTES.md"), "w", encoding="utf-8") as fh:
                fh.write("- raise the warning to %s tokens\n" % SOFT)
            self.assertEqual(literal_hits(tmp), ["NOTES.md"], "control: another file is still caught")
        finally:
            shutil.rmtree(tmp)

    def test_thresholds_check_fails_on_planted_literal(self):
        tmp = tempfile.mkdtemp()
        try:
            copy = os.path.join(tmp, "repo")
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git"))
            skill = os.path.join(copy, "plugins", "orchestrator", "skills", "planted")
            os.makedirs(skill)
            with open(os.path.join(skill, "SKILL.md"), "w", encoding="utf-8") as fh:
                fh.write("warn at %s tokens\n" % SOFT)
            self.assertIn(os.path.join("plugins", "orchestrator", "skills", "planted", "SKILL.md"), literal_hits(copy))
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
