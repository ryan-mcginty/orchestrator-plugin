#!/usr/bin/env python3
"""Compare a config dir's settings.json before and after tools/acceptance.sh installed and uninstalled this
marketplace's plugins.

    acceptance-settings-compare.py <before settings.json> <after settings.json> <@marketplace suffix>

A missing file reads as `{}`. Exit 0 equal, 1 a difference, 2 an unreadable file. Rules, in order:
  - `pluginConfigs` keys for this marketplace may be added or removed (printed as INFO); one that stayed and changed is
    a DIFF.
  - `enabledPlugins` and `extraKnownMarketplaces` absent on one side and an empty object on the other are equal: an
    uninstall leaves them as empty objects, so a config dir that had no settings.json ends with both.
  - An `enabledPlugins` entry for this marketplace's plugins, or an `extraKnownMarketplaces` entry for this
    marketplace, that is in the after file and was not in the before file survived the uninstall: a DIFF with its own
    message.
  - Anything else is compared as parsed JSON.
"""
import json
import os
import sys

EMPTY_OK = ("enabledPlugins", "extraKnownMarketplaces")


def load(path):
    if path.endswith("/settings.json") and not os.path.exists(path):
        return {}
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:
        print("unreadable %s: %s" % (path, e))
        sys.exit(2)


def split(d, suffix):
    """(the settings without this marketplace's option values and without empty-object keys, those option values)"""
    d = dict(d)
    opts = d.get("pluginConfigs")
    own = {}
    if isinstance(opts, dict):
        opts = dict(opts)
        own = {k: opts.pop(k) for k in list(opts) if k.endswith(suffix)}
        if opts:
            d["pluginConfigs"] = opts
        else:
            d.pop("pluginConfigs")
    for key in EMPTY_OK:
        if d.get(key) == {}:
            d.pop(key)
    return d, own


def survivors(before, after, suffix):
    """Entries naming this marketplace that are in `after` and were not in `before`."""
    marketplace = suffix[1:]
    found = []
    plugins, was = after.get("enabledPlugins"), before.get("enabledPlugins")
    if isinstance(plugins, dict):
        found += ["enabledPlugins: %s" % k for k in sorted(plugins)
                  if k.endswith(suffix) and not (isinstance(was, dict) and k in was)]
    markets, was = after.get("extraKnownMarketplaces"), before.get("extraKnownMarketplaces")
    if isinstance(markets, dict) and marketplace in markets and not (isinstance(was, dict) and marketplace in was):
        found.append("extraKnownMarketplaces: %s" % marketplace)
    return found


def main(argv):
    before, after, suffix = load(argv[0]), load(argv[1]), argv[2]
    left = survivors(before, after, suffix)
    if left:
        print("DIFF this marketplace's entries survived the uninstall: %s" % ", ".join(left))
        return 1
    b, bo = split(before, suffix)
    a, ao = split(after, suffix)
    added = sorted(set(ao) - set(bo))
    if added:
        print("INFO option values left for this marketplace's plugins: %s" % ", ".join(added))
    removed = sorted(set(bo) - set(ao))
    if removed:
        print("INFO option values removed for this marketplace's plugins: %s" % ", ".join(removed))
    changed = sorted(k for k in bo if k in ao and ao[k] != bo[k])
    if changed:
        print("DIFF existing option values changed: %s" % ", ".join(changed))
        return 1
    if a != b:
        keys = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        print("DIFF top-level keys changed: %s" % ", ".join(keys))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
