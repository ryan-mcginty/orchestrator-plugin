"""tools/unit-shards.py: the shard split, the summed unittest summary that tools/ci-suites.sh judges, and what it does
with a failing shard, a shard that ran nothing and bad arguments. The fake suites are tiny files in a temp folder."""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
TOOL = os.path.join(REPO, "tools", "unit-shards.py")
SUITES = os.path.join(REPO, "tools", "ci-suites.sh")
PASSING = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n    def test_b(self):\n        pass\n"
SKIPPING = ("import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('x')\n    def test_a(self):\n        pass\n"
            "    def test_b(self):\n        pass\n")
FAILING = "import unittest\nclass T(unittest.TestCase):\n    def test_planted(self):\n        self.fail('PLANTED-FAILURE')\n"
EMPTY = "import unittest\n"


def load():
    spec = importlib.util.spec_from_file_location("unit_shards_under_test", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


shards = load()


class SplitTests(unittest.TestCase):
    MODS = ["test_a", "test_b", "test_c", "test_d", "test_e"]
    TIMES = {"test_a": 100.0, "test_b": 60.0, "test_c": 50.0, "test_d": 40.0}

    def test_every_module_is_in_exactly_one_shard(self):
        got = shards.split(self.MODS, self.TIMES, 3)
        flat = sorted(m for g in got for m in g)
        self.assertEqual(flat, self.MODS)

    def test_the_split_is_balanced_by_the_times(self):
        got = shards.split(self.MODS, self.TIMES, 2)
        weights = [sum(self.TIMES.get(m, 50.0) for m in g) for g in got]
        self.assertLessEqual(max(weights) - min(weights), 50.0, got)
        self.assertNotIn("test_b", got[[("test_a" in g) for g in got].index(True)])  # control: the two heaviest part

    def test_the_split_is_deterministic(self):
        self.assertEqual(shards.split(self.MODS, self.TIMES, 3), shards.split(self.MODS, self.TIMES, 3))

    def test_an_unlisted_module_weighs_the_median_not_zero(self):
        # test_e has no time: at zero it would join the heaviest shard's partner and the shards would not even out
        got = shards.split(["test_a", "test_b", "test_e"], {"test_a": 10.0, "test_b": 10.0}, 2)
        self.assertEqual(sorted(len(g) for g in got), [1, 2])

    def test_more_shards_than_modules_leaves_no_empty_shard(self):
        got = shards.split(["test_a", "test_b"], {}, 5)
        self.assertEqual(len(got), 2)

    def test_the_shard_count_is_capped_at_twice_the_cpu_count(self):
        cpus = os.cpu_count() or 1
        self.assertEqual(shards.shard_count(999), 2 * cpus)
        self.assertEqual(shards.shard_count(1), 1)
        self.assertEqual(shards.shard_count(0), 1)

    def test_a_timing_row_pasted_into_the_times_file_reads(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("  121.67 test_own_workspace  # 243 tests\n    8.09 test_workflows  # 99 tests, EXIT 1\n")
        self.addCleanup(os.unlink, fh.name)
        self.assertEqual(shards.read_times(fh.name), {"test_own_workspace": 121.67, "test_workflows": 8.09})

    def test_the_times_file_skips_comments_and_blank_lines(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("# note\n\n12.5 test_a\n")
        self.addCleanup(os.unlink, fh.name)
        self.assertEqual(shards.read_times(fh.name), {"test_a": 12.5})

    def test_the_shipped_times_file_names_real_test_files(self):
        times = shards.read_times(shards.DEFAULT_TIMES)
        mods = set(shards.modules(shards.DEFAULT_DIR))
        self.assertTrue(times)
        self.assertEqual(sorted(set(times) - mods), [], "a time for a file that no longer exists")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def put(self, name, body):
        with open(os.path.join(self.dir, name + ".py"), "w") as fh:
            fh.write(body)

    def run_tool(self, *args):
        p = subprocess.run([sys.executable, "-B", TOOL, "--dir", self.dir, "--times", os.devnull] + list(args),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        return p.returncode, p.stdout, p.stderr

    def test_passing_shards_sum_into_one_summary(self):
        for n in ("test_a", "test_b", "test_c"):
            self.put(n, PASSING)
        rc, out, _ = self.run_tool("--shards", "2")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"(?m)^Ran 6 tests in [0-9.]+s$")
        self.assertEqual(out.strip().splitlines()[-1], "OK")

    def test_skips_are_summed_across_shards(self):
        self.put("test_a", SKIPPING)
        self.put("test_b", SKIPPING)
        rc, out, _ = self.run_tool("--shards", "2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.strip().splitlines()[-1], "OK (skipped=2)")

    def test_a_failing_shard_fails_the_run_and_prints_its_output(self):
        self.put("test_a", PASSING)
        self.put("test_b", FAILING)
        rc, out, _ = self.run_tool("--shards", "2")
        self.assertEqual(rc, 1, out)
        self.assertIn("PLANTED-FAILURE", out)
        self.assertIn("FAIL: test_planted", out.split("failed tests:")[1])  # the digest, which survives a log tail
        self.assertEqual(out.strip().splitlines()[-1], "FAILED (a shard failed)")

    def test_a_shard_that_ran_no_test_fails(self):
        self.put("test_a", PASSING)
        self.put("test_b", EMPTY)
        rc, out, _ = self.run_tool("--shards", "1")
        self.assertEqual(rc, 0, out)  # control: one shard with a passing file beside the empty one is a pass
        self.put("test_a", EMPTY)
        rc, out, _ = self.run_tool("--shards", "1")
        self.assertEqual(rc, 1, out)
        self.assertNotEqual(out.strip().splitlines()[-1], "OK")

    def test_a_file_that_does_not_import_fails_the_run(self):
        self.put("test_a", PASSING)
        self.put("test_b", "import no_such_module_planted\n")
        rc, out, _ = self.run_tool("--shards", "2")
        self.assertEqual(rc, 1, out)
        self.assertIn("no_such_module_planted", out)

    def test_each_shard_gets_its_own_tmpdir(self):
        body = ("import os, unittest\nclass T(unittest.TestCase):\n    def test_t(self):\n"
                "        print('TMP=' + os.environ['TMPDIR'])\n        self.fail('show the output')\n")
        self.put("test_a", body)
        self.put("test_b", body)
        _, out, _ = self.run_tool("--shards", "2")
        tmps = {l for l in out.splitlines() if l.startswith("TMP=")}
        self.assertEqual(len(tmps), 2, out)

    def test_a_line_after_the_verdict_does_not_hide_the_skip_count(self):
        late = SKIPPING + "import atexit\natexit.register(lambda: print('LATE-LINE'))\n"
        self.put("test_a", late)
        rc, out, _ = self.run_tool("--shards", "1")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.strip().splitlines()[-1], "OK (skipped=1)")

    def test_a_shard_that_exits_0_without_an_ok_verdict_fails(self):
        # a module that prints a count and a FAILED verdict at import, then exits 0 (a suite once shipped `1 failed` beside exit 0)
        body = "import os, sys\nprint('Ran 3 tests in 0.001s')\nprint()\nprint('FAILED (failures=1)')\nsys.stdout.flush()\nos._exit(0)\n"
        self.put("test_a", body)
        rc, out, _ = self.run_tool("--shards", "1")
        self.assertEqual(rc, 1, out)
        self.assertIn("no OK verdict", out)

    def test_the_tests_folder_is_not_exported_to_child_processes(self):
        body = ("import os, subprocess, sys, unittest\nclass T(unittest.TestCase):\n    def test_child(self):\n"
                "        r = subprocess.run([sys.executable, '-c', 'import helper_planted'], stderr=subprocess.PIPE)\n"
                "        self.assertNotEqual(r.returncode, 0)\n    def test_own_import(self):\n"
                "        import helper_planted\n")
        self.put("test_a", body)
        self.put("helper_planted", "X = 1\n")
        rc, out, _ = self.run_tool("--shards", "1")
        self.assertEqual(rc, 0, out)

    def test_a_relative_dir_works_from_another_directory(self):
        self.put("test_a", PASSING)
        p = subprocess.run([sys.executable, "-B", TOOL, "--dir", os.path.basename(self.dir), "--times", os.devnull],
                           cwd=os.path.dirname(self.dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_bad_arguments_are_one_line_and_exit_2(self):
        self.put("test_a", PASSING)
        for args in (["--shards", "0"], ["--shards", "x"], ["--nope"]):
            rc, out, err = self.run_tool(*args)
            self.assertEqual(rc, 2, args)
            self.assertEqual(len(err.strip().splitlines()), 1, err)
            self.assertNotIn("Traceback", err)

    def test_timing_lists_each_file_longest_first(self):
        self.put("test_a", PASSING)
        # the sleep only gives test_b a measurable duration (a wait on an event would not); 1 s outlasts a slow start
        self.put("test_b", "import time, unittest\nclass T(unittest.TestCase):\n    def test_s(self):\n        time.sleep(1)\n")
        rc, out, _ = self.run_tool("--timing")
        self.assertEqual(rc, 0, out)
        rows = [l.split()[1] for l in out.splitlines() if "test_" in l]
        self.assertEqual(rows, ["test_b", "test_a"])


class ShardedCiSuitesTests(unittest.TestCase):
    """tools/ci-suites.sh judges the summed line: the floor and the skip count apply to the whole sharded suite."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        for n, body in (("test_a", SKIPPING), ("test_b", PASSING), ("test_c", PASSING)):
            with open(os.path.join(self.dir, n + ".py"), "w") as fh:
                fh.write(body)

    def suites(self, **extra):
        cmd = 'unit|^OK( \\([a-z0-9=, ]+\\))?$|python3 -B %s --shards 3 --dir %s --times /dev/null' % (TOOL, self.dir)
        env = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
        env.update(CI_SUITES_ONLY=cmd, **extra)
        p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        return p.returncode, p.stdout

    def test_the_floor_counts_the_sum_of_the_shards(self):
        rc, out = self.suites(CI_UNIT_FLOOR="6")
        self.assertEqual(rc, 0, out)  # 6 tests over three shards: no single shard reaches the floor
        rc, out = self.suites(CI_UNIT_FLOOR="7")
        self.assertEqual(rc, 1, out)
        self.assertIn("below the floor 7", out)

    def test_the_skip_count_is_the_sum_of_the_shards(self):
        rc, out = self.suites(CI_UNIT_FLOOR="1", CI_EXPECT_UNIT_SKIPS="1")
        self.assertEqual(rc, 0, out)
        rc, out = self.suites(CI_UNIT_FLOOR="1", CI_EXPECT_UNIT_SKIPS="0")
        self.assertEqual(rc, 1, out)
        self.assertIn("skipped 1 unit tests, expected 0", out)

    def test_ci_shards_both_unit_jobs(self):
        with open(os.path.join(REPO, ".github", "workflows", "ci.yml")) as fh:
            text = fh.read()
        for job, nxt in (("unit-linux", "unit-macos"), ("unit-macos", "lane-linux")):
            body = text.split("\n  %s:\n" % job)[1].split("\n  %s:\n" % nxt)[0]
            self.assertRegex(body, r'(?m)^          CI_UNIT_SHARDS: "[2-9]"$', job)

    def test_the_default_unit_command_runs_the_shard_runner(self):
        with open(SUITES) as fh:
            text = fh.read()
        self.assertIn('unit|^OK( \\([a-z0-9=, ]+\\))?$|python3 -B tools/unit-shards.py --shards "${CI_UNIT_SHARDS:-1}"', text)


if __name__ == "__main__":
    unittest.main()
