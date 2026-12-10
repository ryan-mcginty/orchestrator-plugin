"""Tests for `orchlib.migrations` (the global auto-compact setting the plugin used to write) and the `orch-migrate`
command."""
import builtins
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-migrate")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import migrations

IDENT = "autocompact-global"


class MigrationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.cfg)
        self.managed = os.path.join(self.tmp, "managed.json")
        self.env = {"CLAUDE_CONFIG_DIR": self.cfg, "HOME": self.tmp}

    def write(self, name, data):
        with open(os.path.join(self.cfg, name), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def settings(self):
        return os.path.join(self.cfg, "settings.json")

    def legacy(self):
        return os.path.join(self.cfg, ".claude.json")

    def pending(self, env=None):
        return migrations.pending(env or self.env, self.data, managed_path=self.managed)


class DetectionTests(MigrationCase):
    def test_user_settings_false_is_pending(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        self.assertEqual(migrations.autocompact_global(self.env), (self.settings(), False))
        self.assertEqual(self.pending(), [IDENT])

    def test_settings_key_decides_alone(self):
        self.write("settings.json", {"autoCompactEnabled": True})
        self.write(".claude.json", {"autoCompactEnabled": False})
        opened = []
        real = builtins.open

        def spy(path, *args, **kwargs):
            opened.append(str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(builtins, "open", spy):
            self.assertEqual(migrations.autocompact_global(self.env), (self.settings(), True))
            self.assertEqual(self.pending(), [])
        self.assertIn(self.settings(), opened)
        self.assertNotIn(self.legacy(), opened)

    def test_legacy_false_pending_when_settings_silent(self):
        self.write("settings.json", {"theme": "auto"})
        self.write(".claude.json", {"autoCompactEnabled": False})
        self.assertEqual(migrations.autocompact_global(self.env), (self.legacy(), False))
        self.assertEqual(self.pending(), [IDENT])

    def test_nothing_set_is_not_pending(self):
        self.assertIsNone(migrations.autocompact_global(self.env))
        self.assertEqual(self.pending(), [])

    def test_legacy_true_is_not_pending(self):
        self.write(".claude.json", {"autoCompactEnabled": True})
        self.assertEqual(self.pending(), [])

    def test_a_non_boolean_value_is_not_a_value(self):
        self.write("settings.json", {"autoCompactEnabled": "false"})
        self.assertIsNone(migrations.autocompact_global(self.env))

    def test_managed_or_env_override_not_pending(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        self.assertEqual(self.pending(), [IDENT])  # control: the same files are pending without an override
        with open(self.managed, "w") as fh:
            json.dump({"autoCompactEnabled": True}, fh)
        self.assertEqual(self.pending(), [])
        os.remove(self.managed)
        self.assertEqual(self.pending(dict(self.env, DISABLE_AUTO_COMPACT="1")), [])
        self.assertEqual(self.pending(dict(self.env, DISABLE_COMPACT="true")), [])


class WordingTests(MigrationCase):
    def test_wording_names_the_path_found(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        line = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("autoCompactEnabled is set to false in %s" % self.settings(), line)
        self.assertIn("/orchestrator:orchestrator-setup", line)
        self.assertIn("only in orchestrator and seat sessions", line)
        self.assertNotIn("setup wrote", line)
        os.remove(self.settings())
        self.write(".claude.json", {"autoCompactEnabled": False})
        self.assertIn("in %s" % self.legacy(), migrations.notice(self.env, self.data, managed_path=self.managed))

    def test_no_notice_when_nothing_is_pending(self):
        self.assertIsNone(migrations.notice(self.env, self.data, managed_path=self.managed))


class OneReadTests(MigrationCase):
    """The global config is rewritten by Claude Code while a session starts: a second read can find it unreadable."""

    def test_notice_reads_the_global_config_once(self):
        with mock.patch.object(migrations, "autocompact_global", side_effect=[(self.settings(), False), None]) as spy:
            line = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertEqual(spy.call_count, 1)
        self.assertIn("in %s" % self.settings(), line)

    def test_orch_migrate_keep_reads_the_global_config_once(self):
        loader = importlib.machinery.SourceFileLoader("orch_migrate_cli", CLI)
        spec = importlib.util.spec_from_loader("orch_migrate_cli", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        out = io.StringIO()
        with mock.patch.object(migrations, "autocompact_global", side_effect=[(self.settings(), False), None]) as spy, \
                mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            rc = module.main(["keep", IDENT, "--data-dir", self.data])
        self.assertEqual((rc, out.getvalue().strip()), (0, "kept: %s" % IDENT))
        self.assertEqual(spy.call_count, 1)
        self.assertTrue(migrations.kept(self.data, IDENT))


class KeepTests(MigrationCase):
    def test_keep_silences(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        path = migrations.keep(self.data, IDENT, self.settings(), 1700000000)
        self.assertEqual(path, os.path.join(self.data, "migrations", IDENT + ".keep"))
        with open(path) as fh:
            record = json.load(fh)
        self.assertEqual(record["path"], self.settings())
        self.assertIn("at", record)
        self.assertEqual(self.pending(), [])
        self.assertIsNone(migrations.notice(self.env, self.data, managed_path=self.managed))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_unkeep_restores(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        migrations.keep(self.data, IDENT, self.settings(), 1700000000)
        self.assertTrue(migrations.unkeep(self.data, IDENT))
        self.assertEqual(self.pending(), [IDENT])
        self.assertFalse(migrations.unkeep(self.data, IDENT))  # nothing left to remove

    def test_unknown_ident_is_refused(self):
        with self.assertRaises(ValueError):
            migrations.keep(self.data, "nonsense", "x", 0)
        with self.assertRaises(ValueError):
            migrations.unkeep(self.data, "../escape")


class CliTests(MigrationCase):
    def run_cli(self, *args, env=None):
        full = {"PATH": os.environ["PATH"], "HOME": self.tmp, "CLAUDE_CONFIG_DIR": self.cfg}
        full.update(env or {})
        return subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, env=full, timeout=30)

    def test_list_keep_unkeep_roundtrip(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        proc = self.run_cli("list", "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout), (0, "%s: pending\n" % IDENT))
        proc = self.run_cli("keep", IDENT, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "kept: %s" % IDENT))
        self.assertEqual(self.run_cli("list", "--data-dir", self.data).stdout, "%s: kept\n" % IDENT)
        proc = self.run_cli("unkeep", IDENT, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "unkept: %s" % IDENT))
        self.assertEqual(self.run_cli("list", "--data-dir", self.data).stdout, "%s: pending\n" % IDENT)

    def test_list_when_resolved(self):
        proc = self.run_cli("list", "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout), (0, "%s: clear\n" % IDENT))

    def test_keep_when_not_pending_writes_nothing(self):
        proc = self.run_cli("keep", IDENT, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "not pending: %s" % IDENT))
        self.assertFalse(os.path.exists(os.path.join(self.data, "migrations")))

    def test_bad_input_is_one_line_exit_2(self):
        for args in (["keep", "nonsense", "--data-dir", self.data], ["keep"], ["bogus"], [], ["list", "--nope"]):
            proc = self.run_cli(*args)
            self.assertEqual(proc.returncode, 2, args)
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, (args, proc.stderr))
            self.assertNotIn("Traceback", proc.stderr)

    def test_keep_with_a_file_where_the_folder_belongs_is_one_line_exit_2(self):
        os.makedirs(self.data)
        open(os.path.join(self.data, "migrations"), "w").close()
        self.write("settings.json", {"autoCompactEnabled": False})
        proc = self.run_cli("keep", IDENT, "--data-dir", self.data)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        # control: the same data dir with the file gone keeps fine
        os.remove(os.path.join(self.data, "migrations"))
        self.assertEqual(self.run_cli("keep", IDENT, "--data-dir", self.data).returncode, 0)

    def test_unkeep_that_cannot_remove_the_record_is_one_line_exit_2(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        migrations.keep(self.data, IDENT, self.settings(), 0)
        folder = os.path.join(self.data, "migrations")
        os.chmod(folder, 0o500)
        self.addCleanup(os.chmod, folder, 0o700)
        if os.access(folder, os.W_OK):
            self.skipTest("this user can write a read-only folder (root)")
        proc = self.run_cli("unkeep", IDENT, "--data-dir", self.data)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_a_failed_keep_leaves_no_temp_file(self):
        os.makedirs(os.path.join(self.data, "migrations"))
        with mock.patch("orchlib.migrations.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                migrations.keep(self.data, IDENT, "x", 0)
        self.assertEqual(os.listdir(os.path.join(self.data, "migrations")), [])

    def test_no_data_dir_is_exit_2(self):
        proc = self.run_cli("list")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
