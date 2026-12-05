"""Shared by the orchestrator-paradev commands: run a command, list the workspaces, find one.

Moved out of `bin/orch-workspace-mark` so `orch-own-workspace` reads the same way. `Stop` carries the exit code.
"""
import json
import os
import subprocess

EXIT_FAILED = 1
EXIT_BAD = 2
EXIT_REFUSED = 3


class Stop(Exception):
    """`code` is the exit code. `transient` is True when the same call may succeed later unchanged (a command that
    failed, timed out or printed nothing usable), False when something must be fixed first (no such command, no such
    workspace)."""

    def __init__(self, code, message, transient=False):
        Exception.__init__(self, message)
        self.code = code
        self.transient = transient


def run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except OSError as exc:
        raise Stop(EXIT_FAILED, "could not run %s: %s" % (cmd[0], exc))
    except subprocess.TimeoutExpired:
        raise Stop(EXIT_FAILED, "%s timed out" % cmd[0], transient=True)


def entries(timeout=60):
    proc = run(["superset", "workspaces", "list", "--local", "--json"], timeout=timeout)
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "superset workspaces list failed: %s" % (proc.stderr.strip() or proc.returncode),
                   transient=True)
    try:
        listing = json.loads(proc.stdout)
    except ValueError:
        raise Stop(EXIT_FAILED, "superset workspaces list printed no JSON", transient=True)
    if not isinstance(listing, list):
        raise Stop(EXIT_FAILED, "superset workspaces list printed JSON that is not a list", transient=True)
    return [e for e in listing if isinstance(e, dict)]


def same_dir(path, here):
    try:
        return os.path.samefile(path, here)
    except OSError:
        return False


def find(listing, workspace):
    wanted = workspace or os.environ.get("SUPERSET_WORKSPACE_ID")
    if wanted:
        found = [e for e in listing if e.get("id") == wanted]
        if not found:
            raise Stop(EXIT_FAILED, "workspace %s is not in `superset workspaces list --local`" % wanted)
        return found[0]
    here = os.getcwd()
    found = [e for e in listing if e.get("worktreePath") and same_dir(e["worktreePath"], here)]
    if len(found) != 1:
        raise Stop(EXIT_FAILED, "%d workspaces match the current directory (set SUPERSET_WORKSPACE_ID or pass "
                                "--workspace)" % len(found))
    return found[0]
