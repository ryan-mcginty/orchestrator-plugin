"""What `orch-prereqs` checks, one function per prerequisite. Each prints `ok|missing|n/a <name> <hint>` through `line` and
installs nothing; the bin script owns usage and the exit status (always 0)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess

from . import config, ghrun, pluginskills, prsame

_SEAM = os.environ.get("ORCH_PREREQ_TIMEOUT", "").strip()  # a test seam; anything but whole seconds is ignored
TIMEOUT = 90  # `claude mcp list` health-checks every server and can be slow
try:
    if _SEAM.isdigit() and 0 < int(_SEAM) <= 86400:  # a day at most: a larger value overflows subprocess's timeout
        TIMEOUT = int(_SEAM)
except ValueError:  # "²" passes isdigit() but not int()
    pass


def installed_plugins(env):
    """Plugin names (without the @marketplace part) in the config dir's installed_plugins.json."""
    return {key.split("@", 1)[0] for key in config.installed_plugins(config.config_dir(env))}


def run(cmd, env):
    """The completed process, or None when the probe timed out or could not be run. Output is decoded leniently and the
    probe gets no stdin, so a noisy or stdin-reading tool can neither crash this script nor block it."""
    try:
        return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", env=env, timeout=TIMEOUT,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def line(status, name, hint):
    print("%s %s %s" % (status, name, hint))


def _version(found, env):
    """The CLI's version number, or None. A failed read never fails the check: no supported range is recorded."""
    proc = run([found, "--version"], env)
    if proc is None or proc.returncode != 0:
        return None
    match = re.search(r"\d+(?:\.\d+)+", proc.stdout)
    return match.group(0) if match else None


def check_superset(env, plugins):
    found = shutil.which("superset", path=env.get("PATH")) or shutil.which("paradev", path=env.get("PATH"))
    if not found:
        if "orchestrator-paradev" in plugins:
            line("missing", "superset", "the paradev preset is installed but neither superset nor paradev is on PATH; install the CLI")
        else:
            line("n/a", "superset", "only the paradev preset needs it")
        return
    name = os.path.basename(found)
    # `auth whoami` is the CLI's read-only login check; it exits 0 for a stored login and for an API key in the
    # environment alike, so this reads the status and never the output (which names the user).
    proc = run([found, "auth", "whoami"], env)
    if proc is None:
        line("missing", "superset", "`%s auth whoami` timed out or could not be run; run it yourself to check" % name)
    elif proc.returncode != 0:
        line("missing", "superset", "not logged in, or the login could not be verified; run: %s auth login" % name)
    else:
        version = _version(found, env)
        line("ok", "superset", "found %s%s" % (name, " " + version if version else ""))


def check_gh(env, runner=subprocess.run):
    if not ghrun.which_gh(env):
        line("missing", "gh", "install the GitHub CLI, then run: gh auth login")
        return
    proc, _ = ghrun.run_gh(runner, env, ["auth", "status"], TIMEOUT)
    if proc is None:
        line("missing", "gh", "`gh auth status` timed out or could not be run; run it yourself to check")
    elif proc.returncode == 0:
        line("ok", "gh", "authenticated")
    else:
        line("missing", "gh", "not authenticated; run: gh auth login")


def check_git(env, runner=subprocess.run):
    found = prsame.git_version(runner, env)
    if found is not None and found[:2] >= prsame.GIT_FLOOR:
        line("ok", "git", found[2])
        return
    line("missing", "git", "%d.%d or later is needed by orch-questions repin (found %s)"
         % (prsame.GIT_FLOOR + ("none" if found is None else found[2],)))


def check_superpowers(plugins):
    if "superpowers" in plugins:
        line("ok", "superpowers", "plugin installed")
    elif "orchestrator-superpowers" in plugins:
        line("missing", "superpowers", "the superpowers preset is installed but the superpowers plugin is not; install it")
    else:
        line("n/a", "superpowers", "only the superpowers preset needs it")


def profile_servers(path):
    """Names in the first fenced ```text block under `## Required MCP servers`; None if the section is absent."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    section = re.search(r"^## Required MCP servers[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not section:
        return None
    block = re.search(r"^```text[ \t]*\n(.*?)^```", section.group(1), re.M | re.S)
    if not block:
        return None
    return [n.strip() for n in block.group(1).splitlines() if n.strip() and not n.strip().startswith("#")]


def mcp_names(env):
    """Server names from `claude mcp list`, or None when claude is absent or fails."""
    claude = shutil.which("claude", path=env.get("PATH"))
    if not claude:
        return None
    proc = run([claude, "mcp", "list"], env)
    if proc is None or proc.returncode != 0:
        return None
    names = set()
    for raw in proc.stdout.splitlines():
        if ": " not in raw:
            continue
        name = raw.split(": ", 1)[0].strip()
        if name and not name.startswith("Checking"):
            names.add(name)
            names.add(name.rsplit(":", 1)[-1])  # a plugin-provided server is listed as plugin:<plugin>:<server>
    return names


def check_mcp(env, profile):
    try:
        servers = profile_servers(profile)
    except OSError as exc:
        line("missing", "profile", "cannot read %s (%s)" % (profile, exc.strerror))
        return
    except UnicodeDecodeError:
        line("missing", "profile", "cannot read %s (it is not UTF-8 text)" % profile)
        return
    if not servers:
        line("n/a", "mcp", "the profile lists no required MCP servers")
        return
    have = mcp_names(env)
    for name in servers:
        if have is None:
            line("missing", name, "not verified: `claude mcp list` is not on PATH, failed or timed out; run it yourself to check")
        elif name in have:
            line("ok", name, "configured")
        else:
            line("missing", name, "not in `claude mcp list`; add it with: claude mcp add")


def check_skills(env, profile):
    """One row per `<plugin>:<skill>` the profile's role map names. The lookup is the one the profile detector uses."""
    try:
        with open(profile, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError):
        return  # check_mcp has already said the profile cannot be read
    for plugin, skill, market in pluginskills.role_map_skills_text(text):
        name = "skill:%s:%s" % (plugin, skill)
        status = pluginskills.skill_status(env, plugin, skill, market)
        if status == "ok":
            line("ok", name, "plugin skill installed")
        elif status == "not-installed":
            if market:
                line("missing", name, "plugin %s is not installed; run: claude plugin install %s@%s" % (plugin, plugin, market))
            else:
                line("missing", name, "plugin %s is not installed (the profile does not name its marketplace)" % plugin)
        elif status == "other-scope":
            line("missing", name, "plugin %s is installed for another scope; install it at user scope" % plugin)
        elif status == "disabled":
            line("missing", name, "plugin %s is installed but disabled; enable it" % plugin)
        else:
            line("missing", name, "plugin %s is installed but has no skill %s" % (plugin, skill))
