"""Find a hand-installed context-seam hook in Claude Code settings files, in any shape.

A hook counts when its command string names a seam script, or when the script it runs (a tilde path, an absolute
path, a path after an env-var prefix, or a renamed file) contains a seam marker. Shared by the plugin hook (which
then stays quiet so two warnings never fire) and by setup.
"""
from __future__ import annotations

import json
import os
import re
import shlex

MARKERS = ("[context-seam", "claude-context-seam", "SEAM_HARD_THRESHOLD", "SEAM_THRESHOLD")
NAME_RE = re.compile(r"context[-_]?seam|seam[-_]?warn", re.I)
READ_LIMIT = 256 * 1024


def _hook_commands(settings):
    """Yield (event, command) for every command hook in a parsed settings dict."""
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            inner = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(inner, list):
                continue
            for hook in inner:
                if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                    yield event, hook["command"], hook.get("args")


def _candidate_files(command, args, base):
    """Existing files a command line might execute or read."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    if isinstance(args, list):
        tokens += [a for a in args if isinstance(a, str)]
    out = []
    for token in tokens:
        if "=" in token and not token.startswith(("/", "~", ".", "$")):
            token = token.split("=", 1)[1]  # an env-var prefix such as NAME=/path/script.py
        path = os.path.expanduser(os.path.expandvars(token))
        if not os.path.isabs(path):
            path = os.path.join(base, path)
        if os.path.isfile(path):
            out.append(path)
    return out


def _has_marker(path):
    try:
        with open(path, "rb") as fh:
            text = fh.read(READ_LIMIT).decode("utf-8", errors="replace")
    except OSError:
        return False
    return any(marker in text for marker in MARKERS)


def seam_scripts(command, args, base):
    """The files a hook command runs or reads that are themselves seam scripts: a basename that matches NAME_RE, or a
    seam marker inside. An interpreter and any other file the command line merely names are not; a data file is listed
    only if its own name matches a seam script's (the basename rule is the same one `find` uses)."""
    return [c for c in _candidate_files(command, args, base)
            if NAME_RE.search(os.path.basename(c)) or _has_marker(c)]


def hook_files(settings, base):
    """Realpaths of every existing file named by any hook command in the parsed settings dict `settings`."""
    return {os.path.realpath(f) for _e, command, args in _hook_commands(settings)
            for f in _candidate_files(command, args, base)}


def find(paths, base=None):
    """Seam hooks configured in the settings files `paths`. Unreadable or non-JSON files are skipped.

    Returns a list of dicts: {file, event, command, args, reason} where reason is 'name' or 'content' and args is the
    hook's `args` list (or None), so a caller can tell two exec-form hooks that share a command apart.
    """
    base = base or os.getcwd()
    found = []
    for settings_path in paths:
        try:
            with open(settings_path, encoding="utf-8") as fh:
                settings = json.load(fh)
        except (OSError, ValueError, RecursionError):
            continue
        for event, command, args in _hook_commands(settings):
            reason = None
            named = " ".join([command] + [a for a in (args or []) if isinstance(a, str)])
            if NAME_RE.search(named):
                reason = "name"
            else:
                if seam_scripts(command, args, base):
                    reason = "content"
            if reason:
                found.append({"file": settings_path, "event": event, "command": command, "args": args, "reason": reason})
    return found


def candidate_scripts(paths, base=None):
    """Every file `find` may read to decide whether a hook is a seam hook: the existing files named by the commands
    of hooks whose own text does not already name a seam script. Sorted, so a caller can hash them as an input."""
    base = base or os.getcwd()
    out = set()
    for settings_path in paths:
        try:
            with open(settings_path, encoding="utf-8") as fh:
                settings = json.load(fh)
        except (OSError, ValueError, RecursionError):
            continue
        for _event, command, args in _hook_commands(settings):
            named = " ".join([command] + [a for a in (args or []) if isinstance(a, str)])
            if not NAME_RE.search(named):
                out.update(_candidate_files(command, args, base))
    return sorted(out)


def settings_paths(env, cwd, managed_path=None):
    """The settings files that can carry a hook, lowest to highest precedence. One file reached under two spellings
    (a symlinked cwd, a settings file symlinked to another) is listed once, by realpath, under its first spelling;
    a spelling of the managed file is listed only as the managed path. Hard links are distinct paths and stay listed:
    a rename edits one name only, so each needs its own edit (the managed check, by inode too, is the caller's)."""
    from .config import config_dir, managed_settings_path

    paths = [os.path.join(config_dir(env), "settings.json")]
    project = env.get("CLAUDE_PROJECT_DIR") or cwd
    if project:
        paths.append(os.path.join(project, ".claude", "settings.json"))
        paths.append(os.path.join(project, ".claude", "settings.local.json"))
    paths.append(managed_path if managed_path is not None else managed_settings_path())
    managed_real = os.path.realpath(paths[-1])
    seen, unique = set(), []
    for i, path in enumerate(paths):
        real = os.path.realpath(path)
        if real in seen or (real == managed_real and i < len(paths) - 1):
            continue  # a second spelling, or a spelling of the managed file (listed last, under its own name)
        seen.add(real)
        unique.append(path)
    return unique
