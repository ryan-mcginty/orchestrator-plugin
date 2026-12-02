"""Tests for the resume pointer: the bin command that records it and the SessionStart(clear) hook that injects it."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-resume-pointer")
HOOK = os.path.join(PLUGIN, "hooks", "resume_pointer.py")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import pointer  # noqa: E402


class PointerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        self.proj = os.path.join(self.tmp, "proj")
        self.other = os.path.join(self.tmp, "other")
        os.makedirs(self.proj)
        os.makedirs(self.other)
        self.cont = os.path.join(self.proj, "artifacts", "CONTINUATION.md")
        os.makedirs(os.path.dirname(self.cont))
        with open(self.cont, "w", encoding="utf-8") as fh:
            fh.write("# continuation\n")

    def env(self, **extra):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.tmp, "CLAUDE_PLUGIN_DATA": self.data}
        env.update(extra)
        return {k: v for k, v in env.items() if v is not None}

    def set_pointer(self, cwd=None, path=None, expect=0, **env):
        proc = subprocess.run(
            [sys.executable, CLI, "set", "--cwd", cwd or self.proj, path or self.cont],
            capture_output=True, text=True, env=self.env(**env), timeout=30,
        )
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def session_start(self, cwd=None, source="clear"):
        payload = {"hook_event_name": "SessionStart", "source": source, "cwd": cwd or self.proj, "session_id": "s"}
        proc = subprocess.run(
            [sys.executable, HOOK], input=json.dumps(payload), capture_output=True, text=True, env=self.env(), timeout=30
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def pointer_files(self):
        d = os.path.join(self.data, "pointers")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def context(self, out):
        return json.loads(out)["hookSpecificOutput"]["additionalContext"]


class PointerTests(PointerCase):
    def test_pointer_injected_once(self):
        self.set_pointer()
        self.assertEqual(len(self.pointer_files()), 1)
        out = self.session_start()
        self.assertEqual(self.context(out), "Read %s and continue from it." % self.cont)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertEqual(self.pointer_files(), [])  # deleted after injecting
        self.assertEqual(self.session_start(), "")  # one-shot

    def test_other_cwd_not_injected(self):
        self.set_pointer()
        self.assertEqual(self.session_start(cwd=self.other), "")
        self.assertEqual(len(self.pointer_files()), 1)  # left for its own project
        self.assertIn(self.cont, self.context(self.session_start()))  # control: the right cwd still gets it

    def test_session_in_a_subdirectory_finds_the_project_pointer(self):
        sub = os.path.join(self.proj, "packages", "app")
        os.makedirs(sub)
        self.set_pointer()
        self.assertEqual(self.session_start(cwd=self.other), "")  # control: an unrelated tree finds nothing
        self.assertIn(self.cont, self.context(self.session_start(cwd=sub)))
        self.assertEqual(self.pointer_files(), [])

    def test_orphaned_temp_files_are_swept_when_old(self):
        self.set_pointer()
        d = os.path.join(self.data, "pointers")
        old = os.path.join(d, "abc.json.tmp.1")
        new = os.path.join(d, "def.json.tmp.2")
        for p in (old, new):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("{")
        stale = time.time() - 25 * 3600
        os.utime(old, (stale, stale))
        self.session_start(cwd=self.other)
        names = os.listdir(d)
        self.assertNotIn("abc.json.tmp.1", names)
        self.assertIn("def.json.tmp.2", names)  # control: a recent one may belong to a live writer

    def test_symlinked_cwd_resolves_to_same_key(self):
        link = os.path.join(self.tmp, "link")
        os.symlink(self.proj, link)
        self.set_pointer(cwd=link)
        self.assertIn(self.cont, self.context(self.session_start(cwd=self.proj)))

    def test_stale_pointer_ignored(self):
        self.set_pointer()
        path = os.path.join(self.data, "pointers", self.pointer_files()[0])
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        record["created"] = time.time() - 25 * 3600
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        self.assertEqual(self.session_start(), "")
        self.assertEqual(self.pointer_files(), [])  # dropped
        # control: a fresh pointer written afterwards is injected
        self.set_pointer()
        self.assertIn(self.cont, self.context(self.session_start()))

    def test_stale_pointers_for_other_projects_are_dropped(self):
        self.set_pointer(cwd=self.other, path=self.cont)
        path = os.path.join(self.data, "pointers", self.pointer_files()[0])
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        record["created"] = time.time() - 30 * 3600
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        self.assertEqual(self.session_start(), "")
        self.assertEqual(self.pointer_files(), [])

    def test_missing_target_file_reported(self):
        self.set_pointer()
        os.remove(self.cont)
        out = self.session_start()
        text = self.context(out)
        self.assertIn(self.cont, text)
        self.assertIn("no longer exists", text)
        self.assertNotIn("continue from it", text)
        self.assertEqual(self.session_start(), "")  # reported once

    def test_only_clear_source_injects(self):
        self.set_pointer()
        for source in ("startup", "resume", "compact", "fork"):
            with self.subTest(source=source):
                self.assertEqual(self.session_start(source=source), "")
        self.assertEqual(len(self.pointer_files()), 1)  # untouched by the other sources
        self.assertIn(self.cont, self.context(self.session_start(source="clear")))

    def test_malformed_stdin_and_pointer_are_silent(self):
        for raw in ("", "{nope", "[1]"):
            proc = subprocess.run([sys.executable, HOOK], input=raw, capture_output=True, text=True, env=self.env())
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
        self.set_pointer()
        path = os.path.join(self.data, "pointers", self.pointer_files()[0])
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        self.assertEqual(self.session_start(), "")

    def test_no_plugin_data_is_silent(self):
        payload = json.dumps({"source": "clear", "cwd": self.proj})
        proc = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, env=self.env(CLAUDE_PLUGIN_DATA=None))
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))


class CliTests(PointerCase):
    def test_relative_path_refused(self):
        self.set_pointer(path="artifacts/CONTINUATION.md", expect=2)
        self.assertEqual(self.pointer_files(), [])

    def test_nonexistent_target_refused(self):
        self.set_pointer(path=os.path.join(self.proj, "nope.md"), expect=2)

    def test_set_is_idempotent_per_project(self):
        self.set_pointer()
        self.set_pointer()
        self.assertEqual(len(self.pointer_files()), 1)

    def test_data_dir_flag_and_missing_data_dir(self):
        proc = subprocess.run(
            [sys.executable, CLI, "set", "--cwd", self.proj, "--data-dir", os.path.join(self.tmp, "d2"), self.cont],
            capture_output=True, text=True, env=self.env(CLAUDE_PLUGIN_DATA=None),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(os.listdir(os.path.join(self.tmp, "d2", "pointers"))), 1)
        proc = subprocess.run(
            [sys.executable, CLI, "set", "--cwd", self.proj, self.cont],
            capture_output=True, text=True, env=self.env(CLAUDE_PLUGIN_DATA=None),
        )
        self.assertEqual(proc.returncode, 2)  # the in-place source dir gives no way to locate the data dir
        self.assertIn("data", proc.stderr.lower())

    def test_data_dir_derived_from_cache_layout(self):
        cfg = os.path.join(self.tmp, "cfg")
        root = os.path.join(cfg, "plugins", "cache", "my.mp", "orchestrator", "abc123")
        shutil.copytree(PLUGIN, root, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        proc = subprocess.run(
            [sys.executable, os.path.join(root, "bin", "orch-resume-pointer"), "set", "--cwd", self.proj, self.cont],
            capture_output=True, text=True, env=self.env(CLAUDE_PLUGIN_DATA=None, CLAUDE_CONFIG_DIR=cfg),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        derived = os.path.join(cfg, "plugins", "data", "orchestrator-my-mp", "pointers")
        self.assertEqual(len(os.listdir(derived)), 1)

    def test_pointer_key_is_sha256_of_realpath(self):
        self.set_pointer()
        self.assertEqual(self.pointer_files(), [pointer.key(self.proj) + ".json"])

    def test_clear_subcommand(self):
        self.set_pointer()
        proc = subprocess.run(
            [sys.executable, CLI, "clear", "--cwd", self.proj], capture_output=True, text=True, env=self.env()
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.pointer_files(), [])


if __name__ == "__main__":
    unittest.main()
