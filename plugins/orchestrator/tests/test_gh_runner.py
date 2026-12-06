"""The core plugin starts `gh` in one place, `lib/orchlib/ghrun.py`; this test fails on any other place that names `gh` as
a program. The scan is a guard, not a proof: it reads source text, so a name built at run time (`"g" + "h"`) and a file git
does not track are not seen, and the preset plugins are not scanned.

Python files (AST walk, outside `ghrun.py`):
  gh-const    a string constant exactly `gh`, or one whose last path segment is `gh` / `gh.exe`. It catches a name held in a
              variable, an env default, a `which` lookup, a wrapper argv (`env`, `sh -c`) and a spawn call. The one
              allowance is a display row, `line(status, "gh", hint)`, in `lib/orchlib/prereqs.py`.
  gh-cmdline  a longer command string that holds `gh`, as a literal part (constant, f-string piece, side of `%` or `+`) of
              a call that starts a process (a name in PROC_NAMES, `exec*`, `spawn*`, `posix_spawn*`, `shell=True`, or a
              `-c` argument). A constant gh-const already reports is not reported twice. A message that mentions `gh`
              inside a process call (`run(["git", "commit", "-m", "use gh here"])`) is a hit: route it or reword it.
Shell files and `hooks.json`: a command-position `gh`, an assignment of `gh`, a `command -v gh` style lookup, or either
inside a `-c` string. A message that only mentions the tool (`echo "needs gh installed"`) is not a hit.

Not caught: a command held in a variable and run later (`cmd = "gh pr list"; os.system(cmd)`), a bytes literal, a shell
wrapper with options (`env -i gh x`, `nice gh x`, `timeout 5 gh x`), a quoted message holding `; gh`, a callee outside
PROC_NAMES that takes a command string.
"""
import ast
import contextlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_stdlib_only as stdlib_only  # module import, so unittest does not collect its classes twice

REPO = stdlib_only.REPO
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
from orchlib import ghrun, prereqs  # the lib path is inserted just above
CORE = "plugins/orchestrator/"
RUNNER = "plugins/orchestrator/lib/orchlib/ghrun.py"
# The file whose display rows `line(status, "gh", hint)` name the tool, not a program to start.
LINE_ROW_FILES = ("plugins/orchestrator/lib/orchlib/prereqs.py",)


PROC_NAMES = frozenset(("run", "call", "check_call", "check_output", "Popen", "system", "popen", "getoutput",
                        "getstatusoutput", "runner", "run_gh"))
PROC_PREFIXES = ("exec", "spawn", "posix_spawn")
GH_PATH = re.compile(r"^(.*/)?gh(\.exe)?$")
CMD_GH = re.compile(r"(^|[\s;&|(`'\"/])gh(\s|$|[;&|)'\"])")
DASH_C = re.compile(r"-\w*c")

_END = r"(\s|$|[;&|)])"
SH_MAIN = re.compile(r"(^|[;&|(`{!]|\$\(|\b(if|while|until|then|do|else|elif|exec|command|env|xargs|time|eval|sudo|nohup)\b)"
                     r"\s*(\w+=\S*\s+)*\\?[\"']?([\w.~/-]*/)?gh[\"']?" + _END)
SH_ASSIGN = re.compile(r"=\s*[\"']?gh[\"']?" + _END)
SH_LOOKUP = re.compile(r"\b(command\s+-v|which|type|hash)\s+[\"']?gh[\"']?" + _END)
SH_DASH_C = re.compile(r"(^|\s)-\w*c\s+([\"'])(.*?)\2")


def _callee(node):
    func = node.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _is_str(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _starts_process(call):
    name = _callee(call)
    if name in PROC_NAMES or name.startswith(PROC_PREFIXES):
        return True
    if any(kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in call.keywords):
        return True
    parts = list(call.args) + [kw.value for kw in call.keywords]
    return any(_is_str(n) and DASH_C.fullmatch(n.value) for part in parts for n in ast.walk(part))


def spawn_sites(source, allow_line_rows=False):
    """The sorted `(line, rule)` pairs of `source` that name `gh` as a program (module docstring)."""
    tree = ast.parse(source)
    shown = set()  # constants that are a display name in a `line(...)` row
    if allow_line_rows:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _callee(node) == "line":
                shown.update(id(a) for a in node.args if _is_str(a))
    sites = set()
    for node in ast.walk(tree):
        if _is_str(node) and GH_PATH.match(node.value) and id(node) not in shown:
            sites.add((node.lineno, "gh-const"))
        if isinstance(node, ast.Call) and _starts_process(node):
            for part in list(node.args) + [kw.value for kw in node.keywords]:
                for sub in ast.walk(part):
                    if _is_str(sub) and not GH_PATH.match(sub.value) and CMD_GH.search(sub.value):
                        sites.add((sub.lineno, "gh-cmdline"))
    return sorted(sites)


def command_hit(text):
    """True when one shell command line, or a `-c` string inside it, runs or looks up `gh`."""
    if SH_MAIN.search(text) or SH_ASSIGN.search(text) or SH_LOOKUP.search(text):
        return True
    return any(command_hit(m.group(3)) for m in SH_DASH_C.finditer(text))


def shell_sites(text):
    """The `(line, "shell")` pairs of a shell script: non-comment lines that run or look up `gh`."""
    return [(n, "shell") for n, line in enumerate(text.splitlines(), 1)
            if not line.lstrip().startswith("#") and command_hit(line)]


def hooks_sites(text):
    """The `(0, "hooks")` pairs of a hooks.json: a `command` or an `args` string that runs `gh`."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("command", "args"):
                    for s in [value] if isinstance(value, str) else value if isinstance(value, list) else []:
                        if isinstance(s, str) and command_hit(s):
                            found.append((0, "hooks"))
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(json.loads(text))
    return found


def core_files():
    """(python paths, shell paths, hooks.json paths) of the core, tests excluded, as repo-relative paths."""
    python = [p for p in stdlib_only.list_files(REPO) if p.startswith(CORE) and not p.startswith(CORE + "tests/")]
    tracked = subprocess.run(["git", "-C", REPO, "ls-files", "-z", "--", CORE], stdout=subprocess.PIPE, check=True)
    shell, hooks = [], []
    for rel in tracked.stdout.decode("utf-8").split("\0"):
        if not rel or rel.startswith(CORE + "tests/") or rel in python or not os.path.isfile(os.path.join(REPO, rel)):
            continue
        if os.path.basename(rel) == "hooks.json":
            hooks.append(rel)
            continue
        with open(os.path.join(REPO, rel), "rb") as fh:
            first = fh.readline(200).decode("utf-8", "replace")
        if rel.endswith(".sh") or re.match(r"#!.*\b(ba|z|da|k)?sh\b", first):
            shell.append(rel)
    return sorted(python), sorted(shell), sorted(hooks)


def sites_outside_runner():
    python, shell, hooks = core_files()
    found = set()

    def read(rel):
        with open(os.path.join(REPO, rel), encoding="utf-8") as fh:
            return fh.read()

    for rel in python:
        if rel != RUNNER:
            found.update((rel, rule) for _, rule in spawn_sites(read(rel), rel in LINE_ROW_FILES))
    for rel in shell:
        found.update((rel, rule) for _, rule in shell_sites(read(rel)))
    for rel in hooks:
        found.update((rel, rule) for _, rule in hooks_sites(read(rel)))
    return found


PLANTED_PYTHON = [
    'GH = "gh"\nrunner([GH, "pr"])',
    'tool = os.environ.get("ORCH_GH", "gh")',
    'runner(["env", "GH_PAGER=", "gh", "pr"])',
    'runner(["/usr/bin/env", "gh", "pr"])',
    'subprocess.run(["sh", "-c", "gh pr view 1"])',
    'subprocess.run("gh pr view %d" % n, shell=True)',
    'subprocess.run(f"gh pr view {n}", shell=True)',
    'os.system("GH_TOKEN=x gh api user")',
    'os.system("cd d && gh pr list")',
    'os.system("gh pr list")',
    'for tool in ("git", "gh"):\n    shutil.which(tool)',
    'shutil.which(cmd="gh")',
    'argv.insert(0, "gh")',
    'os.path.join(d, "gh")',
    'os.posix_spawnp("gh", a, e)',
    'cmd = "gh"\nsubprocess.Popen(cmd)',
    'subprocess.run(["gh", "pr", "view", "1"])',
    'runner(("gh", "api", "x"))',
    'os.execvp("gh", ["gh", "auth"])',
    'proc = runner(["gh", "pr", "view", str(number), "--repo", repo], **_pipe(30))',  # a runner call with a literal gh argv
    'gh = shutil.which("gh", path=env.get("PATH"))',  # a PATH lookup of gh
    'x = "/usr/local/bin/gh"',
]
CLEAN_PYTHON = [
    '"""Run `gh pr view`."""',
    'x = "gh failed"',
    'x = ["git", "ghq"]',
    'run(["ghq", "list"])',
]
LINE_ROWS = ['line("ok", "gh", "authenticated")', 'line("missing", "gh", "run: gh auth login")']
PLANTED_SHELL = ["gh pr view 1", "x=$(gh api y)", "a && gh auth status", 'GH=gh; "$GH" pr view 1', '"gh" pr view 1',
                 "\\gh pr view", "sh -c 'gh pr view'", 'bash -lc "gh pr view"', "if gh auth status; then",
                 "GH_TOKEN=x gh api user", "command -v gh", "while ! gh pr checks; do"]
CLEAN_SHELL = ["# gh pr view", "echo high", "orch-gh-x", 'echo "needs gh installed"', 'echo "run: gh auth login"',
               "case $t in gh) ;; esac"]


class SpawnSiteScanner(unittest.TestCase):
    def test_every_planted_python_shape_is_a_site(self):
        for src in PLANTED_PYTHON:
            with self.subTest(src=src):
                self.assertTrue(spawn_sites(src), "not caught: %s" % src)

    def test_clean_python_is_not_a_site(self):
        for src in CLEAN_PYTHON:
            with self.subTest(src=src):
                self.assertEqual(spawn_sites(src), [])

    def test_a_display_row_is_clean_only_where_allowed(self):
        for src in LINE_ROWS:
            with self.subTest(src=src):
                self.assertEqual(spawn_sites(src, allow_line_rows=True), [])
                self.assertTrue(spawn_sites(src), "a line() row elsewhere must be a site")

    def test_a_constant_is_reported_once(self):
        # runner([...]) is a process call and holds the constant "gh": one pair, not a second gh-cmdline pair
        self.assertEqual([rule for _, rule in spawn_sites('runner(["gh", "pr", "view"])')], ["gh-const"])

    def test_a_command_string_is_gh_cmdline(self):
        self.assertEqual([rule for _, rule in spawn_sites('os.system("cd d && gh pr list")')], ["gh-cmdline"])

    def test_every_planted_shell_line_is_a_site(self):
        for line in PLANTED_SHELL:
            with self.subTest(line=line):
                self.assertTrue(shell_sites(line), "not caught: %s" % line)

    def test_clean_shell_is_not_a_site(self):
        for line in CLEAN_SHELL:
            with self.subTest(line=line):
                self.assertEqual(shell_sites(line), [])

    def test_hooks_json(self):
        for planted in ('{"hooks": [{"command": "gh pr list"}]}',
                        '{"hooks": [{"command": "sh", "args": ["-c", "gh pr list"]}]}'):
            self.assertTrue(hooks_sites(planted), planted)
        self.assertEqual(hooks_sites('{"hooks": [{"command": "python3", "args": ["x.py"]}]}'), [])


def _gh_on_path(mode):
    """A temp PATH folder holding a `gh` file of `mode` (None: no file); the folder, its path and the cleanup."""
    tmp = tempfile.TemporaryDirectory()
    if mode is not None:
        path = os.path.join(tmp.name, "gh")
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(path, mode)
    return tmp


class WhichGh(unittest.TestCase):
    def test_an_executable_gh_on_the_path_is_found(self):
        with _gh_on_path(0o755) as tmp:
            self.assertEqual(ghrun.which_gh({"PATH": tmp}), os.path.join(tmp, "gh"))

    def test_no_gh_is_none(self):
        with _gh_on_path(None) as tmp:
            self.assertIsNone(ghrun.which_gh({"PATH": tmp}))

    def test_a_non_executable_gh_is_none(self):
        with _gh_on_path(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH) as tmp:
            self.assertIsNone(ghrun.which_gh({"PATH": tmp}))


class CheckGh(unittest.TestCase):
    def check(self, which, runner):
        out = io.StringIO()
        with mock.patch.object(ghrun, "which_gh", return_value=which), contextlib.redirect_stdout(out):
            prereqs.check_gh({"PATH": "/x"}, runner)
        return out.getvalue().strip()

    def test_the_probe_is_started_through_the_runner(self):
        calls = []

        def runner(argv, **kw):
            calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, "", "")

        self.assertEqual(self.check("/x/gh", runner), "ok gh authenticated")
        (argv, kw), = calls
        self.assertEqual(argv, ["gh", "auth", "status"])
        self.assertEqual(kw["timeout"], prereqs.TIMEOUT)
        self.assertEqual(kw["env"]["GH_PROMPT_DISABLED"], "1")
        self.assertIs(kw["stdin"], subprocess.DEVNULL)

    def test_a_failed_probe_is_not_authenticated(self):
        self.assertEqual(self.check("/x/gh", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "")),
                         "missing gh not authenticated; run: gh auth login")

    def test_a_timeout_is_reported_as_one(self):
        def runner(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 1)

        self.assertIn("timed out or could not be run", self.check("/x/gh", runner))

    def test_no_gh_never_starts_a_probe(self):
        def runner(argv, **kw):
            raise AssertionError("started %r" % (argv,))

        self.assertIn("install the GitHub CLI", self.check(None, runner))


class CoreTree(unittest.TestCase):
    def test_file_sets_hold_their_controls(self):
        python, shell, hooks = core_files()
        for rel in ("plugins/orchestrator/lib/orchlib/checkin.py", "plugins/orchestrator/bin/orch-prereqs",
                    "plugins/orchestrator/hooks/session_state.py", "plugins/orchestrator/lib/orchlib/prereqs.py", RUNNER):
            self.assertIn(rel, python)
        self.assertIn("plugins/orchestrator/bin/orch-lane", shell)
        self.assertTrue(hooks)

    def test_the_scanner_sees_the_runner(self):
        with open(os.path.join(REPO, RUNNER), encoding="utf-8") as fh:
            self.assertTrue(spawn_sites(fh.read()))

    def test_only_the_runner_starts_gh(self):
        found = sites_outside_runner()
        self.assertEqual(found, set(), "start gh through orchlib.ghrun: %s" % sorted("%s %s" % pair for pair in found))


if __name__ == "__main__":
    unittest.main()
