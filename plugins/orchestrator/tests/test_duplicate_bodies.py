"""No two functions in one plugin share an exact body (the Reuse rule in CLAUDE.md, for the case a tool can see).

The scan is every module-level function and every method (one level into a class, classes nested at any depth) in the
Python files under `plugins/<p>/{lib,bin,hooks}`. The key is the node type, the decorators, the argument list and the
body with its leading docstring dropped, each as an `ast.dump`, so names inside the body, comments and docstrings are
all part of the comparison only where they are code: a copy that differs in one name is not a copy here. Groups are
formed per plugin, because a copy across two plugins is allowed (plugins install separately). A group fails when its
body has at least MIN_NODES AST nodes, counted as `ast.walk` yields them, so every `Load` and `Store` context node
counts: a reader counting statements gets a smaller number than the one this test uses.

Not caught: a renamed parameter or variable, a reordered statement, a near copy, a copy across plugins, a function under
MIN_NODES, a nested def (a closure over different free variables cannot be merged), a dunder method (a second exception
class with `self.code = code` is not a copy to merge), code outside a function, and a function defined under a module-level `if`, `try` or `with`.

A group that is deliberate goes in EXCEPTIONS, keyed by the sorted `file:function` names, with the reason. A key that
matches no group fails, so an entry cannot outlive the copy it excused.
"""
import ast
import hashlib
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_stdlib_only as stdlib_only  # module import, so unittest does not collect its classes twice

REPO = stdlib_only.REPO
MIN_NODES = 12
# One-call delegations stay under the threshold: a 3-argument call is 10 nodes. A one-expression body such as
# `return datetime.datetime.now(datetime.timezone.utc)` is 14, so repeated in one plugin it is a group.
# Loose on purpose: merging copies, as this guard demands, lowers the count, and a path filter that empties the set
# must fail rather than pass on nothing.
MIN_FILES = 60
MIN_UNITS = 800
SCANNED = ("lib", "bin", "hooks")

# "file:function,file:function" (sorted) -> the reason this group stays. Empty: no deliberate copy exists.
EXCEPTIONS = {}


def units(tree):
    """Functions directly in a module body or a class body; never a def inside a def."""
    stack = [tree]
    while stack:
        node = stack.pop()
        for child in node.body:
            if isinstance(child, ast.ClassDef):
                stack.append(child)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield child


def body_key(fn):
    """(digest, node count) of the function without its docstring, or (None, 0) for a docstring-only body."""
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    if not body:
        return None, 0
    text = type(fn).__name__ + "|" + "".join(ast.dump(d) for d in fn.decorator_list) + "|" + ast.dump(fn.args) + "|" \
        + "".join(ast.dump(s) for s in body)
    return hashlib.sha1(text.encode("utf-8")).hexdigest(), sum(1 for s in body for _ in ast.walk(s))


def plugin_of(rel):
    parts = rel.split("/")
    if len(parts) > 3 and parts[0] == "plugins" and parts[2] in SCANNED:
        return parts[1]
    return None


def scan(sources):
    """[(plugin, digest, nodes, relpath, line, name)] for each unit of {relpath: source text}."""
    out = []
    for rel, text in sorted(sources.items()):
        plugin = plugin_of(rel)
        if plugin is None:
            continue
        for fn in units(ast.parse(text)):
            if fn.name.startswith("__") and fn.name.endswith("__"):
                continue
            digest, nodes = body_key(fn)
            if digest:
                out.append((plugin, digest, nodes, rel, fn.lineno, fn.name))
    return out


def groups(found, min_nodes=MIN_NODES):
    """Groups of two or more units of one plugin with one key, whose body has at least `min_nodes` nodes."""
    by_key = {}
    for unit in found:
        by_key.setdefault((unit[0], unit[1]), []).append(unit)
    return [v for v in by_key.values() if len(v) > 1 and v[0][2] >= min_nodes]


def group_key(group):
    return ",".join(sorted("%s:%s" % (u[3], u[5]) for u in group))


def problems(sources, exceptions=EXCEPTIONS):
    found = groups(scan(sources))
    keys = {group_key(g): g for g in found}
    out = ["a copy of %d nodes: %s (merge it, or list it in EXCEPTIONS with a reason)"
           % (g[0][2], ", ".join("%s:%d %s" % (u[3], u[4], u[5]) for u in g))
           for k, g in sorted(keys.items()) if k not in exceptions]
    out += ["EXCEPTIONS names no group: %s" % k for k in sorted(exceptions) if k not in keys]
    return out


def repo_sources(root):
    files = [f for f in stdlib_only.list_files(root) if plugin_of(f)]
    sources = {}
    for rel in files:
        with open(os.path.join(root, rel), "rb") as fh:
            sources[rel] = fh.read().decode("utf-8")
    return sources


THREE = "    a = x + 1\n    b = a * 2\n    return b\n"


def lib(plugin, name):
    return "plugins/%s/lib/%s.py" % (plugin, name)


class RealTreeTests(unittest.TestCase):
    def test_no_exact_copy_inside_one_plugin(self):
        sources = repo_sources(REPO)
        found = scan(sources)
        self.assertGreaterEqual(len(sources), MIN_FILES, "the scan reached too few files: a path filter is wrong")
        self.assertGreaterEqual(len(found), MIN_UNITS, "the scan reached too few functions")
        self.assertEqual([], problems(sources))


class PlantedTests(unittest.TestCase):
    def test_same_body_under_two_names_and_docstrings_is_one_group(self):
        src = {lib("p", "a"): 'def one(x):\n    "first"\n' + THREE,
               lib("p", "b"): 'def two(x):\n    "second"\n' + THREE}
        found = problems(src)
        self.assertEqual(1, len(found), found)
        self.assertIn("a.py:1 one", found[0])
        self.assertIn("b.py:1 two", found[0])

    def test_a_method_copy_is_a_group(self):
        src = {lib("p", "a"): "class A:\n    def m(self, x):\n" + THREE.replace("    ", "        ", 3),
               lib("p", "b"): "def n(self, x):\n" + THREE}
        self.assertEqual(1, len(problems(src)))

    def test_threshold_boundary(self):
        # 14 nodes: a one-expression body is a group; 10 nodes (a 3-argument delegation) is none
        big = "def f():\n    return datetime.datetime.now(datetime.timezone.utc)\n"
        small = "def f(a, b, c):\n    return g(a, b, c)\n"
        self.assertEqual(14, body_key(ast.parse(big).body[0])[1])
        self.assertEqual(10, body_key(ast.parse(small).body[0])[1])
        self.assertEqual(1, len(problems({lib("p", "a"): big, lib("p", "b"): big})))
        self.assertEqual([], problems({lib("p", "a"): small, lib("p", "b"): small}))

    def test_exceptions_excuse_a_group_and_a_stale_key_fails(self):
        src = {lib("p", "a"): "def one(x):\n" + THREE, lib("p", "b"): "def two(x):\n" + THREE}
        key = "plugins/p/lib/a.py:one,plugins/p/lib/b.py:two"
        self.assertEqual([], problems(src, {key: "deliberate"}))
        stale = problems({lib("p", "a"): "def one(x):\n" + THREE}, {key: "deliberate"})
        self.assertEqual(1, len(stale), stale)
        self.assertIn("names no group", stale[0])

    def test_controls_are_no_group(self):
        cases = {
            "the same body in two plugins": {lib("p", "a"): "def one(x):\n" + THREE, lib("q", "a"): "def one(x):\n" + THREE},
            "a dunder pair": {lib("p", "a"): "class A:\n    def __init__(self):\n        self.a = 1\n        self.b = 2\n"
                                              "        self.c = 3\n        self.d = 4\n",
                              lib("p", "b"): "class B:\n    def __init__(self):\n        self.a = 1\n        self.b = 2\n"
                                              "        self.c = 3\n        self.d = 4\n"},
            "decorated against plain": {lib("p", "a"): "@deco\ndef f(x):\n" + THREE,
                                        lib("p", "b"): "def f(x):\n" + THREE},
            "two nested closures": {lib("p", "a"): "def outer():\n    def inner(x):\n" + THREE.replace("    ", "        ", 3)
                                                   + "    return inner\n",
                                    lib("p", "b"): "def other():\n    def inner(x):\n" + THREE.replace("    ", "        ", 3)
                                                   + "    return inner, 2\n"},
            "async against sync": {lib("p", "a"): "async def f(x):\n" + THREE, lib("p", "b"): "def f(x):\n" + THREE},
            "a path outside lib, bin and hooks": {"plugins/p/tests/a.py": "def one(x):\n" + THREE,
                                                  "plugins/p/tests/b.py": "def two(x):\n" + THREE},
        }
        for name, src in cases.items():
            with self.subTest(name):
                self.assertEqual([], problems(src))

    def test_a_docstring_only_body_is_no_unit(self):
        src = {lib("p", "a"): 'def one():\n    "doc"\n', lib("p", "b"): 'def two():\n    "doc"\n'}
        self.assertEqual([], scan(src))


if __name__ == "__main__":
    unittest.main()
