"""Every Python bin script starts under `PYTHONOPTIMIZE=2`, where `__doc__` is None and an unguarded `__doc__.split(...)`
fails before the script parses its arguments. The bin set comes from `tools/pyfiles.py`, the one owner of the file set."""
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
PYFILES = os.path.join(REPO, "tools", "pyfiles.py")
BIN = re.compile(r"^plugins/[^/]+/bin/[^/]+$")


def python_bins():
    proc = subprocess.run([sys.executable, "-B", PYFILES, "--root", REPO], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return [f for f in proc.stdout.splitlines() if BIN.match(f)]


class OptimizedStartTests(unittest.TestCase):
    def test_every_python_bin_prints_help_without_a_traceback_when_optimized(self):
        bins = python_bins()
        self.assertGreater(len(bins), 0)
        # a scratch HOME and cwd: `--help` exits before any side effect, and this keeps a bin that did act off the real one
        with tempfile.TemporaryDirectory() as scratch:
            env = dict(os.environ, PYTHONOPTIMIZE="2", HOME=scratch, CLAUDE_CONFIG_DIR=os.path.join(scratch, "cfg"))
            checked = 0
            for rel in bins:
                with self.subTest(bin=rel):
                    proc = subprocess.run([sys.executable, os.path.join(REPO, rel), "--help"], env=env, cwd=scratch,
                                          capture_output=True, text=True, timeout=60)
                    self.assertNotIn("Traceback", proc.stderr, proc.stderr)
                    checked += 1
            self.assertEqual(checked, len(bins))


if __name__ == "__main__":
    unittest.main()
