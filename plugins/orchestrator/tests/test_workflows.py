"""Checks on .github/workflows/*.yml (line-based; no YAML library) and on tools/ci-suites.sh.

The rules these hold are the repo's CI rules: every `uses:` pinned to a full commit SHA, no `pull_request_target`, no
`workflow_run`, read-only top-level permissions, no secret or environment outside the `release` job, `set -eu` in every
`run:` step, and a PR's title or body never interpolated into a script. `tools/ci-suites.sh` must fail on a suite whose
exit is 0 but whose own pass line is missing or says a failure (a suite once shipped `1 failed` beside `EXIT=0`).
"""
import glob
import os
import re
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
WORKFLOWS = os.path.join(REPO, ".github", "workflows")
CI = os.path.join(WORKFLOWS, "ci.yml")
SUITES = os.path.join(REPO, "tools", "ci-suites.sh")


def read(path):
    with open(path) as fh:
        return fh.read().splitlines()


def workflow_files():
    # GitHub runs .yml and .yaml alike; test_only_yml_or_yaml_files_exist keeps anything else out of the folder
    return sorted(glob.glob(os.path.join(WORKFLOWS, "*.yml")) + glob.glob(os.path.join(WORKFLOWS, "*.yaml")))


# text an outsider controls: a PR's title, body or branch, a pushed commit's message
UNTRUSTED = (r"\$\{\{\s*github\.(event\.pull_request\.(title|body|head\.(ref|label))|head_ref|"
             r"event\.head_commit\.message|event\.commits)")


def strip_comment(value):
    return re.sub(r"\s+#.*$", "", value).strip()


def job_blocks(lines):
    """{job id: [lines]} for the top-level `jobs:` mapping (two-space-indented ids)."""
    jobs, current, in_jobs = {}, None, False
    for line in lines:
        if re.match(r"^jobs:\s*$", line):
            in_jobs, current = True, None
            continue
        if in_jobs and re.match(r"^\S", line):
            in_jobs, current = False, None
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if m:
                current = m.group(1)
                jobs[current] = []
            elif current is not None:
                jobs[current].append(line)
    return jobs


class WorkflowRuleTests(unittest.TestCase):
    def test_there_are_workflows(self):
        self.assertTrue(os.path.isfile(CI), "no .github/workflows/ci.yml")

    def test_every_uses_is_pinned_to_a_full_sha(self):
        seen = 0
        for path in workflow_files():
            for n, line in enumerate(read(path), 1):
                m = re.match(r"^\s*-?\s*uses:\s*(.+)$", line)
                if not m:
                    continue
                seen += 1
                self.assertRegex(strip_comment(m.group(1)), r"^[\w./-]+@[0-9a-f]{40}$",
                                 "%s:%d is not pinned to a 40-hex SHA" % (os.path.basename(path), n))
        self.assertGreater(seen, 0, "no `uses:` line found: the pin check ran over nothing")

    def test_triggers_are_pull_request_and_push_only(self):
        for path in workflow_files():
            lines = read(path)
            idx = [i for i, l in enumerate(lines) if re.match(r"^on:\s*$", l)]
            self.assertEqual(len(idx), 1, "%s needs one block-form `on:`" % path)
            keys = set()
            for l in lines[idx[0] + 1:]:
                if re.match(r"^\S", l):
                    break
                m = re.match(r"^  ([a-z_]+):", l)
                if m:
                    keys.add(m.group(1))
            self.assertTrue(keys, path)
            self.assertLessEqual(keys, {"pull_request", "push"}, path)

    def test_no_pull_request_target_and_no_workflow_run(self):
        for path in workflow_files():
            text = "\n".join(l for l in read(path) if not l.lstrip().startswith("#"))
            self.assertNotIn("pull_request_target", text, path)
            self.assertNotIn("workflow_run", text, path)

    def test_top_level_permissions_read_only(self):
        for path in workflow_files():
            lines = read(path)
            idx = [i for i, l in enumerate(lines) if re.match(r"^permissions:\s*$", l)]
            self.assertEqual(len(idx), 1, "%s needs one top-level `permissions:` block" % path)
            block = []
            for l in lines[idx[0] + 1:]:
                if re.match(r"^\S", l):
                    break
                if l.strip():
                    block.append(l.strip())
            self.assertEqual(block, ["contents: read"], path)

    def test_only_yml_or_yaml_files_exist(self):
        for name in os.listdir(WORKFLOWS):
            self.assertRegex(name, r"\.ya?ml$", "unexpected file in .github/workflows: " + name)

    def test_no_write_permission_anywhere(self):
        for path in workflow_files():
            for n, l in enumerate(read(path), 1):
                if l.lstrip().startswith("#"):
                    continue
                l = strip_comment(l)
                self.assertNotRegex(l, r"\bwrite(-all)?\b",
                                    "%s:%d grants write" % (path, n))

    def test_job_level_permissions_are_read_only(self):
        for path in workflow_files():
            for job, body in job_blocks(read(path)).items():
                for i, l in enumerate(body):
                    if re.match(r"^    permissions:\s*$", l):
                        block = []
                        for m in body[i + 1:]:
                            if re.match(r"^\s{0,4}\S", m):
                                break
                            block.append(m.strip())
                        self.assertEqual(block, ["contents: read"], "%s job %s" % (path, job))

    def test_every_checkout_drops_the_token(self):
        for path in workflow_files():
            lines = read(path)
            for i, l in enumerate(lines):
                if re.match(r"^\s*-?\s*uses:\s*actions/checkout@", l):
                    j = i + 1
                    while j < len(lines) and not re.match(r"^\s*-\s", lines[j]):
                        j += 1
                    window = "\n".join(lines[i + 1:j])
                    self.assertIn("persist-credentials: false", window, "%s:%d" % (path, i + 1))

    def test_ci_job_ids(self):
        jobs = job_blocks(read(CI))
        for job in ("unit-linux", "unit-macos", "leak", "acceptance"):
            self.assertIn(job, jobs)

    def test_secrets_and_environment_only_under_release(self):
        for path in workflow_files():
            lines = read(path)
            jobs = job_blocks(lines)
            release = set(id(l) for l in jobs.get("release", []))
            hits = 0
            for l in lines:
                if l.lstrip().startswith("#"):
                    continue
                if re.search(r"\bsecrets\.|^\s*environment:", l):
                    hits += 1
                    self.assertIn(id(l), release, "%s: secret/environment outside the release job: %s" % (path, l))
            if "release" in jobs:
                body = [l for l in jobs["release"] if re.match(r"^    if:", l)]
                self.assertEqual([strip_comment(l.split("if:", 1)[1]) for l in body],
                                 ["github.event_name == 'push' && github.ref == 'refs/heads/main'"], path)

    def test_run_steps_start_with_set_eu(self):
        runs = 0
        for path in workflow_files():
            lines = read(path)
            for i, l in enumerate(lines):
                m = re.match(r"^(\s*)-?\s*run:\s*(.*)$", l)
                if not m:
                    continue
                runs += 1
                first = m.group(2).strip()
                if first in ("|", ">", "|-", ">-"):
                    j = i + 1
                    while j < len(lines) and not lines[j].strip():
                        j += 1
                    first = lines[j].strip()
                self.assertTrue(first.startswith("set -eu"), "%s:%d run step does not start with `set -eu`" % (path, i + 1))
        self.assertGreater(runs, 0)

    def test_pr_text_never_interpolated_in_run(self):
        for path in workflow_files():
            lines = read(path)
            in_run_indent = None
            for n, l in enumerate(lines, 1):
                m = re.match(r"^(\s*)-?\s*run:", l)
                if m:
                    in_run_indent = len(m.group(1))
                    if re.search(UNTRUSTED, l):
                        self.fail("%s:%d interpolates PR text in run" % (path, n))
                    continue
                if in_run_indent is not None:
                    if l.strip() and (len(l) - len(l.lstrip())) <= in_run_indent:
                        in_run_indent = None
                    elif re.search(UNTRUSTED, l):
                        self.fail("%s:%d interpolates PR text in run" % (path, n))


class CiSuitesTests(unittest.TestCase):
    def run_suites(self, only, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
        env.update(CI_SUITES_ONLY=only, **extra)
        p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        return p.returncode, p.stdout

    def test_ci_suites_fails_on_a_failed_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 1 failed"')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_prints_the_log_of_a_failed_suite(self):
        rc, out = self.run_suites('fake|^ok$|echo PLANTED-REASON-LINE; exit 1')
        self.assertEqual(rc, 1, out)
        self.assertIn("PLANTED-REASON-LINE", out)

    def test_ci_suites_passes_a_good_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 0 failed"')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: fake ok")

    def test_ci_suites_fails_a_zero_count_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "0 checks, 0 failed"')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_fails_on_a_nonzero_exit_with_a_good_line(self):
        rc, out = self.run_suites('fake|^[1-9][0-9]* checks, 0 failed|echo "3 checks, 0 failed"; exit 1')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: fake FAIL")

    def test_ci_suites_skip_names_a_suite_and_runs_the_rest(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope', CI_SUITES_SKIP="b")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"suite: b skipped")

    def test_ci_suites_a_suite_that_reads_stdin_does_not_eat_the_list(self):
        rc, out = self.run_suites('a|^ok$|cat >/dev/null; echo ok\nb|^ok$|echo nope')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b FAIL")

    def test_ci_suites_default_set_runs_every_named_suite(self):
        with open(SUITES) as fh:
            text = fh.read()
        for name in ("unit", "lane", "prereqs", "leak-check-tests", "section-refs"):
            self.assertRegex(text, r"(\n|')%s\|" % name)

    def test_ci_suites_nested_run_does_not_clobber_the_outer_list(self):
        # the unit suite runs these tests while an outer ci-suites.sh holds CI_SUITES_LOGDIR: the log dir is shared
        with tempfile.TemporaryDirectory() as logs:
            env = dict(os.environ, CI_SUITES_LOGDIR=logs, CI_SUITES_ONLY='inner|^ok$|echo ok')
            subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            outer = ('outer1|^ok$|CI_SUITES_LOGDIR=%s CI_SUITES_ONLY="inner|^ok$|echo ok" sh %s >/dev/null; echo ok\n'
                     'outer2|^ok$|echo ok' % (logs, SUITES))
            env["CI_SUITES_ONLY"] = outer
            p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertRegex(p.stdout, r"suite: outer2 ok")

    def test_ci_suites_fails_when_the_suite_list_cannot_be_made(self):
        # a mktemp that fails (full or missing temp storage): the run must not pass over zero suites
        with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as shim:
            fake = os.path.join(shim, "mktemp")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\nexit 1\n")
            os.chmod(fake, 0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
            env.update(CI_SUITES_LOGDIR=logs, CI_SUITES_ONLY="a|^ok$|echo ok", PATH=shim + os.pathsep + os.environ["PATH"])
            p = subprocess.run(["sh", SUITES], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertNotIn("suite: a ok", p.stdout)

    def test_ci_suites_fails_when_no_suite_ran(self):
        rc, out = self.run_suites("")
        self.assertNotEqual(rc, 0, out)
        rc, out = self.run_suites("a|^ok$|echo ok", CI_SUITES_SKIP="a")
        self.assertNotEqual(rc, 0, out)

    def test_ci_suites_unit_checks_floor_ran_line_and_skip_count(self):
        unit = "unit|^OK( \\([a-z0-9=, ]+\\))?$|printf 'Ran 20 tests in 1s\\n\\nOK (skipped=2, expected failures=1)\\n'"
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="10", CI_EXPECT_UNIT_SKIPS="2")
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="10", CI_EXPECT_UNIT_SKIPS="0")
        self.assertEqual(rc, 1, out)
        self.assertIn("skipped 2 unit tests, expected 0", out)
        rc, out = self.run_suites(unit, CI_UNIT_FLOOR="21")
        self.assertEqual(rc, 1, out)
        self.assertIn("below the floor", out)
        rc, out = self.run_suites("unit|^OK$|echo OK")
        self.assertEqual(rc, 1, out)
        self.assertIn("no 'Ran <n> tests' line", out)

    def test_ci_suites_lane_skip_count(self):
        lane = "lane|^test_lane: [1-9][0-9]* checks, 0 failed, [0-9]+ skipped$|echo 'test_lane: 9 checks, 0 failed, 3 skipped'"
        rc, out = self.run_suites(lane, CI_EXPECT_LANE_SKIPS="3")
        self.assertEqual(rc, 0, out)
        rc, out = self.run_suites(lane, CI_EXPECT_LANE_SKIPS="2")
        self.assertEqual(rc, 1, out)
        self.assertIn("lane skipped 3 checks, expected 2", out)

    def test_ci_suites_require_py_mismatch_fails(self):
        rc, out = self.run_suites("a|^ok$|echo ok", CI_REQUIRE_PY="2.7")
        self.assertEqual(rc, 1, out)
        self.assertNotIn("suite: a ok", out)

    def test_ci_suites_one_bad_suite_fails_the_run(self):
        rc, out = self.run_suites('a|^ok$|echo ok\nb|^ok$|echo nope')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"suite: a ok")
        self.assertRegex(out, r"suite: b FAIL")


if __name__ == "__main__":
    unittest.main()
