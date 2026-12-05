"""The one lookup of installed plugins and the skills they carry, and the plugin-skill names a profile's role map uses.

A skill from an installed marketplace plugin is portable: a shared profile names it `<plugin>:<skill>` in a role-map
item, with `<plugin>@<marketplace>` when the marketplace is known. Both `orch-prereqs --profile` and
`orch-profile-detect` use this module, so they agree on what "installed here" means.

Shapes (read from a real install): `<config dir>/plugins/installed_plugins.json` maps `<plugin>@<marketplace>` to a list
of entries `{scope, installPath, ...}`; `<config dir>/settings.json` carries `enabledPlugins`, `<plugin>@<marketplace>`
mapped to a bool. A plugin counts as installed here only through an entry with `scope: user` that is not disabled (an
absent `enabledPlugins` entry is enabled). No project-scope entry has been seen on a real install, so any other scope
reads as `other-scope` until its shape has been.
"""
from __future__ import annotations

import json
import os
import re

from . import config

PLUGIN_SKILL = re.compile(r"^([a-z0-9][a-z0-9-]*):([a-z][a-z0-9-]*)$")
BARE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_TICKS = re.compile(r"`([^`\n]+)`")
_MARKET = re.compile(r"^([a-z0-9][a-z0-9-]*)@([a-z0-9][a-z0-9._-]*)$")


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _installs(env):
    """{`<plugin>@<marketplace>`: [entry, ...]} from installed_plugins.json ({} when unreadable)."""
    data = _load(os.path.join(config.config_dir(env), "plugins", "installed_plugins.json"))
    plugins = data.get("plugins") if data else None
    if not isinstance(plugins, dict):
        return {}
    return {k: [e for e in v if isinstance(e, dict)] for k, v in plugins.items() if isinstance(v, list)}


def installs_readable(env):
    """True when `installed_plugins.json` is there and holds a plugins object: without it nothing can be said about
    which plugin skills are installed."""
    data = _load(os.path.join(config.config_dir(env), "plugins", "installed_plugins.json"))
    return bool(data) and isinstance(data.get("plugins"), dict)


def _enabled(env):
    data = _load(os.path.join(config.config_dir(env), "settings.json"))
    value = data.get("enabledPlugins") if data else None
    return value if isinstance(value, dict) else {}


def _skills_in(entry):
    root = os.path.join(str(entry.get("installPath") or ""), "skills")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    return [n for n in names if os.path.isfile(os.path.join(root, n, "SKILL.md"))]


def _matching(env, plugin, marketplace):
    installs = _installs(env)
    keys = [k for k in installs if k.partition("@")[0] == plugin and (marketplace is None or
                                                                       k.partition("@")[2] == marketplace)]
    return installs, keys


def _status(env, plugin, marketplace, holds, missing):
    """`ok` when an enabled user-scope install of `plugin` `holds(entry)`, else why not: `not-installed`,
    `other-scope` (installed, but not at user scope), `disabled`, or `missing` (installed here, without the thing)."""
    installs, keys = _matching(env, plugin, marketplace)
    if not keys:
        return "not-installed"
    enabled = _enabled(env)
    verdict = "other-scope"
    for key in keys:
        for entry in installs[key]:
            if entry.get("scope") != "user":
                continue
            if enabled.get(key) is False:
                verdict = "disabled" if verdict == "other-scope" else verdict
                continue
            if holds(entry):
                return "ok"
            verdict = missing
    return verdict


def skill_status(env, plugin, skill, marketplace=None):
    """`ok`, or why not: `not-installed`, `other-scope` (installed, but not at user scope), `disabled`, `no-skill`
    (the plugin is installed here but its folder has no such skill)."""
    return _status(env, plugin, marketplace, lambda entry: skill in _skills_in(entry), "no-skill")


def hook_status(env, plugin, relpath, marketplace=None):
    """`ok` when an enabled user-scope install of `plugin` holds the file `relpath` (a hook script), or why not:
    `not-installed`, `other-scope`, `disabled`, `no-file`."""
    return _status(env, plugin, marketplace,
                   lambda entry: os.path.isfile(os.path.join(str(entry.get("installPath") or ""), relpath)), "no-file")


def installed_skills(env):
    """[(plugin, skill)] for every enabled user-scope plugin, sorted."""
    installs = _installs(env)
    enabled = _enabled(env)
    out = set()
    for key, entries in installs.items():
        if enabled.get(key) is False:
            continue
        for entry in entries:
            if entry.get("scope") == "user":
                out.update((key.partition("@")[0], skill) for skill in _skills_in(entry))
    return sorted(out)


def _section(text, heading):
    match = re.search(r"^## %s[ \t]*\r?\n(.*?)(?=^## |\Z)" % re.escape(heading), text, re.M | re.S)
    return match.group(1) if match else ""


def _items(section):
    """The section's items, outside fences: a table row, or a bullet with its continuation lines, or a paragraph."""
    items, current, fenced = [], [], False

    def flush():
        if current:
            items.append("\n".join(current))
            current.clear()
    for raw in section.splitlines():
        line = raw.rstrip()
        if line.lstrip().startswith("```"):
            flush()
            fenced = not fenced
            continue
        if fenced:
            continue
        if not line.strip():
            flush()
        elif line.lstrip().startswith("|"):
            flush()
            items.append(line)
        elif re.match(r"^\s*[-*]\s", line) and not line.startswith("  "):
            flush()
            current.append(line)
        else:
            current.append(line)
    flush()
    return items


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return ""


def role_map_skills(path):
    """`role_map_skills_text` over a file ([] when it cannot be read)."""
    return role_map_skills_text(_read(path))


def role_map_bare_tokens(path):
    """`role_map_bare_tokens_text` over a file ([] when it cannot be read)."""
    return role_map_bare_tokens_text(_read(path))


def role_map_skills_text(text):
    """[(plugin, skill, marketplace or None)] for each backticked `<plugin>:<skill>` token in the `## Role map` section
    (outside fences), the marketplace being a `<plugin>@<marketplace>` token for that plugin in the same item."""
    out = []
    for item in _items(_section(text, "Role map")):
        ticks = [t.strip() for t in _TICKS.findall(item)]
        markets = {}
        for tick in ticks:
            found = _MARKET.match(tick)
            if found:
                markets[found.group(1)] = found.group(2)
        for tick in ticks:
            found = PLUGIN_SKILL.match(tick)
            if found:
                entry = (found.group(1), found.group(2), markets.get(found.group(1)))
                if entry not in out:
                    out.append(entry)
    return out


def role_map_bare_tokens_text(text):
    """The backticked bare words in the `## Role map` section (outside fences). A bare word cannot be told from a skill
    name by shape, so a caller reports one only when it equals a skill it knows."""
    out = []
    for item in _items(_section(text, "Role map")):
        for tick in _TICKS.findall(item):
            tick = tick.strip()
            if BARE.match(tick) and tick not in out:
                out.append(tick)
    return out
