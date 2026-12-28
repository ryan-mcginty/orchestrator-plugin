"""Per-PR state for orch-pr-watch: an explicit baseline, each reader's last read, the watcher's record and heartbeat,
and a log of every printed line. One JSON file and one log per PR under `<home>/<owner>/<repo>/`.

Every write takes the lock (the records lock when a records folder was given, else a lock file in the home), loads the
file, changes it and lands by temp file + os.replace. A file that can't be read is a ValueError, never a silent reset:
resetting would forget an unhandled review.
"""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import tempfile
from contextlib import contextmanager

from . import address, pointer, private


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch(text):
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()


def epoch_or_none(text):
    """`epoch(text)`, or None when `text` is not a timestamp of that form."""
    try:
        return epoch(text)
    except (ValueError, TypeError):
        return None


def age(seconds):
    s = max(0, int(seconds))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= size:
            return "%d%s" % (s // size, unit)
    return "%ds" % s


def pid_alive(pid):
    """A live process answers `kill -0`; one owned by another user raises PermissionError and is alive too."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, OSError, OverflowError):
        return False
    return True


def state_home(args_dir, args_state_dir, data_dir, env, script):
    """(home, records or None): `--state-dir`, else `<--dir>/watch` (the folder must exist), else the plugin data
    dir's `pr-watch`. ValueError, naming `--state-dir`, when none can be found."""
    if args_state_dir:
        return os.path.abspath(args_state_dir), None
    if args_dir:
        if not os.path.isdir(args_dir):
            raise ValueError("--dir is not a directory: %s" % args_dir)
        return os.path.join(args_dir, "watch"), args_dir
    found = pointer.data_dir_for(data_dir, env, script)
    if found:
        return os.path.join(found, "pr-watch"), None
    raise ValueError("cannot locate a state home; pass --state-dir <dir> (or --dir <records>)")


@contextmanager
def _flock(path):
    private.make_dirs(os.path.dirname(path))
    fd = private.open_lock(path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class Store:
    def __init__(self, home, records, repo, n):
        owner, name = repo.lower().split("/", 1)
        self.home, self.records, self.key = home, records, "%s/%s#%d" % (owner, name, n)
        folder = os.path.join(home, owner, name)
        self.path = os.path.join(folder, "pr-%d.json" % n)
        self.log_path = os.path.join(folder, "pr-%d.log" % n)

    def _lock(self):
        return address.locked(self.records) if self.records else _flock(os.path.join(self.home, "pr-watch.lock"))

    def _empty(self):
        return {"pr": self.key, "baseline": None, "readers": {}, "watch": None}

    def load(self):
        try:
            with open(self.path) as fh:
                text = fh.read()
        except FileNotFoundError:
            return self._empty()
        except OSError as exc:
            raise ValueError("cannot read %s: %s" % (self.path, exc.strerror))
        try:
            state = json.loads(text)
        except (ValueError, RecursionError):
            raise ValueError("%s is not JSON; left as it is (remove it to start over)" % self.path)
        if not isinstance(state, dict) or state.get("pr") != self.key:
            raise ValueError("%s is not the state of %s; left as it is" % (self.path, self.key))
        for key, empty in (("baseline", None), ("readers", {}), ("watch", None)):
            state.setdefault(key, empty)
        return state

    def _update(self, change):
        with self._lock():
            state = self.load()
            result = change(state)
            private.make_dirs(os.path.dirname(self.path))
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path), prefix="pr-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as fh:
                    json.dump(state, fh, indent=1)
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return result

    def arm(self, head, review_ids, last_comment_id, red, now, red_keys=None, base_tip=None):
        """`red` holds the red check names, which an older plugin reads; `red_keys` the red checks' dedupe keys, which
        `prwatch.evaluate` compares instead when present, so two checks that share a name are two entries. A key is one
        entry for all of its legs and re-runs: a key red at arm time does not fire again. None writes a baseline with
        names only, read by name. `base_tip` is the base ref's tip oid, which `prwatch.evaluate` compares to fire BASE;
        None (a null base ref) writes none, and a baseline with none never fires BASE."""
        def change(st):
            st["baseline"] = {"head": head, "armed_at": iso(now), "review_ids": sorted(review_ids),
                              "last_comment_id": last_comment_id, "red": sorted(red)}
            if red_keys is not None:
                st["baseline"]["red_keys"] = sorted(list(k) for k in red_keys)
            if base_tip:
                st["baseline"]["base_tip"] = base_tip
        self._update(change)

    def record_read(self, reader, fields, now):
        def change(st):
            prev = st["readers"].get(reader)
            st["readers"][reader] = {"at": iso(now), "fields": fields}
            return prev
        return self._update(change)

    def watch_started(self, pid, head, now, next_due, until="any", since=None):
        def change(st):
            prev = st["watch"]
            st["watch"] = {"pid": pid, "head": head, "started": iso(now), "last_read": iso(now),
                           "next_due": iso(next_due), "exited": None, "trigger": None, "until": until, "since": since}
            return prev
        return self._update(change)

    def heartbeat(self, pid, now, next_due):
        def change(st):
            if st["watch"] and st["watch"]["pid"] == pid:
                st["watch"].update({"last_read": iso(now), "next_due": iso(next_due)})
        self._update(change)

    def watch_exited(self, pid, trigger, now):
        """Records the exit only when the record is this process's: a second watcher's record is never overwritten."""
        def change(st):
            if st["watch"] and st["watch"]["pid"] == pid:
                st["watch"].update({"exited": iso(now), "trigger": trigger})
        self._update(change)

    def log(self, lines, now):
        with self._lock():
            private.make_dirs(os.path.dirname(self.log_path))
            with os.fdopen(private.open_append(self.log_path), "a") as fh:
                for line in lines:
                    fh.write("%s %s\n" % (iso(now), line))


def is_post_readiness(view):
    """True for a live `--until any` watcher (`running 3m`); a CI or review wait (`running green 3m`) watches nothing
    after readiness."""
    words = view.split()
    return bool(words) and words[0] == "running" and not (len(words) > 2 and words[1] in ("green", "review"))


def watch_view(record, now, alive):
    """(text, flag or None) for line 1's `watch=` field. `running` needs a live pid AND a fresh heartbeat: a pid alone
    survives a reboot (reused) and a hung loop. No record reads `unrecorded`, not `none`: it means no `orch-pr-watch
    --watch` record exists to read (none was armed, or it was armed without `--dir` and wrote under the plugin data
    dir, or the PR's own skill runs a watcher this command never sees), not that nothing is running."""
    if not record:
        return "unrecorded", None
    if record.get("exited"):
        return "exited %s %s ago" % (record.get("trigger") or "UNKNOWN", age(now - epoch(record["exited"]))), None
    if not alive:
        return "exited UNKNOWN %s ago" % age(now - epoch(record["last_read"])), None
    if now <= epoch(record["next_due"]):
        mode = record.get("until") or "any"  # a record from before the modes were recorded is a post-readiness watch
        pin = " since=%s" % record["since"] if record.get("since") else ""  # a review wait pinned by `--since`
        return "running %s%s" % ("" if mode == "any" else mode + pin + " ", age(now - epoch(record["started"]))), None
    text = "silent %s" % age(now - epoch(record["last_read"]))
    return text, "watch=" + text
