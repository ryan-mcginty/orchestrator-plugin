"""Whether the plugin a script runs from is older than the one installed: a running session keeps the version it
started on, and nothing in its own tool output says an update was installed beside it.

The running version is the `<marketplace>/<plugin>/<version>` tail of the plugin root, found under a `cache` folder;
the installed one is the user-scope entry for `<plugin>@<marketplace>` in the config dir's installed_plugins.json.
Advisory: every miss (a checkout, a missing or odd file, no entry) is None, never an error.
"""
import json
import os

from orchlib import config

REFERENCE = "orchestrator references/plugin-update.md"


def running(plugin_root):
    """(plugin, marketplace, version) from a plugin cache path `.../cache/<marketplace>/<plugin>/<version>`, else None."""
    parts = os.path.normpath(plugin_root).split(os.sep)
    if len(parts) < 4 or parts[-4] != "cache" or not all(parts[-3:]):
        return None
    return parts[-2], parts[-3], parts[-1]


def installed_version(env, plugin, marketplace):
    """The user-scope version of `<plugin>@<marketplace>` in installed_plugins.json, or None."""
    path = os.path.join(config.config_dir(env), "plugins", "installed_plugins.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    plugins = data.get("plugins") if isinstance(data, dict) else None
    entries = plugins.get("%s@%s" % (plugin, marketplace)) if isinstance(plugins, dict) else None
    for item in entries if isinstance(entries, list) else []:
        if isinstance(item, dict) and item.get("scope") == "user" and isinstance(item.get("version"), str):
            return item["version"] or None
    return None


def notice(plugin_root, env):
    """The `->` line when the installed version differs from the running one, else None."""
    try:
        found = running(plugin_root)
        if found is None:
            return None
        plugin, marketplace, version = found
        installed = installed_version(env, plugin, marketplace)
        if installed is None or installed == version:
            return None
        return ("-> plugin %s %s is running, %s is installed: re-seat at the next boundary to load it (%s)"
                % (plugin, version, installed, REFERENCE))
    except Exception:  # advisory: no failure here may change a caller's output or exit code
        return None
