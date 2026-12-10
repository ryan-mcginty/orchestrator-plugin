"""Settings the plugin used to change and no longer does, and the one notice that asks the person about them.

Today's one migration is `autocompact-global`: older setups of this plugin offered to turn Claude Code's auto-compact
off for every session (`autoCompactEnabled: false` in the user settings). The plugin now holds auto-compaction off only
in orchestrator and seat sessions (`hooks/gate.sh block`), so a global `false` leaves every other session without it.
A person with that value is told until they revert it or keep it: a keep record under `<data dir>/migrations/` ends the
notice, and removing the record brings it back. The value is read, never written, here: the setup skill writes it.

Nothing here parses arguments or exits: `bin/orch-migrate` and the hooks do that.
"""
from __future__ import annotations

import datetime
import json
import os

from orchlib import config, sessionstate

IDENTS = ("autocompact-global",)
KEEP_DIR = "migrations"
SETUP_COMMAND = "/orchestrator:orchestrator-setup"


def _check(ident):
    if ident not in IDENTS:
        raise ValueError("unknown migration %r (known: %s)" % (ident, ", ".join(IDENTS)))


def _bool_key(path):
    data = config.load_json_object(path)
    value = data.get("autoCompactEnabled") if data is not None else None
    return value if isinstance(value, bool) else None


def autocompact_global(env):
    """(path, value) of the user's global `autoCompactEnabled`, or None when neither file sets it as a boolean: the
    user `settings.json` decides alone when it sets the key, else the legacy global config does. A managed, project or
    environment layer is not the user's to change and is not looked at here."""
    path = os.path.join(config.config_dir(env), "settings.json")
    value = _bool_key(path)
    if value is not None:
        return path, value
    path, value = config.global_autocompact(env)
    return (path, value) if value is not None else None


def _overridden(env, managed_path):
    """A layer the person cannot revert from their own settings already decides: the environment's switches, or a
    managed settings file that sets the key."""
    if config._truthy(env.get("DISABLE_AUTO_COMPACT")) or config._truthy(env.get("DISABLE_COMPACT")):
        return True
    managed = managed_path if managed_path is not None else config.managed_settings_path()
    return _bool_key(managed) is not None


def keep_path(data_dir, ident):
    _check(ident)
    return os.path.join(data_dir, KEEP_DIR, ident + ".keep")


def kept(data_dir, ident):
    """Whether a keep record exists; with no data dir there is nowhere one could be."""
    return bool(data_dir) and os.path.exists(keep_path(data_dir, ident))


def pending_found(env, data_dir, managed_path=None):
    """`(idents, found)`: the migrations that still need an answer, and the one `autocompact_global` read they came
    from. A caller that needs the file's path takes it from `found` instead of reading again: the file is rewritten
    while sessions start, so a second read can find it unreadable. `idents` is empty whenever `found` is None."""
    found = autocompact_global(env)
    if found is None or found[1] is not False or _overridden(env, managed_path):
        return [], found
    return ([] if kept(data_dir, "autocompact-global") else ["autocompact-global"]), found


def pending(env, data_dir, managed_path=None):
    """The migrations that still need an answer: the global value is `false`, nothing overrides it and no keep record
    exists. A revert ends it by changing the value, so there is no done-flag."""
    return pending_found(env, data_dir, managed_path)[0]


def notice(env, data_dir, managed_path=None, lead="orchestrator plugin: "):
    """The one-line notice while `autocompact-global` is pending, else None. The wording names the file found, so it
    never claims the setup wrote a value it only offered to write (or one in a file it never touches). `lead` begins
    the line: `orch-boot` passes its `-> `."""
    idents, found = pending_found(env, data_dir, managed_path)
    if "autocompact-global" not in idents or found is None:
        return None
    path = found[0]
    return ("%sauto-compact is off in your user settings (autoCompactEnabled is set to false in %s); a project's own "
            "settings can still turn it on. The plugin now holds it off only in orchestrator and seat sessions. To "
            "turn it back on for normal sessions, or to keep it off and stop this notice, run %s (step Auto-compact)."
            % (lead, path, SETUP_COMMAND))


def keep(data_dir, ident, seen_path, now):
    """Record that the person chose to keep the value; returns the record's path. Raises ValueError for an unknown
    ident and OSError when the record cannot be written."""
    path = keep_path(data_dir, ident)
    directory = os.path.dirname(path)
    if not sessionstate.safe_dir(directory):
        raise OSError("cannot use %s" % directory)
    stamp = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"at": stamp, "path": seen_path}, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def unkeep(data_dir, ident):
    """Remove the keep record; True when there was one. Raises OSError when it cannot be removed (the data dir's
    `migrations` is not a usable folder, or is read-only)."""
    try:
        os.remove(keep_path(data_dir, ident))
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True
