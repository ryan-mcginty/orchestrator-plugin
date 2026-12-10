"""Every Python file the repo ships (plugin code, hooks, extensionless bin scripts, tools) parses as Python 3.9 and imports
only the 3.9 standard library or a module of this repo. The file set comes from `tools/pyfiles.py`, the one owner of that
rule (`tools/lint.sh` calls it too); this test holds no copy of it.

Not caught here: 3.9 runtime behaviour (a call that only exists on 3.10+). The unit suite under `CI_REQUIRE_PY=3.9` is
what catches that."""
import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
PYFILES = os.path.join(REPO, "tools", "pyfiles.py")
# A tracked extensionless script with a python shebang: the file set must hold it (a `*.py`-only walk would not).
KNOWN_BIN_SCRIPT = "plugins/orchestrator/bin/orch-boot"

# The top-level module names of the Python 3.9 standard library. Never read from the running interpreter: a 3.12 would
# say `tomllib` exists and a 3.11+ freezes `os`, and the answer must be the same on every interpreter and platform.
# Generated once with: python3.12 -c "import sys; print(sorted(sys.stdlib_module_names))", then minus the names added
# after 3.9 (tomllib, _pydatetime, _pylong, _sha2, _tokenize, _typing, _wmi), plus the names removed from the standard
# library since 3.9 (distutils, asynchat, asyncore, imp, smtpd, binhex, formatter, parser, symbol), and cross-checked
# against 3.9.6: set(sys.builtin_module_names) | {m.name for m in pkgutil.iter_modules([stdlib, stdlib/lib-dynload])}
# (the differences left are 3.9 private test and platform modules nobody imports).
STDLIB_39 = frozenset("""
__future__ __main__ _abc _aix_support _ast _asyncio _bisect _blake2 _bz2 _codecs _codecs_cn _codecs_hk _codecs_iso2022
_codecs_jp _codecs_kr _codecs_tw _collections _collections_abc _compat_pickle _compression _contextvars _crypt _csv
_ctypes _curses _curses_panel _datetime _dbm _decimal _elementtree _frozen_importlib _frozen_importlib_external
_functools _gdbm _hashlib _heapq _imp _io _json _locale _lsprof _lzma _markupbase _md5 _msi _multibytecodec
_multiprocessing _opcode _operator _osx_support _overlapped _pickle _posixshmem _posixsubprocess _py_abc _pydecimal
_pyio _queue _random _scproxy _sha1 _sha3 _signal _sitebuiltins _socket _sqlite3 _sre _ssl _stat _statistics _string
_strptime _struct _symtable _thread _threading_local _tkinter _tracemalloc _uuid _warnings _weakref _weakrefset
_winapi abc aifc antigravity argparse array ast asynchat asyncio asyncore atexit audioop base64 bdb binascii binhex
bisect builtins bz2 cProfile calendar cgi cgitb chunk cmath cmd code codecs codeop collections colorsys compileall
concurrent configparser contextlib contextvars copy copyreg crypt csv ctypes curses dataclasses datetime dbm decimal
difflib dis distutils doctest email encodings ensurepip enum errno faulthandler fcntl filecmp fileinput fnmatch
formatter fractions ftplib functools gc genericpath getopt getpass gettext glob graphlib grp gzip hashlib heapq hmac
html http idlelib imaplib imghdr imp importlib inspect io ipaddress itertools json keyword lib2to3 linecache locale
logging lzma mailbox mailcap marshal math mimetypes mmap modulefinder msilib msvcrt multiprocessing netrc nis nntplib
nt ntpath nturl2path numbers opcode operator optparse os ossaudiodev parser pathlib pdb pickle pickletools pipes
pkgutil platform plistlib poplib posix posixpath pprint profile pstats pty pwd py_compile pyclbr pydoc pydoc_data
pyexpat queue quopri random re readline reprlib resource rlcompleter runpy sched secrets select selectors shelve
shlex shutil signal site smtpd smtplib sndhdr socket socketserver spwd sqlite3 sre_compile sre_constants sre_parse ssl
stat statistics string stringprep struct subprocess sunau symbol symtable sys sysconfig syslog tabnanny tarfile
telnetlib tempfile termios textwrap this threading time timeit tkinter token tokenize trace traceback tracemalloc tty
turtle types typing unicodedata unittest urllib uu uuid venv warnings wave weakref webbrowser winreg winsound wsgiref
xdrlib xml xmlrpc zipapp zipfile zipimport zlib zoneinfo
""".split())


def list_files(root):
    """Run the one file-set owner against `root`; a failure is a test failure, never an empty list."""
    p = subprocess.run([sys.executable, "-B", PYFILES, "--root", root], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True)
    if p.returncode != 0:
        raise AssertionError("tools/pyfiles.py exited %d: %s" % (p.returncode, p.stderr.strip()))
    return [line for line in p.stdout.splitlines() if line]


def parse_error(root, rel):
    """None when the file parses as 3.9, else the reason. Bytes, so an encoding cookie is honoured."""
    with open(os.path.join(root, rel), "rb") as fh:
        src = fh.read()
    try:
        compile(src, rel, "exec")
        ast.parse(src, filename=rel, feature_version=(3, 9))
    except (SyntaxError, ValueError) as err:
        return "%s: %s" % (rel, err)
    return None


def local_names(root, files):
    """Every module name this repo provides: each file's stem (an extensionless bin script is its own name) and each
    package directory (one holding an `__init__.py`) among the files' parents. Derived, never listed."""
    names = set()
    for rel in files:
        base = os.path.basename(rel)
        names.add(base[:-3] if base.endswith(".py") else base)
        parent = os.path.dirname(rel)
        while parent and os.path.isfile(os.path.join(root, parent, "__init__.py")):
            names.add(os.path.basename(parent))
            parent = os.path.dirname(parent)
    return names


def foreign_imports(root, rel, local):
    """The (line, module) pairs in the file that are neither repo-local nor in the 3.9 standard library."""
    with open(os.path.join(root, rel), "rb") as fh:
        tree = ast.parse(fh.read(), filename=rel)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods = [node.module]
        else:
            continue
        for mod in mods:
            top = mod.split(".")[0]
            if top not in local and top not in STDLIB_39:
                found.append((node.lineno, mod))
    return found


def check_tree(root):
    """Every problem in the tree: the files that do not parse as 3.9 and the imports that are not allowed."""
    files = list_files(root)
    problems = []
    if not files:
        return ["no Python files found under %s" % root]
    local = local_names(root, files)
    for rel in files:
        err = parse_error(root, rel)
        if err:
            problems.append(err)
            continue
        for line, mod in foreign_imports(root, rel, local):
            problems.append("%s:%d imports %s" % (rel, line, mod))
    return problems


class PlantedTree(unittest.TestCase):
    """A throwaway git tree with planted files: each guard must fail on a violation it is meant to catch."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        subprocess.run(["git", "init", "-q", self.root], check=True)

    def plant(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
        subprocess.run(["git", "-C", self.root, "add", rel], check=True)

    def test_a_third_party_import_fails(self):
        self.plant("plugins/p/lib/mod.py", "import yaml\n")
        self.assertEqual(check_tree(self.root), ["plugins/p/lib/mod.py:1 imports yaml"])

    def test_a_post_39_stdlib_module_fails_on_every_interpreter(self):
        self.plant("tools/t.py", "import tomllib\n")
        self.assertEqual(check_tree(self.root), ["tools/t.py:1 imports tomllib"])

    def test_an_extensionless_bin_script_with_a_python_shebang_is_walked(self):
        self.plant("plugins/p/bin/orch-x", "#!/usr/bin/env python3\nimport requests\n")
        self.assertEqual(check_tree(self.root), ["plugins/p/bin/orch-x:2 imports requests"])

    def test_a_tracked_symlink_to_a_python_bin_is_not_in_the_file_set(self):
        self.plant("plugins/p/bin/orch-x", "#!/usr/bin/env python3\nimport os\n")
        os.symlink("orch-x", os.path.join(self.root, "plugins/p/bin/orc-x"))
        subprocess.run(["git", "-C", self.root, "add", "plugins/p/bin/orc-x"], check=True)
        got = subprocess.run([sys.executable, PYFILES, "--root", self.root], capture_output=True, text=True,
                             check=True).stdout.split()
        self.assertEqual(got, ["plugins/p/bin/orch-x"])  # the regular file is in, its link is not

    def test_a_stdlib_and_a_repo_local_import_pass(self):
        self.plant("plugins/p/lib/pkg/__init__.py", "")
        self.plant("plugins/p/lib/pkg/core.py", "from __future__ import annotations\nimport os\nfrom . import sibling\n")
        self.plant("plugins/p/bin/orch-y", "#!/usr/bin/env python3\nimport os, pkg.core\nfrom pkg import core\n")
        self.plant("tools/helper.py", "import json\n")
        self.plant("plugins/q/tests/test_h.py", "import helper\n")
        self.assertEqual(check_tree(self.root), [])

    def test_a_relative_import_is_ignored(self):
        self.plant("tools/a.py", "from . import nothing\nfrom .x import y\n")
        self.assertEqual(check_tree(self.root), [])

    def test_a_dotted_third_party_import_reports_the_top_level_name(self):
        self.plant("tools/a.py", "import numpy.linalg\nfrom six.moves import range\n")
        self.assertEqual(check_tree(self.root), ["tools/a.py:1 imports numpy.linalg", "tools/a.py:2 imports six.moves"])

    def test_a_match_statement_fails_the_39_parse(self):
        self.plant("tools/a.py", "match 1:\n    case 1:\n        pass\n")
        problems = check_tree(self.root)
        self.assertEqual(len(problems), 1, problems)
        self.assertTrue(problems[0].startswith("tools/a.py: "), problems)

    def test_an_except_star_fails_the_39_parse(self):
        self.plant("tools/a.py", "try:\n    pass\nexcept* ValueError:\n    pass\n")
        self.assertEqual(len(check_tree(self.root)), 1)

    def test_an_encoding_cookie_is_honoured(self):
        self.plant("tools/a.py", "# -*- coding: latin-1 -*-\nx = 'caf\xe9'\n")
        self.assertEqual(check_tree(self.root), [])

    def test_an_empty_file_set_fails_instead_of_passing_vacuously(self):
        self.plant("README.md", "no python here\n")
        self.assertEqual(len(check_tree(self.root)), 1)

    def test_a_tree_git_cannot_list_fails_instead_of_returning_nothing(self):
        with tempfile.TemporaryDirectory() as bare:
            with self.assertRaises(AssertionError):
                list_files(bare)


class StdlibNames(unittest.TestCase):
    def test_the_constant_matches_this_interpreter_where_it_is_39(self):
        # Cross-check on a 3.9 interpreter: every module the running stdlib offers is in the constant, so a name
        # missing from it is seen where it can be proven.
        if sys.version_info[:2] != (3, 9):
            self.skipTest("the cross-check needs the 3.9 interpreter that CI and the owner run")
        import pkgutil
        import sysconfig
        std = sysconfig.get_paths()["stdlib"]
        have = set(sys.builtin_module_names)
        have |= {m.name for m in pkgutil.iter_modules([std, os.path.join(std, "lib-dynload")])}
        public = {n for n in have if not n.startswith("_") and not n.startswith("test") and n not in
                  ("xxlimited", "xxsubtype", "turtledemo")}
        self.assertEqual(sorted(public - STDLIB_39), [])

    def test_post_39_modules_are_not_in_the_constant(self):
        self.assertNotIn("tomllib", STDLIB_39)
        self.assertNotIn("yaml", STDLIB_39)
        self.assertIn("distutils", STDLIB_39)
        self.assertIn("os", STDLIB_39)


class RealTree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = list_files(REPO)

    def test_the_file_set_has_a_floor(self):
        # A file set that came back empty or partial would make both guards below green over nothing.
        for kind in ("bin", "lib", "hooks"):
            self.assertTrue(any(re.match(r"plugins/[^/]+/%s/" % kind, f) for f in self.files), "no file under plugins/*/" + kind)
        self.assertTrue(any(f.startswith("tools/") for f in self.files), "no file under tools/")
        self.assertIn(KNOWN_BIN_SCRIPT, self.files)

    def test_every_python_file_parses_as_39(self):
        errors = [e for e in (parse_error(REPO, f) for f in self.files) if e]
        self.assertEqual(errors, [])

    def test_imports_are_stdlib_or_repo_local(self):
        local = local_names(REPO, self.files)
        self.assertIn("orchlib", local)
        self.assertIn("nxmatch", local)  # imported across plugins by a test: local although in no lib/ dir of the core
        bad = []
        for rel in self.files:
            bad += ["%s:%d imports %s" % (rel, line, mod) for line, mod in foreign_imports(REPO, rel, local)]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
