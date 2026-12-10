"""The owner-only write helper, in both plugins (`orchlib.private` and `privatefs` hold the same six functions).

Each test sets umask 022 and restores it, so a mode that comes out right is the helper's and not the umask's. Mode
assertions read the mode bits: CI runs as root, where a permission refusal never happens.
"""
import importlib
import os
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


class PrivateCase:
    """Mixed into one TestCase per module: `self.mod` is the module under test."""
    modname = None

    def setUp(self):
        self.mod = importlib.import_module(self.modname)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.old_umask = os.umask(0o022)

    def tearDown(self):
        os.umask(self.old_umask)
        self.tmp.cleanup()

    def p(self, *parts):
        return os.path.join(self.root, *parts)

    def test_make_dirs_creates_each_new_folder_0700(self):
        self.mod.make_dirs(self.p("a", "b", "c"))
        for rel in (("a",), ("a", "b"), ("a", "b", "c")):
            self.assertEqual(mode(self.p(*rel)), 0o700, rel)

    def test_make_dirs_leaves_an_existing_folder_mode_alone(self):
        os.mkdir(self.p("old"), 0o755)
        os.chmod(self.p("old"), 0o755)
        self.mod.make_dirs(self.p("old", "new"))
        self.assertEqual(mode(self.p("old")), 0o755)
        self.assertEqual(mode(self.p("old", "new")), 0o700)
        self.mod.make_dirs(self.p("old", "new"))  # exists: no error

    def test_make_dirs_refuses_a_file_in_the_way(self):
        open(self.p("f"), "w").close()
        with self.assertRaises(OSError):
            self.mod.make_dirs(self.p("f"))

    def test_write_new_is_0600_and_refuses_an_existing_name(self):
        self.mod.write_new(self.p("n"), b"x")
        self.assertEqual(mode(self.p("n")), 0o600)
        with open(self.p("n"), "rb") as fh:
            self.assertEqual(fh.read(), b"x")
        with self.assertRaises(FileExistsError):
            self.mod.write_new(self.p("n"), b"y")

    def test_open_new_is_0600_and_refuses_an_existing_name_and_a_symlink(self):
        old = os.umask(0o022)
        try:
            os.close(self.mod.open_new(self.p("o")))
        finally:
            os.umask(old)
        self.assertEqual(mode(self.p("o")), 0o600)
        with self.assertRaises(FileExistsError):
            self.mod.open_new(self.p("o"))
        os.symlink(self.p("o"), self.p("olink"))
        with self.assertRaises(OSError):
            self.mod.open_new(self.p("olink"))

    def test_write_new_refuses_a_symlink(self):
        open(self.p("target"), "w").close()
        os.symlink(self.p("target"), self.p("link"))
        with self.assertRaises(OSError):
            self.mod.write_new(self.p("link"), b"x")
        self.assertEqual(os.path.getsize(self.p("target")), 0)

    def test_write_replace_is_0600_and_leaves_no_tmp(self):
        self.mod.write_replace(self.p("r.json"), b"1")
        self.assertEqual(mode(self.p("r.json")), 0o600)
        self.assertEqual(os.listdir(self.root), ["r.json"])

    def test_write_replace_over_a_0644_file_makes_it_0600(self):
        with open(self.p("r"), "w") as fh:
            fh.write("old")
        os.chmod(self.p("r"), 0o644)
        self.mod.write_replace(self.p("r"), b"new")
        self.assertEqual(mode(self.p("r")), 0o600)
        with open(self.p("r"), "rb") as fh:
            self.assertEqual(fh.read(), b"new")

    def test_write_replace_with_stage_dir_leaves_no_temp_in_the_target_folder_after_a_failed_replace(self):
        os.mkdir(self.p("state"))
        os.mkdir(self.p("stage"))
        os.mkdir(self.p("state", "dir"))  # a folder at the target: the rename fails
        with self.assertRaises(OSError):
            self.mod.write_replace(self.p("state", "dir"), b"x", stage_dir=self.p("stage"))
        self.assertEqual(os.listdir(self.p("state")), ["dir"])
        self.assertEqual(os.listdir(self.p("stage")), [])

    def test_write_replace_default_temp_name_matches_the_pointer_sweep(self):
        seen = []
        real = os.replace

        def spy(src, dst):
            seen.append(os.path.basename(src))
            return real(src, dst)
        os.replace = spy
        try:
            self.mod.write_replace(self.p("abc.json"), b"{}")
        finally:
            os.replace = real
        self.assertEqual(len(seen), 1)
        self.assertIn(".json.tmp.", seen[0])

    def test_open_append_refuses_a_symlink_and_keeps_an_existing_mode(self):
        open(self.p("target"), "w").close()
        os.symlink(self.p("target"), self.p("link"))
        with self.assertRaises(OSError):
            self.mod.open_append(self.p("link"))
        fd = self.mod.open_append(self.p("log"))
        os.close(fd)
        self.assertEqual(mode(self.p("log")), 0o600)
        os.chmod(self.p("log"), 0o644)
        os.close(self.mod.open_append(self.p("log")))
        self.assertEqual(mode(self.p("log")), 0o644)

    def test_open_lock_is_0600_and_refuses_a_symlink(self):
        os.close(self.mod.open_lock(self.p("l.lock")))
        self.assertEqual(mode(self.p("l.lock")), 0o600)
        os.symlink(self.p("l.lock"), self.p("link"))
        with self.assertRaises(OSError):
            self.mod.open_lock(self.p("link"))

    def test_safe_dir_refuses_a_symlink_and_tightens_our_own_group_writable_dir(self):
        os.mkdir(self.p("mine"), 0o775)
        os.chmod(self.p("mine"), 0o775)
        self.assertTrue(self.mod.safe_dir(self.p("mine")))
        self.assertEqual(mode(self.p("mine")), 0o700)
        os.symlink(self.p("mine"), self.p("link"))
        self.assertFalse(self.mod.safe_dir(self.p("link")))
        self.assertTrue(self.mod.safe_dir(self.p("fresh", "deeper")))
        self.assertEqual(mode(self.p("fresh")), 0o700)

    def test_safe_dir_refuses_another_users_folder(self):
        real = os.getuid
        os.getuid = lambda: real() + 1  # the folder is then "another uid's", whoever runs the test
        try:
            os.mkdir(self.p("theirs"))
            self.assertFalse(self.mod.safe_dir(self.p("theirs")))
        finally:
            os.getuid = real


class CorePrivate(PrivateCase, unittest.TestCase):
    modname = "orchlib.private"


class ParadevPrivate(PrivateCase, unittest.TestCase):
    modname = "privatefs"


class SameSurface(unittest.TestCase):
    def test_both_copies_hold_the_same_names(self):
        names = {"make_dirs", "safe_dir", "open_new", "write_new", "write_replace", "open_append", "open_lock", "NOFOLLOW"}
        for modname in ("orchlib.private", "privatefs"):
            mod = importlib.import_module(modname)
            self.assertTrue(names <= set(dir(mod)), modname)


if __name__ == "__main__":
    unittest.main()
