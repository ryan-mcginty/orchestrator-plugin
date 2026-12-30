"""One batched process probe for the check-in: every process's cwd, age and argv, and a classification of them by
ancestry from a seat's Claude process.

The cwd probe is a second copy, batched, of `holder_cwd` in `bin/orch-lane` (that one asks about one pid; this one asks
about all of them). A third copy, batched, is `_cwds_from_lsof` in the orchestrator-nx preset's `lib/nxdaemons.py` (the
presets install separately, so it cannot import this one). Change all three together.

Probe: on Linux `/proc/<pid>/cwd` for every pid (own uid; unreadable ones skipped), else ONE `lsof -a -d cwd -Fpn`
(exit 1 with output is normal for lsof). Then ONE `ps -A -o pid=,ppid=,etime=,lstart=,args=` run under `LC_ALL=C
TZ=UTC`, the same environment the session-state hook records `pid_start` under, so a zone or locale change never reads
as a new process. Nothing here defaults to a healthy value: a failed probe says so (`cwd_ok`, `ps_ok`).
"""
import os
import re
import subprocess

from orchlib import aliases, sessionstate

PS_ENV = {"LC_ALL": "C", "TZ": "UTC"}
_PS_ARGS = ["ps", "-A", "-ww", "-o", "pid=,ppid=,etime=,lstart=,args="]
_LSOF_ARGS = ["lsof", "-b", "-w", "-a", "-d", "cwd", "-Fpn"]
_TIMEOUT = 30

_PS_ROW = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\w{3} \w{3} +\d{1,2} \d\d:\d\d:\d\d \d{4})(?:\s+(.*))?$")
_MAX_SKIPPED = 0.2  # more than this share of non-empty `ps` lines unparsed: the format changed, `ps_ok` is False
_ARGV_CAP = 65536  # `tool_argv` does not look into a longer argv
_BAD_CWD_SUFFIX = re.compile(r"\s\((?:readlink:[^)]*|deleted)\)$")
_ETIME = re.compile(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d\d)$")
_SHELLS = ("zsh", "bash", "sh", "fish")
# The Claude Code Bash tool runs `<shell> -c source <config>/shell-snapshots/<snapshot> ... && eval '<command>' <
# /dev/null && pwd -P >| <file>`.
_PREAMBLE = re.compile(r"^(?:\S*/)?(?:zsh|bash|sh|fish)\s+-c\s+source\s+\S*shell-snapshots/\S+")
_EVAL = "&& eval '"
_TAIL = re.compile(r"'\s*<\s*/dev/null(?:\s*&&\s*pwd\s+-P\s*>\|?\s*\S+)?\s*$")
_TAIL_WINDOW = 300
_HEAD_WINDOW = 1024
_INFRA_WINDOW_S = 60


class Snapshot(object):
    """`procs`: list of {"pid", "ppid", "etime_s", "start", "argv", "cwd"} (`cwd` None when unreadable). `argv` and
    `cwd` have control characters, ANSI sequences and bidi marks removed, so a printer need not strip them again.
    `cwd_ok` False when the cwd probe failed; True means a probe ran, NOT that every cwd is known: on Linux it is
    the own-uid view of /proc, so other users' processes have `cwd` None. `ps_ok` False when `ps` failed, lacks the
    caller's own pid, or most of its rows did not parse. `classify` does not check that the seat's pid is still the
    seat: the caller gates it on `proc_state(...) == "alive"` first. An executable path with a space in it is not
    recognised by name (argv is split on whitespace)."""

    def __init__(self, procs, cwd_ok, ps_ok):
        self.procs = procs
        self.cwd_ok = cwd_ok
        self.ps_ok = ps_ok


def _clean(text):
    """Control characters, ANSI escapes and bidi marks removed (the pattern of the hook's sanitiser), not truncated."""
    return sessionstate._CONTROL.sub("", sessionstate._ANSI.sub("", text))


def _clean_cwd(value):
    """An absolute path, or None: a relative value, an lsof error text or a deleted directory is unknown."""
    value = _clean(value)
    if not value.startswith("/") or _BAD_CWD_SUFFIX.search(value):
        return None
    return value


def parse_etime(text):
    """`[[dd-]hh:]mm:ss` -> seconds. ValueError on anything else."""
    match = _ETIME.match(text.strip()) if isinstance(text, str) else None
    if not match:
        raise ValueError("not an etime: %r" % (text,))
    days, hours, minutes, seconds = match.groups()
    return ((int(days or 0) * 24 + int(hours or 0)) * 60 + int(minutes)) * 60 + int(seconds)


def in_tree(path, root):
    """True when `path` is `root` or inside it, by realpath and whole path components."""
    if not path or not root:
        return False
    return _in_real(os.path.realpath(path), os.path.realpath(root))


def _in_real(real_path, real_root):
    return real_path == real_root or real_path.startswith(real_root.rstrip(os.sep) + os.sep)


def parse_lsof(text):
    """`lsof -Fpn` output -> {pid: cwd}."""
    cwds = {}
    pid = None
    seen = set()
    for line in text.splitlines():
        if line.startswith("p"):
            pid = int(line[1:]) if line[1:].isdigit() else None
        elif line.startswith("n") and pid is not None and pid not in seen:
            seen.add(pid)  # the first `n` after a `p` only
            cwd = _clean_cwd(line[1:])
            if cwd is not None:
                cwds[pid] = cwd
    return cwds


def parse_ps(text, cwds=None):
    """`ps` rows -> procs. A row that does not parse, or repeats a pid, is skipped."""
    return _parse_ps(text, cwds)[0]


def _parse_ps(text, cwds):
    """(procs, share of non-empty lines skipped)."""
    cwds = cwds or {}
    procs = []
    seen = set()
    lines = skipped = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        lines += 1
        match = _PS_ROW.match(line)
        etime_s = None
        if match:
            try:
                etime_s = parse_etime(match.group(3))
            except ValueError:
                pass
        if etime_s is None or int(match.group(1)) in seen:
            skipped += 1
            continue
        pid = int(match.group(1))
        seen.add(pid)
        cwd = cwds.get(pid)
        procs.append({"pid": pid, "ppid": int(match.group(2)), "etime_s": etime_s, "start": match.group(4),
                      "argv": _clean(match.group(5) or "").strip(), "cwd": _clean_cwd(cwd) if cwd else None})
    return procs, (float(skipped) / lines if lines else 0.0)


def _proc_cwds(proc_root):
    """{pid: cwd} from /proc, or None when /proc is not readable here."""
    try:
        names = os.listdir(proc_root)
    except OSError:
        return None
    cwds = {}
    for name in names:
        if not name.isdigit():
            continue
        try:
            value = _clean_cwd(os.readlink(os.path.join(proc_root, name, "cwd")))
        except OSError:
            continue
        if value is not None:  # a deleted or relative target is unknown
            cwds[int(name)] = value
    return cwds or None


def _decode(data):
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return data or ""


def _lsof_cwds(run):
    """{pid: cwd} from one lsof, or None when it failed (absent, or non-zero with no output)."""
    try:
        proc = run(_LSOF_ARGS, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                   timeout=_TIMEOUT)
        out = _decode(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 and not out.strip():
        return None
    return parse_lsof(out)


def _ps_text(run, timeout):
    """The raw `ps` listing, or None when it failed or ran past `timeout` seconds."""
    env = dict(os.environ)
    env.update(PS_ENV)
    try:
        proc = run(_PS_ARGS, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                   timeout=timeout)
        return _decode(proc.stdout) if proc.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _trusted(procs, skipped, own_pid):
    """The control: `ps` works only if it lists this process and most rows parsed."""
    return skipped <= _MAX_SKIPPED and any(p["pid"] == own_pid for p in procs)


def ps_snapshot(timeout, run=subprocess.run, own_pid=None):
    """`snapshot` without the cwd probe: one `ps`, at most `timeout` seconds. For a caller on a deadline that only asks
    `proc_state`."""
    text = _ps_text(run, timeout)
    if text is None:
        return Snapshot([], False, False)
    procs, skipped = _parse_ps(text, {})
    return Snapshot(procs, False, _trusted(procs, skipped, os.getpid() if own_pid is None else own_pid))


def snapshot(run=subprocess.run, proc_root="/proc", own_pid=None):
    """Probe every process once. Never None: a failed probe is `cwd_ok` / `ps_ok` False. `ps` runs first (it is the
    control and the list of live pids); the cwd probe follows and a cwd is applied only to a pid `ps` listed."""
    if own_pid is None:
        own_pid = os.getpid()
    procs = []
    ps_ok = False
    text = _ps_text(run, _TIMEOUT)
    cwds = _proc_cwds(proc_root)
    if cwds is None:
        cwds = _lsof_cwds(run)
    if text is not None:
        procs, skipped = _parse_ps(text, cwds or {})
        ps_ok = _trusted(procs, skipped, own_pid)
    return Snapshot(procs, cwds is not None, ps_ok)


def proc_state(snap, pid, pid_start):
    """"alive" when `pid` shows the same start string, "gone" when it does not, "unknown" when `ps` is not
    trustworthy or there is no pid."""
    if not snap.ps_ok or pid is None:
        return "unknown"
    want = " ".join(str(pid_start).split()) if pid_start is not None else None
    for proc in snap.procs:
        if proc["pid"] == pid and " ".join(proc["start"].split()) == want:
            return "alive"
    return "gone"


def tool_argv(argv):
    """The command of a Bash-tool wrapper without the shell-snapshot preamble. A shape that does not match comes
    back unchanged, never dropped. String operations only, and nothing over 64 KB is examined."""
    if len(argv) > _ARGV_CAP:
        return argv
    head = _PREAMBLE.match(argv[:_HEAD_WINDOW])
    if not head:
        return argv
    rest = argv[head.end():]
    at = rest.find(_EVAL)  # the harness's own eval follows the preamble; a later one is part of the command
    if at < 0:
        return argv
    body = rest[at + len(_EVAL):]
    window = max(len(body) - _TAIL_WINDOW, 0)
    tail = _TAIL.search(body[window:])
    if not tail:
        return argv
    return body[:window + tail.start()].replace("'\"'\"'", "'")


def _name(argv):
    parts = argv.split()
    return os.path.basename(parts[0]) if parts else ""


def _is_shell(argv):
    return _name(argv).lstrip("-") in _SHELLS


def _leading_flags(argv):
    flags = []
    tokens = argv.split()[1:]
    i = 0
    while i < len(tokens) and tokens[i][:1] in ("-", "+"):
        flags.append(tokens[i])
        if tokens[i] in ("-o", "-O", "+o", "+O"):
            i += 1  # the option's argument
        i += 1
    return flags


def _has_flag(flags, letter):
    return any(re.match(r"^-[A-Za-z]*%s[A-Za-z]*$" % letter, f) for f in flags)


def _is_shell_c(argv):
    return _is_shell(argv) and _has_flag(_leading_flags(argv), "c")


def _is_login_shell(argv):
    """argv[0] starts with `-`, or `-l` / `--login` among its flags, and no `-c`."""
    if not _is_shell(argv) or _is_shell_c(argv):
        return False
    flags = _leading_flags(argv)
    return argv.split()[0].startswith("-") or "--login" in flags or _has_flag(flags, "l")


def _is_watcher(argv):
    """Rule 2, by tokens: an argv element whose basename is `orch-pr-watch` (or its `orc-` alias) with `--watch` somewhere after it. A
    `<shell> -c` wrapper whose text merely contains that is not a watcher (a watcher launched
    through the Bash tool counts once, as its own process, and the wrapper stays a tool call)."""
    if _is_shell_c(argv):
        return False
    tokens = argv.split()
    for i, token in enumerate(tokens):
        if os.path.basename(aliases.canonical(token)) == "orch-pr-watch":
            return "--watch" in tokens[i + 1:]
    return False


def _ancestors(by_pid, pid):
    seen = set()
    cur = pid
    while cur in by_pid and cur not in seen:
        seen.add(cur)
        cur = by_pid[cur]["ppid"]
    return seen  # includes pid itself when it is in the table


def _longest_first(items):
    return sorted(items, key=lambda p: -p["etime_s"])


def classify(snap, worktree, own_pid, seat_pid):
    """Sort the processes that matter for one seat. The rules run in this order:
    1 drop the check-in's own chain, the seat and its parents, login shells, `login` and `caffeinate`; 2 the seat's
    PR watchers; 3 every other descendant by its direct child of the seat (3d, 3c, 3b, 3a, 3e); 4 non-descendants
    with a cwd in the worktree."""
    out = {"tools": [], "detached": [], "infra": 0, "other_session": 0, "misc": 0, "watch": []}
    if seat_pid is None:
        out["unclassified"] = True
        return out
    by_pid = {p["pid"]: p for p in snap.procs}
    drop = _ancestors(by_pid, own_pid) | _ancestors(by_pid, seat_pid) | {own_pid, seat_pid}
    seat = by_pid.get(seat_pid)
    real_root = os.path.realpath(worktree) if worktree else None

    heads = {}

    def head_of(pid):
        """The direct child of the seat that `pid` descends from (itself when it is one); None when `pid` does not
        descend from the seat."""
        seen = []
        marked = set()
        cur = pid
        found = None
        while cur in by_pid and cur not in marked:
            if cur in heads:
                found = heads[cur]
                break
            seen.append(cur)
            marked.add(cur)
            parent = by_pid[cur]["ppid"]
            if parent == seat_pid:
                found = cur
                break
            cur = parent
        for node in seen:
            heads[node] = found
        return found

    verdicts = {}

    def verdict(head_pid):
        if head_pid in verdicts:
            return verdicts[head_pid]
        head = by_pid[head_pid]
        argv = head["argv"]
        if _name(argv) in ("login", "caffeinate", "claude"):  # 3d
            result = "drop"
        elif _is_login_shell(argv):  # 3c
            result = "drop"
        elif _is_shell_c(argv):  # 3b
            if _PREAMBLE.match(argv):
                result = "tool"
            elif seat is not None and abs(seat["etime_s"] - head["etime_s"]) <= _INFRA_WINDOW_S:
                result = "infra"  # an MCP launcher starts with the session
            else:
                result = "tool"  # a changed preamble still shows, unchanged
        elif not _is_shell(argv):  # 3a
            result = "infra"
        else:  # 3e
            result = "misc"
        verdicts[head_pid] = result
        return result

    for proc in snap.procs:
        pid = proc["pid"]
        argv = proc["argv"]
        if pid in drop:
            continue
        if _is_login_shell(argv) or _name(argv) in ("login", "caffeinate"):  # rule 1
            continue
        head = head_of(pid)
        in_tree_now = real_root is not None and bool(proc["cwd"]) and _in_real(os.path.realpath(proc["cwd"]),
                                                                              real_root)
        if _is_watcher(argv) and (head is not None or in_tree_now):  # rule 2
            out["watch"].append(proc)
            continue
        if head is not None:  # rule 3
            kind = verdict(head)
            if kind == "tool":
                if pid == head:
                    out["tools"].append(proc)
            elif kind == "infra":
                out["infra"] += 1
            elif kind == "misc":
                out["misc"] += 1
            continue
        if in_tree_now:  # rule 4
            if proc["ppid"] == 1:
                out["detached"].append(proc)
            else:
                out["other_session"] += 1
    for key in ("tools", "detached", "watch"):
        out[key] = _longest_first(out[key])
    return out
