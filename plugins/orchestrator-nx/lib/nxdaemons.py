"""Find the user's Nx daemons, judge which sit idle, and stop those with SIGTERM.

A daemon is idle when no Nx command has talked to it for N minutes. Its own files say so: `d/daemon.log` in the
workspace's Nx data folder logs every connection a client opens and closes, and `d/server-process.json` names its pid.
Anything unreadable means "leave it running". The only signal is SIGTERM, once, and it is the last step after a second
reading of everything (`stop`): a client that connects in between is the one case no check can exclude, and Nx handles
it by starting a new daemon or, with a message in flight, by running without one. A worktree Nx turns its daemon off in
stays so until its `d/disabled` marker is deleted (docs/platform-notes.md § Nx's daemon stop and reconnect).

`ps` and `lsof` are found on PATH, never by absolute path: the tests and a scratch run put a wrapper there.
No option parsing and no `sys.exit` here: `bin/orch-nx-lane` parses the options and passes plain values.
"""
from __future__ import annotations

import collections
import io
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

import nxtargets

# idle is whole minutes or None; keep is "" when the daemon may be stopped, else the reason it is not; size is the
# log's size as the judgement read it (None when it was not read).
Daemon = collections.namedtuple("Daemon", "pid root idle keep size")

DAEMON_ARGV = re.compile(r"/node_modules/nx/(dist/)?src/daemon/server/start\.js( |$)")
LINE = re.compile(
    r"^\[NX v[^\]\n]*Daemon Server\] - (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) - "
    r"(?:(Closed|Established) a connection\. Number of open connections: (\d{1,9})|(Started listening on:))",
    re.M)
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069\ufeff]")
SURROGATE = re.compile("[\ud800-\udfff]")  # a name's undecodable bytes; UTF-8 cannot write them
ETIME = re.compile(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d\d)$")
MIN_MINUTES, MAX_MINUTES = 5, 1440
WHOLE = re.compile(r"[0-9]+")  # ASCII only: str.isdigit() also takes digits int() refuses
SETTING = re.compile(r"([0-9]+)(\.[0-9]+)?")  # the option's number as the hook passes it
HOOK_DELAY = 20  # seconds: the hook starts a sweep before its Bash call runs; a call that works elsewhere shows itself
LOG_LINES = 1000
FIRST_READ, MAX_READ = 256 * 1024, 8 * 1024 * 1024
PROCESS_CAP = 64 * 1024  # a real process file is a few hundred bytes
LSOF_ARGS = ["lsof", "-b", "-w", "-a", "-d", "cwd", "-Fpn"]
LSOF_TIMEOUT = 10


def etime_minutes(text):
    """`ps` etime (`[[dd-]hh:]mm:ss`) as whole minutes, or None when it is not that."""
    m = ETIME.match(text.strip())
    if not m:
        return None
    days, hours, minutes, _seconds = m.groups()
    return (int(days or 0) * 24 + int(hours or 0)) * 60 + int(minutes)


def _time(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ" if "." in text else "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc)


def last_use(text, now):
    """(idle minutes, open connections) from the last connection or start line of `text`, or (None, None) when it holds
    none. A start line is a new daemon life, so it resets the count to 0. Other lines (a file edit logs some) are not
    use. `now` is an aware UTC datetime; a line in the future gives a negative idle."""
    found = list(LINE.finditer(text))
    if not found:
        return None, None
    last = found[-1]
    try:
        when = _time(last.group(1))
    except ValueError:
        return None, None
    open_now = int(last.group(3)) if last.group(3) is not None else 0
    return int((now - when).total_seconds() // 60), open_now


def _open_regular(path):
    """(binary file, its fstat) for a regular file, else OSError. A workspace names these paths, so the open must not
    block on a FIFO, and nothing but a regular file is read."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        got = os.fstat(fd)
        if not stat.S_ISREG(got.st_mode):
            raise OSError("not a regular file")
        return os.fdopen(fd, "rb"), got
    except BaseException:
        os.close(fd)
        raise


def _read_capped(path, cap):
    """The bytes of a regular file of at most `cap` bytes; None for a larger one; OSError when it cannot be read."""
    fh, _got = _open_regular(path)
    with fh:
        data = fh.read(cap + 1)
    return data if len(data) <= cap else None


def read_log(path):
    """(text, size) of the log's end, reading further back in steps until a line of use is found; None when it cannot be
    read. `size` is `fstat` of the open file, taken before any read of its tail."""
    try:
        fh, got = _open_regular(path)
        with fh:
            size = got.st_size
            step = FIRST_READ
            while True:
                start = max(0, size - step)
                fh.seek(start)
                data = fh.read(size - start)
                text = data.decode("utf-8", "replace")
                if start and "\n" in text:
                    text = text.split("\n", 1)[1]  # the first line is cut
                if LINE.search(text) or start == 0 or step >= MAX_READ:
                    return text, size
                step *= 2
    except OSError:
        return None


def log_path(root):
    return os.path.join(root, ".nx", "workspace-data", "d", "daemon.log")


def clean(text):
    """`text` with control characters (a newline, an escape) removed and surrogates replaced: a folder name is printed
    and logged, a name holding a newline must not read as a second line of output, and every name must be writable."""
    return SURROGATE.sub("?", CONTROL.sub("", text))


def _inside(path, root):
    """True when `path` is `root` or below it, by realpath and whole components."""
    if not path or not root:
        return False
    real, base = os.path.realpath(path), os.path.realpath(root).rstrip(os.sep)
    return real == base or real.startswith(base + os.sep)


def _names_pid(root, pid):
    try:
        data = _read_capped(os.path.join(root, ".nx", "workspace-data", "d", "server-process.json"), PROCESS_CAP)
        return data is not None and json.loads(data.decode("utf-8", "replace")).get("processId") == pid
    except (OSError, ValueError, AttributeError):
        return False


def _runs_nx(argv):
    return any(nxtargets.is_nx(w) for w in nxtargets.words(argv))


def judge(limit, now, rows, cwds, here=""):
    """One Daemon per daemon row. `rows` is {pid: (age minutes or None, argv)}, `cwds` {pid: folder}, `here` a folder
    whose own workspace is kept. A daemon whose judgement raises is kept: one workspace's files never end the run for
    the others."""
    nx_rows = {pid: argv for pid, (_age, argv) in rows.items()
               if not DAEMON_ARGV.search(argv) and _runs_nx(argv)}
    unplaced = sorted(pid for pid in nx_rows if not cwds.get(pid))
    out = []
    for pid in sorted(rows):
        age, argv = rows[pid]
        if not DAEMON_ARGV.search(argv):
            continue
        try:
            out.append(_judge_one(pid, age, limit, now, nx_rows, unplaced, cwds, here))
        except Exception:  # anything unforeseen means "leave it running"
            out.append(Daemon(pid, "", None, "it cannot be judged", None))
    return out


def _judge_one(pid, age, limit, now, nx_rows, unplaced, cwds, here):
    """The Daemon for one daemon row. The rules apply in this order and the first that holds sets `keep`."""
    if not cwds.get(pid):
        return Daemon(pid, "", None, "its folder cannot be read", None)
    root = os.path.realpath(cwds[pid])
    if not _names_pid(root, pid):
        return Daemon(pid, root, None, "its process file does not name it", None)
    got = read_log(log_path(root))
    idle = open_now = None
    size = None
    if got is not None:
        size = got[1]
        idle, open_now = last_use(got[0], now)
    if idle is None:
        return Daemon(pid, root, None, "its log cannot be read", size)
    keep = ""
    if open_now > 0:
        keep = "a command is connected"
    elif any(_inside(cwds[p], root) for p in nx_rows if cwds.get(p)):
        keep = "Nx is running in the worktree"
    elif unplaced:
        keep = "Nx process %d cannot be placed" % unplaced[0]
    elif _inside(here, root):
        keep = "the session that started this sweep works here"
    elif age is None:
        keep = "its age cannot be read"
    elif age < limit:
        keep = "started %d min ago" % age
    elif idle < limit:
        keep = "used %d min ago" % idle
    return Daemon(pid, root, idle, keep, size)


def _cwds_from_lsof(pids):
    """{pid: folder} from one lsof; {} when it fails. The `-Fpn` output is a `p<pid>` line, then its `n<path>`. A copy of
    the batched probe in the core's lib/orchlib/procs.py (plugins install separately, so it is not imported)."""
    try:
        res = subprocess.run(LSOF_ARGS + ["-p", ",".join(str(p) for p in pids)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=LSOF_TIMEOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    out = res.stdout.decode("utf-8", "replace")
    if res.returncode != 0 and not out.strip():
        return {}  # exit 1 with output is normal for lsof
    cwds, pid = {}, None
    for line in out.splitlines():
        if line.startswith("p"):
            pid = int(line[1:]) if line[1:].isdigit() else None
        elif line.startswith("n") and pid is not None and pid not in cwds and line[1:].startswith("/"):
            cwds[pid] = line[1:]
    return cwds


def probe():
    """(rows, cwds) for this user's processes, or None when `ps` fails. Folders are read for the daemon rows and the
    rows that run Nx only."""
    table = nxtargets.ps_lines(["-ww", "-U", str(os.getuid()), "-o", "pid=,etime=,args="])
    if table is None:
        return None
    rows = {}
    for pid, rest in table.items():
        parts = rest.split(None, 1)
        if len(parts) == 2:
            rows[pid] = (etime_minutes(parts[0]), parts[1])
    wanted = [pid for pid, (_age, argv) in rows.items() if DAEMON_ARGV.search(argv) or _runs_nx(argv)]
    cwds = {}
    if os.path.isdir("/proc/self"):
        for pid in wanted:
            try:
                cwds[pid] = os.readlink("/proc/%d/cwd" % pid)
            except OSError:
                pass
    elif wanted:
        cwds = _cwds_from_lsof(wanted)
    return rows, cwds


def stop(daemon, limit, now, probe=probe, here="", kill=os.kill):
    """Judge `daemon`'s pid again from a fresh `probe()`, and signal it only when it still may be stopped. The last check
    before the signal compares the log's size with the one that judgement read: a client that connected since logs a line.
    Returns "stopped", the reason it was not, "already gone" or "the process list cannot be read"."""
    got = probe()
    if got is None:
        return "the process list cannot be read"
    rows, cwds = got
    again = [d for d in judge(limit, now, rows, cwds, here) if d.pid == daemon.pid]
    if not again:
        return "already gone"
    d = again[0]
    if d.keep:
        return d.keep
    if daemon.root and d.root != daemon.root:
        return "it is not the daemon that was judged"
    try:
        moved = os.stat(log_path(d.root)).st_size != d.size
    except OSError:
        moved = True
    if moved:
        return "its log moved"
    try:
        kill(d.pid, signal.SIGTERM)
    except ProcessLookupError:
        return "already gone"
    except OSError as exc:
        return "cannot be signalled (%s)" % exc.strerror
    return "stopped"


def _minutes(text):
    """A whole number from 5 to 1440, else None."""
    if not WHOLE.fullmatch(text):
        return None
    whole = text.lstrip("0")
    if len(whole) > len(str(MAX_MINUTES)):  # int() refuses very long numbers on newer Pythons
        return None
    value = int(whole or "0")
    return value if MIN_MINUTES <= value <= MAX_MINUTES else None


def _bad_minutes(text):
    text = clean(text)
    if len(text) > 20:
        text = text[:20] + "..."
    sys.stderr.write("orch-nx-lane: --idle-minutes needs a whole number from %d to %d, got '%s'\n"
                     % (MIN_MINUTES, MAX_MINUTES, text))
    return 2


def _no_list():
    sys.stderr.write("orch-nx-lane: the process list cannot be read; nothing was judged\n")
    return 3


def main_daemons(args):
    """`args` = [minutes]. Prints one line per daemon; signals nothing."""
    try:
        limit = _minutes(args[0] if args else "")
        if limit is None:
            return _bad_minutes(args[0] if args else "")
        got = probe()
        if got is None:
            return _no_list()
        found = judge(limit, datetime.now(timezone.utc), got[0], got[1])
        if not found:
            print("no Nx daemon is running")
        for d in found:
            print("%d idle=%sm %s %s" % (d.pid, "?" if d.idle is None else d.idle,
                                         "keep: " + d.keep if d.keep else "would stop", clean(d.root)))
        return 0
    except Exception as exc:  # a report command never shows a traceback
        sys.stderr.write("orch-nx-lane: internal error (%s: %s)\n" % (type(exc).__name__, exc))
        return 3


def _raw_minutes(text):
    """The hook's raw setting as whole minutes: any value above 0 is rounded down and clamped to 5..1440. None for off
    (0, or anything but digits with at most one fraction)."""
    m = SETTING.fullmatch(text.strip())
    if not m or not m.group(0).strip("0."):
        return None
    whole = m.group(1).lstrip("0")
    if len(whole) > len(str(MAX_MINUTES)):  # int() refuses very long numbers on newer Pythons
        return MAX_MINUTES
    return max(MIN_MINUTES, min(MAX_MINUTES, int(whole or "0")))


def _append_log(path, now, d):
    """One line per stop, the file kept to its last LOG_LINES lines. The file is written whole under a new owner-only
    temp name and renamed over the log: a link planted at the log's name is replaced, never written through, and the
    paths it records are not readable by other users. A log that cannot be written is not an error."""
    line = "%s stopped pid=%d idle=%dm %s\n" % (now.strftime("%Y-%m-%dT%H:%M:%SZ"), d.pid, d.idle, clean(d.root))
    tmp = None
    try:
        try:
            data = _read_capped(path, MAX_READ) or b""  # over the cap counts as empty
        except OSError:
            data = b""
        lines = io.StringIO(data.decode("utf-8", "replace"), newline=None).readlines()
        lines = (lines + [line])[-LOG_LINES:]
        fd, tmp = tempfile.mkstemp(prefix=".nx-idle-stops.", dir=os.path.dirname(path) or ".")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        os.replace(tmp, path)
        tmp = None
    except OSError:
        pass
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


def main_sweep(args, sleep=time.sleep):
    """`args` = [minutes, hook folder or "", log path or ""]. Stops each daemon that may be stopped."""
    try:
        minutes, hook, logfile = (list(args) + ["", "", ""])[:3]
        if hook:
            limit = _raw_minutes(minutes)
            if limit is None:
                return 0
            sleep(HOOK_DELAY)
        else:
            limit = _minutes(minutes)
            if limit is None:
                return _bad_minutes(minutes)
        got = probe()
        if got is None:
            return _no_list()
        now = datetime.now(timezone.utc)
        for d in judge(limit, now, got[0], got[1], hook):
            if d.keep:
                continue
            if stop(d, limit, now, probe=probe, here=hook) == "stopped" and logfile:
                _append_log(logfile, now, d)
        return 0
    except Exception as exc:  # a hook-started sweep never shows a traceback
        sys.stderr.write("orch-nx-lane: internal error (%s: %s)\n" % (type(exc).__name__, exc))
        return 3
