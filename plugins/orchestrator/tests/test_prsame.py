"""Tests for orchlib.prsame on local repositories in a temp folder: a `source` repo stands for GitHub and a clone of
it, made before the commits under test, for the caller's checkout. The remote match is injected."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import prsame
from gitfix import EMAIL, GitCase, git

REPO = "example-org/example-repo"
OTHER = "o" + "@" + "example.invalid"
BLOCK = "start\n  a\n  b\n  c\nend\n"


class SameCase(GitCase):
    def setUp(self):
        super().setUp()
        self.source = self.repo("source", commit=False)
        self.c0 = self.commit([], {"f.txt": "one\ntwo\nthree\nfour\nfive\n", "other.txt": "x\n",
                                   "blocks.txt": BLOCK + "-\n" + BLOCK})
        git(self.source, "update-ref", "refs/heads/main", self.c0)
        git(self.source, "reset", "-q", "--hard", "main")
        self.clone = os.path.join(self.tmp, "clone")
        git(self.tmp, "clone", "-q", self.source, self.clone)

    def commit(self, parents, changes, author=("t", EMAIL), message="m"):
        """A commit in the source repo: `parents`' first tree with `changes` ({path: text, bytes, (mode, text or
        oid) or None for a removal}) applied, made with plumbing so no worktree is touched."""
        with tempfile.TemporaryDirectory(dir=self.tmp) as scratch:
            env = dict(os.environ, GIT_INDEX_FILE=os.path.join(scratch, "index"), GIT_AUTHOR_NAME=author[0],
                       GIT_AUTHOR_EMAIL=author[1], GIT_COMMITTER_NAME="c", GIT_COMMITTER_EMAIL=EMAIL)

            def run(*args, data=None):
                proc = subprocess.run(["git", "-C", self.source] + list(args), env=env, input=data,
                                      capture_output=True, check=True)
                return proc.stdout.decode().strip()

            if parents:
                run("read-tree", parents[0])
            for path, value in changes.items():
                if value is None:
                    run("update-index", "--force-remove", path)
                    continue
                mode, body = value if isinstance(value, tuple) else ("100644", value)
                if mode == "160000":
                    oid = body
                else:
                    oid = run("hash-object", "-w", "--stdin",
                              data=body if isinstance(body, bytes) else body.encode())
                run("update-index", "--add", "--cacheinfo", "%s,%s,%s" % (mode, oid, path))
            tree = run("write-tree")
            args = ["commit-tree", tree, "-m", message]
            for p in parents:
                args += ["-p", p]
            return run(*args)

    def match(self, url):
        return ("github.com",) + tuple(REPO.split("/")) if url == self.source else None

    def judge(self, a, h, base, clone=None, **kw):
        return prsame.same_change(clone or self.clone, REPO, a, h, base, normalise=self.match, **kw)

    def rebased(self, change=None, onto=None, **kw):
        """(A, H, base): `change` on c0, the base moved by an unrelated file, the same change on the new base."""
        change = change or {"f.txt": "one\nTWO\nthree\nfour\nfive\n"}
        a = self.commit([self.c0], change)
        base = onto or self.commit([self.c0], {"other.txt": "y\n"})
        h = self.commit([base], change, **kw)
        return a, h, base


class Identical(SameCase):
    def test_an_identical_rebase(self):
        a, h, base = self.rebased()
        self.assertEqual(self.judge(a, h, base)[0], "same")

    def test_the_base_tip_may_be_past_the_head_s_base(self):
        a, h, base = self.rebased()
        tip = self.commit([base], {"other.txt": "z\n"})
        self.assertEqual(self.judge(a, h, tip)[0], "same")

    def test_a_commit_already_on_the_base_is_dropped(self):
        a1 = self.commit([self.c0], {"new.txt": "n\n"})
        a = self.commit([a1], {"f.txt": "one\nTWO\nthree\nfour\nfive\n"})
        base = self.commit([self.c0], {"new.txt": "n\n"})
        h = self.commit([base], {"f.txt": "one\nTWO\nthree\nfour\nfive\n"})
        self.assertEqual(self.judge(a, h, base)[0], "same")

    def test_a_linked_worktree_as_the_clone(self):
        linked = os.path.join(self.tmp, "linked")
        git(self.clone, "worktree", "add", "-q", "--detach", linked)
        a, h, base = self.rebased()
        self.assertEqual(self.judge(a, h, base, clone=linked)[0], "same")

    def test_the_clone_gains_objects_and_nothing_else_changes(self):
        git(self.clone, "config", "fetch.prune", "true")
        git(self.clone, "update-ref", "refs/remotes/origin/stale", self.c0)

        def state():
            fetch_head = git(self.clone, "rev-parse", "--git-path", "FETCH_HEAD").stdout.strip()
            fetch_head = os.path.join(self.clone, fetch_head)
            with open(os.path.join(self.clone, ".git", "index"), "rb") as fh:
                index = fh.read()
            return (git(self.clone, "for-each-ref").stdout, os.path.exists(fetch_head), index,
                    git(self.clone, "status", "--porcelain").stdout)

        a, h, base = self.rebased()
        before = state()
        self.assertNotEqual(git(self.clone, "cat-file", "-e", h, check=False).returncode, 0)
        self.assertEqual(self.judge(a, h, base)[0], "same")
        self.assertEqual(state(), before)
        self.assertEqual(git(self.clone, "cat-file", "-e", h, check=False).returncode, 0)


class Differs(SameCase):
    def differs(self, a, h, base, text):
        verdict, reason = self.judge(a, h, base)
        self.assertEqual(verdict, "differs", reason)
        self.assertIn(text, reason)

    def test_a_line_moved_to_another_block(self):
        a = self.commit([self.c0], {"blocks.txt": BLOCK.replace("  b\n", "  b\n  added\n") + "-\n" + BLOCK})
        base = self.commit([self.c0], {"other.txt": "y\n"})
        h = self.commit([base], {"blocks.txt": BLOCK + "-\n" + BLOCK.replace("  b\n", "  b\n  added\n")})
        self.differs(a, h, base, "tree")

    def test_an_older_base_that_brings_back_a_reverted_line(self):
        added = self.commit([self.c0], {"other.txt": "x\nbad\n"})
        reverted = self.commit([added], {"other.txt": "x\n"})
        a = self.commit([reverted], {"new.txt": "n\n"})
        h = self.commit([added], {"new.txt": "n\n"})
        self.differs(a, h, reverted, "older base")

    def test_two_merge_bases(self):
        x = self.commit([self.c0], {"x.txt": "x\n"})
        y = self.commit([self.c0], {"y.txt": "y\n"})
        xy = self.commit([x, y], {"y.txt": "y\n"})
        yx = self.commit([y, x], {"x.txt": "x\n"})
        a = self.commit([xy], {"new.txt": "n\n"})
        self.differs(a, self.commit([yx], {"new.txt": "n\n"}), yx, "2 merge bases")

    def test_a_re_authored_commit(self):
        a, h, base = self.rebased(author=("o", OTHER))
        self.differs(a, h, base, "first commit's author")

    def test_an_added_author(self):
        a, h, base = self.rebased()
        more = self.commit([h], {}, author=("o", OTHER))
        self.differs(a, more, base, "an author the approved commits do not")

    def test_no_commit_of_its_own(self):
        a = self.commit([self.c0], {})
        base = self.commit([self.c0], {"other.txt": "y\n"})
        self.differs(a, base, base, "no commit of its own")

    def test_a_conflict(self):
        a = self.commit([self.c0], {"f.txt": "one\nTWO\nthree\nfour\nfive\n"})
        base = self.commit([self.c0], {"f.txt": "one\nzwei\nthree\nfour\nfive\n"})
        h = self.commit([base], {"f.txt": "one\nTWO\nthree\nfour\nfive\n"})
        self.differs(a, h, base, "conflict")


class Kinds(SameCase):
    def test_each_kind_of_change_identical_and_altered(self):
        link = lambda target: ("120000", target)
        cases = [
            ("mode", {"f.txt": ("100755", "one\ntwo\nthree\nfour\nfive\n")},
             {"f.txt": ("100644", "one\ntwo\nthree\nfour\nfive\n"), "new": "n\n"}),
            ("binary", {"b.bin": b"\x00\x01\x02"}, {"b.bin": b"\x00\x01\x03"}),
            ("rename", {"other.txt": None, "moved.txt": "x\n"}, {"other.txt": None, "elsewhere.txt": "x\n"}),
            ("symlink", {"l": link("f.txt")}, {"l": link("other.txt")}),
            ("submodule", {"sub": ("160000", "1" * 40)}, {"sub": ("160000", "2" * 40)}),
        ]
        for name, change, altered in cases:
            with self.subTest(name):
                a = self.commit([self.c0], change)
                base = self.commit([self.c0], {"unrelated.txt": name + "\n"})
                self.assertEqual(self.judge(a, self.commit([base], change), base)[0], "same")
                self.assertEqual(self.judge(a, self.commit([base], altered), base)[0], "differs")


class Isolation(SameCase):
    def test_no_driver_or_attribute_of_the_caller_or_the_tree_is_used(self):
        marker = os.path.join(self.tmp, "driver-ran")
        with open(self.gitconfig, "a") as fh:
            fh.write('[merge "evil"]\n\tdriver = touch %s\n' % marker)
        self.write(os.environ["HOME"], ".config/git/attributes", "* merge=evil\n")
        with open(os.path.join(os.environ["HOME"], ".gitconfig"), "w") as fh:
            fh.write('[merge "evil"]\n\tdriver = touch %s\n' % marker)
        self.c0 = self.commit([self.c0], {".gitattributes": "f.txt merge=union\n"})
        a = self.commit([self.c0], {"f.txt": "one\nTWO\nthree\nfour\nfive\n"})
        base = self.commit([self.c0], {"f.txt": "one\nzwei\nthree\nfour\nfive\n"})
        union = self.commit([base], {"f.txt": "one\nTWO\nzwei\nthree\nfour\nfive\n"})
        verdict, reason = self.judge(a, union, base)
        self.assertEqual((verdict, "conflict" in reason), ("differs", True), reason)
        self.assertFalse(os.path.exists(marker))

    def test_a_hostile_git_dir_in_the_environment(self):
        a, h, base = self.rebased()
        nowhere = os.path.join(self.tmp, "nowhere")
        with mock.patch.dict(os.environ, {"GIT_DIR": nowhere, "GIT_ALTERNATE_OBJECT_DIRECTORIES": nowhere,
                                          "GIT_OBJECT_DIRECTORY": nowhere}):
            self.assertEqual(self.judge(a, h, base)[0], "same")

    def test_the_two_environments(self):
        got = prsame.fetch_env({"GIT_DIR": "d", "GIT_SSH_COMMAND": "s", "GIT_CONFIG_KEY_0": "k", "GIT_ASKPASS": "a",
                                "SSH_ASKPASS": "a", "GIT_SSL_CAINFO": "c", "PATH": "p"})
        self.assertEqual(sorted(got), ["GCM_INTERACTIVE", "GIT_CONFIG_KEY_0", "GIT_SSH_COMMAND", "GIT_SSL_CAINFO",
                                       "GIT_TERMINAL_PROMPT", "PATH", "SSH_ASKPASS_REQUIRE"])
        self.assertEqual(sorted(prsame.offline_env({"PATH": "p", "GIT_DIR": "d"}, "h")),
                         ["GIT_ATTR_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT",
                          "HOME", "LC_ALL", "PATH"])


class CannotJudge(SameCase):
    def cannot(self, a, h, base, text, **kw):
        verdict, reason = self.judge(a, h, base, **kw)
        self.assertEqual(verdict, "cannot-judge", reason)
        self.assertIn(text, reason)

    def test_a_missing_commit(self):
        a, h, base = self.rebased()
        self.cannot(a, h, "1" * 40, "fetching the base commit")

    def test_an_approved_commit_nothing_serves(self):
        _a, h, base = self.rebased()
        self.cannot("1" * 40, h, base, "the approved commit 1111111 is not in the clone")

    def test_the_source_gone_in_the_middle(self):
        a, h, base = self.rebased()

        def run(argv, **kw):
            if "fetch" in argv and os.path.isdir(self.source):
                os.rename(self.source, self.source + ".gone")
            return subprocess.run(argv, **kw)

        self.cannot(a, h, base, "fetching", run=run)

    def test_a_shallow_clone(self):
        shallow = os.path.join(self.tmp, "shallow")
        second = self.commit([self.c0], {"other.txt": "y\n"})
        git(self.source, "update-ref", "refs/heads/main", second)
        git(self.tmp, "clone", "-q", "--depth=1", "file://" + self.source, shallow)
        self.match = lambda url: ("github.com",) + tuple(REPO.split("/"))
        a, h, base = self.rebased()
        self.cannot(a, h, base, "shallow", clone=shallow)

    def test_a_partial_clone(self):
        for key, value in (("remote.origin.promisor", "true"), ("extensions.partialClone", "origin")):
            with self.subTest(key):
                git(self.clone, "config", key, value)
                a, h, base = self.rebased()
                self.cannot(a, h, base, "partial")
                git(self.clone, "config", "--unset", key)

    def test_an_old_git_and_no_git(self):
        a, h, base = self.rebased()
        for code, out, text in ((0, "git version 2.37.1\n", "2.38 or later is needed (found 2.37.1)"),
                                (127, "", "git is not available")):
            self.cannot(a, h, base, text, run=lambda argv, code=code, out=out, **kw: subprocess.CompletedProcess(argv, code, out, ""))

    def test_the_git_version_from_a_folder_that_is_gone(self):
        here, gone = os.getcwd(), tempfile.mkdtemp()
        os.chdir(gone)
        try:
            os.rmdir(gone)
            self.assertIsNotNone(prsame.git_version())
        finally:
            os.chdir(here)

    def test_a_timeout(self):
        a, h, base = self.rebased()

        def run(argv, **kw):
            if "fetch" in argv:
                raise subprocess.TimeoutExpired(argv, kw["timeout"])
            return subprocess.run(argv, **kw)

        self.cannot(a, h, base, "timed out", run=run)

    def test_objects_the_comparison_cannot_read(self):
        a, h, base = self.rebased()

        def run(argv, **kw):
            proc = subprocess.run(argv, **kw)
            if "--git-path" in argv:
                proc.stdout = os.path.join(self.tmp, "nowhere") + "\n"
            return proc

        self.cannot(a, h, base, "cannot be read", run=run)

    def test_a_merge_tree_that_prints_no_tree(self):
        a, h, base = self.rebased()
        for code, out in ((1, "error: missing commit\n"), (0, ""), (128, "")):
            def run(argv, **kw):
                if "merge-tree" in argv:
                    return subprocess.CompletedProcess(argv, code, out, "")  # noqa: B023  used in its own iteration
                return subprocess.run(argv, **kw)

            self.cannot(a, h, base, "merge-tree failed", run=run)

    def test_no_stderr_in_a_reason(self):
        a, h, base = self.rebased()

        def run(argv, **kw):
            if "fetch" in argv:
                return subprocess.CompletedProcess(argv, 128, "", "fatal: https://secret.example.invalid")
            return subprocess.run(argv, **kw)

        verdict, reason = self.judge(a, h, base, run=run)
        self.assertEqual(verdict, "cannot-judge")
        self.assertNotIn("secret", reason)


class BadInput(SameCase):
    def test_a_ref_name_or_a_short_sha(self):
        a, h, base = self.rebased()
        for bad in ("main", a[:12], a.upper(), "-x", None):
            with self.assertRaises(prsame.BadInput):
                self.judge(bad, h, base)

    def test_no_repo_and_no_matching_remote(self):
        a, h, base = self.rebased()
        for clone in (os.path.join(self.tmp, "absent"), self.tmp):
            with self.assertRaises(prsame.BadInput) as cm:
                self.judge(a, h, base, clone=clone)
            self.assertIn("pass --clone", str(cm.exception))
        with self.assertRaises(prsame.BadInput):
            prsame.same_change(self.clone, REPO, a, h, base)


if __name__ == "__main__":
    unittest.main()
