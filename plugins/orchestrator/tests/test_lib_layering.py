"""`lib/` holds no argument parsing and no process exit, except each plugin's own args module (CLAUDE.md, Layering).

Every Python file under `plugins/<p>/lib/` is walked as an AST, so a comment, a docstring or a string never matches.
Outside the plugin's args module (declared in ARGS_MODULES, not globbed) a file fails on:

  1. importing `argparse`, `getopt` or `optparse`, or `from sys import argv`;
  2. a call to `sys.exit`, `os._exit`, a bare `exit(...)` or `quit(...)`, `raise SystemExit`, or `from sys import exit`;
  3. any read of `sys.argv`;
  4. a module-level `def main` (a command's entry point);
  5. hand parsing: a string constant shaped like an option (`-x`, `--name`), tested with `in` / `not in` against, or passed to `.index()`
     on, a parameter of the enclosing function (a parameter merely named `argv` is not the test);
  6. parsing through the plugin's own `Parser`: a `parse_args`, `parse_known_args`, `parse_intermixed_args`,
     `add_argument` or `add_subparsers` call, or any reference to `cliargs.Parser`, `paradev_cliargs.Parser` or the
     name `ArgumentParser`;
  7. a preset plugin's `lib/` importing the core's `orchlib` (plugins install separately).

Not caught: a parse spelled without a `-`-prefixed constant (`argv[0] == name`), a call through an alias of `sys`
(`s = sys; s.exit()`), an `exec` or `getattr` that builds one of these names at run time, and a module outside `lib/`.

EXCEPTIONS (keyed `file:function`, each with a reason) excuse a deliberate finding; a key that matches none fails.
"""
import ast
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_stdlib_only as stdlib_only  # module import, so unittest does not collect its classes twice

REPO = stdlib_only.REPO
CORE = "orchestrator"
# plugin -> its args module, relative to the plugin dir (nx has none: its one bin is a shell script)
ARGS_MODULES = {"orchestrator": "lib/orchlib/cliargs.py", "orchestrator-paradev": "lib/paradev_cliargs.py"}
EXCEPTIONS = {}
MIN_FILES = 40

PARSE_CALLS = frozenset(("parse_args", "parse_known_args", "parse_intermixed_args", "add_argument", "add_subparsers"))
ARG_MODULES = frozenset(("argparse", "getopt", "optparse"))


def _params(fn):
    a = fn.args
    return {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs} | {x.arg for x in (a.vararg, a.kwarg) if x}


def _is_name(node, name):
    return isinstance(node, ast.Name) and node.id == name


FLAG = re.compile(r"^--?[A-Za-z]")


def _dash_const(node):
    """A string constant shaped like an option (`-x`, `--name`), not a bare `-` or a negative number."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(FLAG.match(node.value))


def lib_problems(source, relpath, args_module=False):
    """[(function or "<module>", message)] for one file. `args_module` is True for the plugin's declared args module."""
    tree = ast.parse(source)
    parts = relpath.split("/")
    plugin = parts[1] if len(parts) > 1 and parts[0] == "plugins" else ""
    found = []

    def hit(scope, text):
        found.append((scope, text))

    class Walk(ast.NodeVisitor):
        def __init__(self):
            self.scope = ["<module>"]
            self.params = [set()]

        def visit_FunctionDef(self, node):
            self.scope.append(node.name)
            self.params.append(_params(node))
            self.generic_visit(node)
            self.params.pop()
            self.scope.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def here(self):
            return self.scope[-1]

        def visit_Import(self, node):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in ARG_MODULES and not args_module:
                    hit(self.here(), "imports %s" % top)
                if top == "orchlib" and plugin and plugin != CORE:
                    hit(self.here(), "a preset's lib imports orchlib")

        def visit_ImportFrom(self, node):
            top = (node.module or "").split(".")[0]
            names = {a.name for a in node.names}
            if top in ARG_MODULES and not args_module:
                hit(self.here(), "imports from %s" % top)
            if node.module == "sys" and not args_module and names & {"argv", "exit"}:
                hit(self.here(), "from sys import %s" % ", ".join(sorted(names & {"argv", "exit"})))
            if (top == "orchlib" or (node.module is None and "orchlib" in names)) and plugin and plugin != CORE:
                hit(self.here(), "a preset's lib imports orchlib")
            self.generic_visit(node)

        def visit_Attribute(self, node):
            if not args_module:
                if _is_name(node.value, "sys") and node.attr == "argv":
                    hit(self.here(), "reads sys.argv")
                if node.attr == "Parser" and isinstance(node.value, ast.Name) and node.value.id in (
                        "cliargs", "paradev_cliargs"):
                    hit(self.here(), "uses %s.Parser" % node.value.id)
            self.generic_visit(node)

        def visit_Name(self, node):
            if node.id == "ArgumentParser" and not args_module:
                hit(self.here(), "names ArgumentParser")

        def visit_Raise(self, node):
            exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if not args_module and _is_name(exc, "SystemExit"):
                hit(self.here(), "raises SystemExit")
            self.generic_visit(node)

        def visit_Call(self, node):
            f = node.func
            if not args_module:
                if isinstance(f, ast.Attribute) and _is_name(f.value, "sys") and f.attr == "exit":
                    hit(self.here(), "calls sys.exit")
                elif isinstance(f, ast.Attribute) and _is_name(f.value, "os") and f.attr == "_exit":
                    hit(self.here(), "calls os._exit")
                elif isinstance(f, ast.Name) and f.id in ("exit", "quit"):
                    hit(self.here(), "calls %s" % f.id)
                if isinstance(f, ast.Attribute) and f.attr in PARSE_CALLS:
                    hit(self.here(), "calls .%s" % f.attr)
                if (isinstance(f, ast.Attribute) and f.attr == "index" and self.arg_name(f.value)
                        and node.args and _dash_const(node.args[0])):
                    hit(self.here(), "hand-parses a parameter with .index(%r)" % node.args[0].value)
            self.generic_visit(node)

        def arg_name(self, node):
            return node.id if isinstance(node, ast.Name) and node.id in self.params[-1] else None

        def visit_Compare(self, node):
            if not args_module and _dash_const(node.left) and any(
                    isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
                for comp in node.comparators:
                    if self.arg_name(comp):
                        hit(self.here(), "hand-parses a parameter: %r in %s" % (node.left.value, comp.id))
            self.generic_visit(node)

    walker = Walk()
    walker.visit(tree)
    if not args_module:
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main":
                found.append(("main", "a module-level def main"))
    return found


def lib_files(root):
    """Relative paths of every Python file under `plugins/<p>/lib/`."""
    out = []
    for rel in stdlib_only.list_files(root):
        parts = rel.split("/")
        if len(parts) > 3 and parts[0] == "plugins" and parts[2] == "lib":
            out.append(rel)
    return out


def list_problems(root, files, declared):
    """The args-module list rules: a declared path exists, every `*cliargs.py` under a lib is declared."""
    out = []
    want = {"plugins/%s/%s" % (p, rel) for p, rel in declared.items()}
    for path in sorted(want):
        if not os.path.exists(os.path.join(root, path)):
            out.append("ARGS_MODULES names no file: %s" % path)
    for rel in files:
        if rel.endswith("cliargs.py") and rel not in want:
            out.append("an args module that ARGS_MODULES does not declare: %s" % rel)
    return out


def problems(root, files, declared=ARGS_MODULES, exceptions=EXCEPTIONS, allow=True):
    declared_paths = {"plugins/%s/%s" % (p, rel) for p, rel in declared.items()} if allow else set()
    out, keys = [], set()
    for rel in files:
        with open(os.path.join(root, rel), "rb") as fh:
            found = lib_problems(fh.read().decode("utf-8"), rel, rel in declared_paths)
        for scope, text in found:
            key = "%s:%s" % (rel, scope)
            keys.add(key)
            if key not in exceptions:
                out.append("%s:%s: %s" % (rel, scope, text))
    out += ["EXCEPTIONS names no finding: %s" % k for k in sorted(exceptions) if k not in keys]
    return out


class RealTreeTests(unittest.TestCase):
    def test_lib_holds_no_argument_parsing_or_exit_outside_the_args_modules(self):
        files = lib_files(REPO)
        self.assertGreaterEqual(len(files), MIN_FILES, "the scan reached too few files: a path filter is wrong")
        self.assertEqual([], problems(REPO, files))
        self.assertEqual([], list_problems(REPO, files, ARGS_MODULES))

    def test_with_the_allowance_off_each_args_module_is_reported(self):
        files = lib_files(REPO)
        hit = {p.split(":")[0] for p in problems(REPO, files, allow=False)}
        for plugin, rel in ARGS_MODULES.items():
            self.assertIn("plugins/%s/%s" % (plugin, rel), hit)


def run(src, path="plugins/orchestrator/lib/orchlib/x.py", args_module=False):
    return lib_problems(src, path, args_module)


class PlantedTests(unittest.TestCase):
    def test_each_planted_violation_is_reported_once(self):
        cases = {
            "import argparse": "import argparse\n",
            "import getopt": "import getopt\n",
            "import optparse": "import optparse\n",
            "from sys import argv": "from sys import argv\n",
            "sys.exit": "import sys\n\n\ndef f():\n    sys.exit(1)\n",
            "raise SystemExit": "def f():\n    raise SystemExit(2)\n",
            "os._exit": "import os\n\n\ndef f():\n    os._exit(0)\n",
            "from sys import exit": "from sys import exit\n",
            "sys.argv": "import sys\n\n\ndef f():\n    return sys.argv[1:]\n",
            "Parser": "def f():\n    return cliargs.Parser(prog='x')\n",
            "parse_args": "def f(p, argv):\n    return p.parse_args(argv)\n",
            "add_argument": "def f(p):\n    p.add_argument('--n')\n",
            "add_subparsers": "def f(ap):\n    ap.add_subparsers()\n",
            "def main": "def main(argv):\n    return 0\n",
            "parameter tested": "def f(args):\n    return '--flag' in args\n",
            "parameter index": "def f(args):\n    return args.index('--flag')\n",
            "bare exit": "def f():\n    exit(1)\n",
        }
        for name, src in cases.items():
            with self.subTest(name):
                found = run(src)
                self.assertEqual(1, len(found), found)

    def test_a_preset_lib_importing_orchlib_is_reported(self):
        path = "plugins/orchestrator-paradev/lib/x.py"
        self.assertEqual(1, len(run("from orchlib import x\n", path)))
        self.assertEqual(1, len(run("import orchlib.x\n", path)))

    def test_controls_are_no_finding(self):
        cases = {
            "argparse at the args path": ("import argparse\n", "plugins/orchestrator/lib/orchlib/cliargs.py", True),
            "self.exit": ("class P:\n    def error(self, m):\n        self.exit(2, m)\n", None, False),
            "the string sys.exit": ("X = 'sys.exit'\n", None, False),
            "orchlib from the core": ("from orchlib import x\n", "plugins/orchestrator/lib/orchlib/y.py", False),
            "a method main": ("class A:\n    def main(self):\n        return 0\n", None, False),
            "hook_sync_main": ("def hook_sync_main(raw, env):\n    return 0\n", None, False),
            "a local tested": ("def f(text):\n    line = text.strip()\n    return '--flag' in line\n", None, False),
            "a caught SystemExit": ("def f(g):\n    try:\n        g()\n    except SystemExit:\n        pass\n",
                                    None, False),
            "a bare dash tested against a parameter": ("def f(name):\n    return '-' in name\n", None, False),
            "a parameter tested against a tuple": ("def f(a):\n    return a in ('-x', '-y')\n", None, False),
        }
        for name, (src, path, allow) in cases.items():
            with self.subTest(name):
                self.assertEqual([], run(src, path or "plugins/orchestrator/lib/orchlib/x.py", allow))

    def test_the_args_list_rules(self):
        import shutil
        import tempfile
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "plugins", "p", "lib"))
        open(os.path.join(root, "plugins", "p", "lib", "a_cliargs.py"), "w").close()
        files = ["plugins/p/lib/a_cliargs.py"]
        undeclared = list_problems(root, files, {})
        self.assertEqual(1, len(undeclared), undeclared)
        self.assertEqual([], list_problems(root, files, {"p": "lib/a_cliargs.py"}))
        missing = list_problems(root, files, {"p": "lib/a_cliargs.py", "q": "lib/zz.py"})
        self.assertEqual(1, len(missing), missing)
        self.assertIn("names no file", missing[0])

    def test_a_stale_exception_fails(self):
        import shutil
        import tempfile
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "plugins", "p", "lib"))
        with open(os.path.join(root, "plugins", "p", "lib", "a.py"), "w") as fh:
            fh.write("def f():\n    pass\n")
        stale = problems(root, ["plugins/p/lib/a.py"], {}, {"plugins/p/lib/a.py:f": "gone"})
        self.assertEqual(1, len(stale), stale)
        self.assertIn("names no finding", stale[0])
        with open(os.path.join(root, "plugins", "p", "lib", "a.py"), "w") as fh:
            fh.write("import sys\n\n\ndef f():\n    sys.exit(1)\n")
        self.assertEqual([], problems(root, ["plugins/p/lib/a.py"], {}, {"plugins/p/lib/a.py:f": "deliberate"}))


if __name__ == "__main__":
    unittest.main()
