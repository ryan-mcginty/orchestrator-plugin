"""Whether a workspace's branch is safe to delete once its workspace is archived, and the delete itself.

A branch is safe when every commit on it is reachable from a remote ref: `git rev-list <branch> --not --remotes` prints
nothing, after the remote is fetched. The fetch prunes, so a remote branch deleted without a merge does not leave a
stale remote-tracking ref that vouches for commits the remote no longer holds. A squash merge that deleted the remote
branch leaves the branch's commits on the forge only under the pull request's head ref, so `assess` takes the pull
request numbers, fetches each head into a remote-tracking ref of its own for the length of the check, and counts it.
With no number the plain check applies: a squash-merged branch is kept with the reason, never guessed safe. Only the
fetched remote's tracking refs count: another remote's ref may be stale, since nothing refreshed it. The remote's
default branch is never deleted, whatever is on a remote.

`gh` is started here on purpose: the core plugin's one-runner rule (`test_gh_runner`) covers the core plugin only, and
this plugin installs separately.

No argument parsing and no exits here: `assess` returns a `Verdict`, `delete` returns None or one line saying why git
refused, and the caller prints.
"""
import json
import os
import subprocess

GIT_TIMEOUT = 120
OPTION_SHAPED = "an option-shaped branch or remote name is never passed to git"
PR_NAMESPACE = "refs/remotes/orch-pr"  # outside refs/remotes/<remote>/, so the pruning fetch never deletes it


class Verdict(object):
    """`delete`: True when the branch may be deleted; `reason`: why not, or why so (one line)."""

    def __init__(self, delete, reason):
        self.delete = delete
        self.reason = reason


def git(repo, *args):
    """`git -C <repo> <args>` as a CompletedProcess; a git that cannot start or times out is exit 127 / 124."""
    try:
        # no tty prompt: a remote that asks for credentials is "could not fetch", not a hung session
        return subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True, timeout=GIT_TIMEOUT,
                              stdin=subprocess.DEVNULL, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", "could not run git: %s" % exc)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "timed out after %ss" % GIT_TIMEOUT)


def one_line(text, fallback):
    lines = (text or "").strip().splitlines()
    return lines[-1].strip() if lines else fallback


def repo_of(worktree):
    """The absolute git dir shared by `worktree` and the repo it was added from (it outlives the worktree folder), or
    None when `worktree` is not a readable checkout."""
    if not worktree or not os.path.isdir(worktree):
        return None
    proc = git(worktree, "rev-parse", "--git-common-dir")
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return os.path.realpath(os.path.join(worktree, proc.stdout.strip()))


def current_branch(worktree):
    """The branch `worktree` has checked out, None when detached or unreadable."""
    if not worktree or not os.path.isdir(worktree):
        return None
    proc = git(worktree, "branch", "--show-current")
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    return name or None


def remote_of(repo, branch):
    """The remote the branch tracks, else `origin`."""
    proc = git(repo, "config", "--get", "branch.%s.remote" % branch)
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    return name if name and name != "." else "origin"


def checkouts(repo, branch):
    """[(path, prunable)] for every worktree that has `branch` checked out."""
    proc = git(repo, "worktree", "list", "--porcelain")
    found = []
    for block in (proc.stdout or "").split("\n\n"):
        path, on, prunable = None, None, False
        for line in block.splitlines():
            if line.startswith("worktree "):
                path = line[len("worktree "):]
            elif line.startswith("branch "):
                on = line[len("branch "):]
            elif line.startswith("prunable"):
                prunable = True
        if path and on == "refs/heads/" + branch:
            found.append((os.path.realpath(path), prunable))
    return found


def unique_commits(repo, branch, remote, with_prs=False):
    """The count of commits on `branch` that no tracking ref of `remote` (and, with `with_prs`, no fetched pull request
    head) holds, None when git cannot say."""
    held = ["--remotes=" + remote] + (["--remotes=" + PR_NAMESPACE.rsplit("/", 1)[1]] if with_prs else [])
    proc = git(repo, "rev-list", "--count", "refs/heads/" + branch, "--not", *held)
    if proc.returncode != 0:
        return None
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return None


def commits_phrase(count):
    return "%d commit%s on no remote ref" % (count, "" if count == 1 else "s")


def fetch_pr_heads(repo, remote, numbers):
    """Fetch each pull request head into `PR_NAMESPACE`; a head that cannot be fetched is skipped (the plain check
    then decides)."""
    for number in numbers:
        git(repo, "fetch", "--quiet", remote, "+refs/pull/%d/head:%s/%d" % (number, PR_NAMESPACE, number))


def drop_pr_heads(repo):
    proc = git(repo, "for-each-ref", "--format=%(refname)", PR_NAMESPACE)
    for ref in proc.stdout.split():
        git(repo, "update-ref", "-d", ref)


def default_branch(repo, remote):
    """The branch `remote`'s HEAD names (`origin/HEAD`), else None."""
    proc = git(repo, "symbolic-ref", "--short", "refs/remotes/%s/HEAD" % remote)
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    return name[len(remote) + 1:] if name.startswith(remote + "/") else None


def assess(repo, branch, pr_numbers=None, own_worktree=None):
    """Say whether `branch` of `repo` may be deleted.

    `pr_numbers`: a callable returning the pull request numbers of the branch, called only when the plain check finds a
    commit on no remote ref. `own_worktree`: the one worktree allowed to hold the branch (the caller's own, which it
    detaches before the delete); any other checkout keeps the branch."""
    if branch.startswith("-"):
        return Verdict(False, OPTION_SHAPED)
    if git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch).returncode != 0:
        return Verdict(False, "no such branch in the repository")
    own = os.path.realpath(own_worktree) if own_worktree else None
    for path, prunable in checkouts(repo, branch):
        if path == own:
            continue
        if prunable:
            return Verdict(False, "a worktree entry for %s remains though its folder is gone: run `git worktree prune`,"
                                  " then delete the branch" % path)
        return Verdict(False, "checked out in the worktree at %s" % path)
    remote = remote_of(repo, branch)
    if remote.startswith("-"):
        return Verdict(False, OPTION_SHAPED)
    if branch in (default_branch(repo, remote), "main", "master"):
        return Verdict(False, "the default branch is never deleted")
    drop_pr_heads(repo)  # a ref a killed run left would vouch for commits no remote holds
    if git(repo, "remote", "get-url", remote).returncode == 0:
        fetched = git(repo, "fetch", "--quiet", "--prune", remote, "+refs/heads/*:refs/remotes/%s/*" % remote)
        if fetched.returncode != 0:
            return Verdict(False, "could not fetch %s: %s" % (remote, one_line(fetched.stderr, fetched.returncode)))
    try:
        count = unique_commits(repo, branch, remote)
        if count and pr_numbers is not None:
            numbers = pr_numbers()
            if numbers and git(repo, "remote", "get-url", remote).returncode == 0:
                fetch_pr_heads(repo, remote, numbers)
                count = unique_commits(repo, branch, remote, with_prs=True)
    finally:
        drop_pr_heads(repo)
    if count is None:
        return Verdict(False, "could not count the commits on no remote ref")
    if count:
        return Verdict(False, commits_phrase(count))
    return Verdict(True, "every commit is on a remote ref")


def delete(repo, branch, detach_in=None):
    """Delete `branch`; None when done, else one line saying why git refused. `detach_in`: a worktree that has the
    branch checked out, detached first (the caller's own, since git will not delete a checked-out branch)."""
    if branch.startswith("-"):
        return OPTION_SHAPED
    if detach_in:
        proc = git(detach_in, "switch", "--detach")
        if proc.returncode != 0:
            return "could not detach %s: %s" % (detach_in, one_line(proc.stderr, proc.returncode))
    proc = git(repo, "branch", "-D", "--", branch)
    if proc.returncode != 0:
        if detach_in:
            git(detach_in, "switch", "--ignore-other-worktrees", branch)  # leave the worktree where it was
        return one_line(proc.stderr, "git branch -D exited %s" % proc.returncode)
    return None


def merged_pr_numbers(repo, branch, run=None):
    """The numbers of the merged pull requests whose head branch is `branch`, read from the forge. Any failure (no
    `gh`, a failed call, output that is not a list of numbers) is []: the plain check applies."""
    cmd = ["gh", "pr", "list", "--state", "merged", "--head", branch, "--json", "number", "--limit", "20"]
    if os.path.basename(repo.rstrip("/")) == ".git":
        repo = os.path.dirname(repo.rstrip("/"))  # `gh` reads the forge from a checkout, not from inside the git dir
    try:
        if run is None:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT, cwd=repo)
        else:
            proc = run(cmd, cwd=repo)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    return [row["number"] for row in rows if isinstance(row, dict) and isinstance(row.get("number"), int)]
