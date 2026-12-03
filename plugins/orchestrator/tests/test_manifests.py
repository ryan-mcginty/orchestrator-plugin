"""Manifest and marketplace shape checks, plus the single-place rule for seam thresholds."""
import json
import os
import re
import shutil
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
        self.assertEqual(sorted(cfg), ["seam_hard", "seam_soft", "seam_warn_enabled"])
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
            self.assertFalse({"seam_soft", "seam_hard", "seam_warn_enabled"} & set(cfg), name)

    def test_no_plugin_sets_version(self):
        self.fail("planted failure for the CI control")
        for name in PLUGINS:
            self.assertNotIn("version", load(plugin_json(name)), name)

    def test_names_and_descriptions(self):
        for name in PLUGINS:
            manifest = load(plugin_json(name))
            self.assertEqual(manifest["name"], name)
            self.assertTrue(manifest.get("description"), name)

    def test_thresholds_single_place(self):
        hits = literal_hits(ROOT)
        core = os.path.join("plugins", "orchestrator", ".claude-plugin", "plugin.json")
        self.assertIn(core, hits, "positive control: the core manifest must hold the defaults")
        self.assertEqual([h for h in hits if h != core], [], "threshold literal outside userConfig")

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
