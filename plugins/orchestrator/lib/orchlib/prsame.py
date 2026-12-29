"""Is a PR's new head the change that was approved, on a newer base?

`same_change` answers `same`, `differs` or `cannot-judge`. It reads commits through a clone of the PR's repo, by the
`git fetch` a person would run there (the clone gains objects; no ref, FETCH_HEAD, index or worktree file changes), and
compares them offline in a temporary bare repo that borrows the clone's objects, with no config, attribute or driver of
this machine or of the tree. Only a full pass is `same`; what cannot be read is `cannot-judge`, never `differs`. A git
failure is told in this module's words and by its exit code, never by its stderr, which can hold a remote's URL.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile

from . import address, repoid

SAME, DIFFERS, CANNOT = "same", "differs", "cannot-judge"
GIT_FLOOR = (2, 38)  # merge-tree --write-tree
TIMEOUT = 120
_SHA = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"git version (\d+)\.(\d+)(\S*)")
# The only GIT_* variables a fetch in the clone keeps: how to reach the remote and where the person's config is. Every
# other one (GIT_DIR, GIT_OBJECT_DIRECTORY, ...) would point git at another repository.
_KEPT = ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
         "GIT_CONFIG_COUNT", "GIT_EXEC_PATH")
_KEPT_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", "GIT_SSL_", "GIT_HTTP_")
_CLONE_FLAGS = ("gc.auto=0", "maintenance.auto=false", "core.hooksPath=/dev/null", "fetch.recurseSubmodules=no")
_OFFLINE_FLAGS = ("core.attributesFile=/dev/null", "core.hooksPath=/dev/null", "core.commitGraph=false",
                  "protocol.allow=never")


BadInput = address.BadInput  # the caller's input cannot work, and a retry cannot fix it


class _Verdict(Exception):
    def __init__(self, verdict, reason):
        Exception.__init__(self, reason)
        self.verdict, self.reason = verdict, reason


def fetch_env(env):
    """The environment of a git call in the clone: the caller's, less what would redirect git or let it ask."""
    out = {k: v for k, v in env.items()
           if k != "SSH_ASKPASS" and (not k.startswith("GIT_") or k in _KEPT or k.startswith(_KEPT_PREFIXES))}
    out.update(GIT_TERMINAL_PROMPT="0", SSH_ASKPASS_REQUIRE="never", GCM_INTERACTIVE="never")
    return out


def offline_env(env, home):
    """The environment of a comparing git call, built from nothing but PATH."""
    return {"PATH": env.get("PATH", os.defpath), "HOME": home, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}


def is_sha(value):
    """Whether `value` is a commit id in full: 40 lower-case hex."""
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def git_version(run=subprocess.run, env=None):
    """(major, minor, text) of the `git` on PATH, or None when there is none or it does not say."""
    proc = repoid.run_git(os.sep, ["--version"], run, env=env)  # any folder that exists: the caller's may be gone
    found = _VERSION.search(proc.stdout or "") if proc.returncode == 0 else None
    if not found:
        return None
    return int(found.group(1)), int(found.group(2)), "%s.%s%s" % found.groups()


class _Git:
    """`git -C <cwd>` with one environment and one set of `-c` flags."""

    def __init__(self, cwd, env, flags, run, new_session):
        self.cwd, self.env, self.run, self.new_session = cwd, env, run, new_session
        self.flags = [part for flag in flags for part in ("-c", flag)]

    def __call__(self, *args):
        return repoid.run_git(self.cwd, self.flags + list(args), self.run, env=self.env, timeout=TIMEOUT,
                              new_session=self.new_session)

    def out(self, what, *args):
        """Stdout of a call that must exit 0, without its final newline."""
        proc = self(*args)
        if proc.returncode != 0:
            raise _cannot(what, proc.returncode)
        out = proc.stdout or ""
        return out[:-1] if out.endswith("\n") else out


def _cannot(what, code):
    why = "timed out" if code == 124 else "did not start" if code == 127 else "failed (git exit %d)" % code
    return _Verdict(CANNOT, "%s %s" % (what, why))


def _remote(git, clone, repo, normalise):
    """The clone's remote that is `repo` on github.com."""
    bad = BadInput("no remote of %s is %s; pass --clone" % (clone, repo))
    listed = git("remote")
    if listed.returncode in (124, 127):
        raise _cannot("listing the clone's remotes", listed.returncode)
    if listed.returncode != 0:
        raise bad
    want = ("github.com",) + tuple(repo.lower().split("/", 1))
    for name in (listed.stdout or "").splitlines():
        if not name or name.startswith("-"):
            continue
        url = git("remote", "get-url", name)
        if url.returncode == 0 and normalise(repoid.strip_userinfo((url.stdout or "").strip())) == want:
            return name
    raise bad


def _whole_clone(git):
    """A shallow or partial clone misses history or objects the comparison reads."""
    if git.out("reading the clone", "rev-parse", "--is-shallow-repository") != "false":
        raise _Verdict(CANNOT, "the clone is shallow: pass --clone with a full one")
    partial = git("config", "--get-regexp", r"^(remote\..*\.promisor|extensions\.partialclone)$")
    if partial.returncode == 0:
        raise _Verdict(CANNOT, "the clone is partial: pass --clone with a full one")
    if partial.returncode != 1:
        raise _cannot("reading the clone's config", partial.returncode)


def _has(git, sha):
    return git("cat-file", "-e", sha + "^{commit}").returncode == 0


def _fetch(git, remote, commits):
    for role, sha in commits:
        if _has(git, sha):
            continue
        proc = git("fetch", "--no-tags", "--no-write-fetch-head", "--refmap=", remote, sha)
        if proc.returncode == 0:
            continue
        if role == "the approved commit":
            raise _cannot("%s %s is not in the clone, and fetching it" % (role, sha[:7]), proc.returncode)
        raise _cannot("fetching %s %s" % (role, sha[:7]), proc.returncode)


def _merge_base(git, sha, base):
    proc = git("merge-base", "--all", sha, base)
    if proc.returncode not in (0, 1):
        raise _cannot("merge-base", proc.returncode)
    found = (proc.stdout or "").split()
    if len(found) != 1:
        raise _Verdict(DIFFERS, "%s and the base have %d merge bases, not one" % (sha[:7], len(found)))
    return found[0]


def _authors(git, since, until):
    out = git.out("reading the commits", "log", "--reverse", "--topo-order", "--format=%an%x00%ae",
                  "%s..%s" % (since, until))
    return out.split("\n") if out else []


def _compare(git, a, h, base_sha):
    """The conditions, on an offline repo that must hold all three commits."""
    for sha in (a, h, base_sha):
        if not _has(git, sha):
            raise _Verdict(CANNOT, "commit %s cannot be read" % sha[:7])
    old = _merge_base(git, a, base_sha)
    new = _merge_base(git, h, base_sha)
    older = git("merge-base", "--is-ancestor", old, new)
    if older.returncode == 1:
        raise _Verdict(DIFFERS, "the new head is built on an older base")
    if older.returncode != 0:
        raise _cannot("merge-base", older.returncode)
    merged = git("merge-tree", "--write-tree", "--no-messages", a, new)
    tree = (merged.stdout or "").split("\n", 1)[0]
    if merged.returncode == 1 and _SHA.fullmatch(tree):
        raise _Verdict(DIFFERS, "the approved change does not apply to the new base: a conflict")
    if merged.returncode != 0 or not _SHA.fullmatch(tree):
        raise _cannot("merge-tree", merged.returncode)
    if tree != git.out("reading the new head's tree", "rev-parse", h + "^{tree}"):
        raise _Verdict(DIFFERS, "the new head's tree is not the approved change on the new base")
    mine = _authors(git, new, h)
    if not mine:
        raise _Verdict(DIFFERS, "the head holds no commit of its own")
    approved = _authors(git, old, a)
    if not approved or mine[0] != approved[0]:
        raise _Verdict(DIFFERS, "the first commit's author is not the approved one")
    if not set(mine) <= set(approved):
        raise _Verdict(DIFFERS, "the new head has an author the approved commits do not")


def same_change(clone, repo, a, h, base_sha, run=subprocess.run, env=None, normalise=None):
    """(verdict, reason): is `h` the change approved at `a`, on a newer base of the branch whose tip is `base_sha`?
    `clone` is a checkout of `repo` (`<owner>/<repo>` on github.com); `normalise` maps a remote's URL to
    (host, owner, repo), by default `repoid.normalise_remote`. Raises BadInput."""
    for sha in (a, h, base_sha):
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise BadInput("a commit must be 40 lower-case hex digits")
    env = os.environ if env is None else env
    if normalise is None:
        def normalise(url):
            return repoid.normalise_remote(url, lambda alias: repoid.ssh_hostname(alias, run))
    try:
        version = git_version(run, fetch_env(env))
        if version is None:
            raise _Verdict(CANNOT, "git is not available")
        if version[:2] < GIT_FLOOR:
            raise _Verdict(CANNOT, "git %d.%d or later is needed (found %s)" % (GIT_FLOOR + (version[2],)))
        if not os.path.isdir(clone):
            raise BadInput("no remote of %s is %s; pass --clone" % (clone, repo))
        source = _Git(clone, fetch_env(env), _CLONE_FLAGS, run, True)
        remote = _remote(source, clone, repo, normalise)
        _whole_clone(source)
        _fetch(source, remote, (("the base commit", base_sha), ("the new head", h), ("the approved commit", a)))
        objects = source.out("finding the clone's objects", "rev-parse", "--path-format=absolute", "--git-path",
                             "objects")
        if "\n" in objects:
            raise _Verdict(CANNOT, "the clone's object folder has a newline in its path")
        with tempfile.TemporaryDirectory(prefix="orch-same-") as tmp:
            offline = _Git(tmp, offline_env(env, tmp), _OFFLINE_FLAGS, run, False)
            offline.out("making the comparison repo", "init", "-q", "--bare", "--template=")
            with open(os.path.join(tmp, "objects", "info", "alternates"), "w") as fh:
                fh.write(objects + "\n")
            _compare(offline, a, h, base_sha)
    except _Verdict as out:
        return out.verdict, out.reason
    except OSError:
        return CANNOT, "the comparison repo could not be made"
    return SAME, "the same change on a newer base"
