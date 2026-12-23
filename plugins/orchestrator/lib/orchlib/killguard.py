"""The kill guard hook's decision (`hooks/kill_guard.py` reads, prints and exits).

A PreToolUse hook on Bash, started only in a marked session (`hooks/gate.sh kill`). It refuses (exit 2) a call that RUNS
`pkill` or `killall`, whatever its pattern or flags, and tells the agent to stop its own process by id. A call that only
names them as text (`grep pkill f`, a commit message, a heredoc into a file) is allowed.

`refused(command) -> (names, raw_reason)`: the broad kills the call runs, and the reason the whole call text was read raw
(None when every name came from parsed shell words). Three passes, the close guard's design (docs/design.md):
1. A word test: a call without `kill` or `pgrep` is allowed at once (the gate runs the same test before Python starts).
2. The parsed path: `shellsplit` cuts the call at `&&`, `||`, `;`, `|`, `&` and newlines outside quotes, unwraps
   `bash -c`, and reads each piece's program word (assignments, `env`, `nohup`, `sudo`, `timeout`, `command`, `time` and
   shell keywords skipped; an absolute path read by its basename). Substitutions (`$(...)`, backticks, `<(...)`) are read
   as commands of their own, wherever they sit. `xargs` is read through to the command it runs.
   Any program that is not a known data or lookup program and has a word (or a quoted word's first word) that is `pkill` or
   `killall` among its arguments is read as running it (`busybox pkill x`, `tmux send-keys 'pkill x'`, `npm exec -- pkill x`):
   the wrappers are not listed one by one.
3. The raw fallback: when a piece (or the whole call, for a heredoc or an expansion the scanner does not model) can run text
   the parse did not read (a shell it cannot unwrap, an unparsable piece, `eval`, `source`, an inline interpreter, a heredoc
   fed to a program that is not data, a variable in program position) AND that text holds the word `pkill` or `killall`, it
   is refused raw. Only the text of the piece that raised the reason is searched, so `source env.sh && grep pkill f` passes.
   A wrong refusal costs a retry written without the word; a miss costs the machine, so an unparsable call that names the
   word is refused.

Two more plain routes to the same broad kill are covered, because they stay small: `kill` with the pid `0` or `-1` (every
process of the group or of the user), and a `kill` whose pids come from `pgrep`, `pidof`, `lsof` or `ps` (`kill $(pgrep x)`,
`pgrep x | xargs kill`, `for p in $(pgrep x); do kill $p; done`, `P=$(pgrep x); kill $P`). A `pgrep` or `pidof` beside a
`kill` of a variable counts as a feed unless it is plainly only a check: a plain command (an `if`/`while` condition too) whose
output goes to the terminal, to `/dev/null` or to a program that is not a reader, or a substitution that is an argument of
`[`, `[[`, `test`, `echo` or `printf`. Any other shape (a process substitution, an array assignment, a redirect to a file) is
a feed: an unknown shape is refused. A literal pid, `$!` or a job (`kill %1`), and `kill $PID` in a call that runs no pid
source, stay allowed: that is what the refusal asks for. A `ps` or `lsof` read through a variable into a `kill $VAR` is not
seen (`xargs kill` after any pid source is).

Not seen (the human is the only way round, and nothing here claims more): a script file, `make` or a binary that runs the
kill and whose own text is not in the call; an alias or shell function defined earlier; a variable holding the program name
set in an earlier call; text piped to `at` or `crontab`; a `kill $VAR` fed by `ps` or `lsof` through a variable (a `pgrep`, `pidof`, or `xargs kill` one is); a pid spelled by a variable (`x=-1; kill -9 $x`); a
program word split by quotes, a glob or an escape (`pk''ill`, `pkil?`); `launchctl`, `systemctl` and the host's own task
manager; a program that runs a quoted command text whose first word is not the program (`uv run sh -c 'pkill x'`);
tools other than Bash and Monitor that run a shell command (a `Bash`-matcher hook runs for Monitor too); a `!` command the
human types, which never reaches the hook; a session no marker names (the owner's own sessions are untouched).

It does no I/O. Every failure of the hook's own is the script's note and exit 0 (CLAUDE.md, Hooks): only a refusal exits 2.
"""
from __future__ import annotations

import json
import os
import re

from orchlib import shellsplit

# The word test of pass 1.
FAST = re.compile(r"kill|pgrep")
# The raw read: the broad-kill programs as plain words. Not preceded by `.`, a word character or `-` (so `.pkill`, `mypkill`,
# `--pkill` are not them), nor followed by a word character, `-` or `.` and a word character (`pkill-guard`, `pkill.sh`).
RAW_WORD = re.compile(r"(?<![.\w-])(pkill|killall5|killall)(?![\w-]|\.\w)")
# The kill routes by text, for a call the scanner gave up on: `kill` with the pid 0 or -1, or `kill` beside a pid source.
KILL_TEXT = re.compile(r"(?<![.\w-])kill\s+(?:-\S+\s+)*(?:-1|0)(?![\w.-])|(?<![.\w-])kill\b[^\n;|&]*(?:\$\(|`)\s*(?:pgrep|pidof|lsof|ps)\b|(?<![.\w-])(?:pgrep|pidof)\b[^\n]*(?<![.\w-])kill\s+(?:-\S+\s+)*\"?\$")
BROAD = frozenset(("pkill", "killall", "killall5"))
PID_SOURCES = frozenset(("pgrep", "pidof", "lsof", "ps"))
# What reads a pid source's output a piece on: a later piece of the same pipeline that starts with one of these.
READERS = frozenset(("xargs", "while", "read", "mapfile", "readarray"))
# A substitution that is an argument of one of these only tests or prints what the pid source says: a check, not a feed.
CHECK_HOSTS = frozenset(("[", "[[", "test", "echo", "printf"))
# A redirect of standard output to a file other than `/dev/null` (or to a descriptor): the pids are kept for a later read.
FILE_REDIRECT = re.compile(r"(?<![<>&\d])\d?>>?\s*(?!/dev/null\b|&)[^\s>&|;]")
LITERAL_PID = re.compile(r"^(-?\d+|%\d*|\$!)$")
MAX_DEPTH = 6

KEYWORDS = frozenset(("do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "(", ")", "function"))
FUNCTION_DEF = re.compile(r"^[A-Za-z_][\w.-]*\(\)\{?$")
# Wrappers read through to the program they run.
TRANSPARENT = frozenset(("nohup", "command", "exec", "builtin", "time", "noglob", "nice"))
# Programs that can run text the parse did not read, whatever their arguments.
ALWAYS_RAW = frozenset(("eval", "parallel", "script", "source", ".", "dash", "ksh", "fish", "awk", "gawk", "bun", "deno",
                        "osascript", "case", "coproc", "select"))
# Programs whose arguments are data or a lookup: a word `pkill` among them is not a run (the token rule skips them).
SAFE = frozenset(("cat tee echo printf grep rg head tail wc sort uniq diff jq ls git gh man which type whereis pgrep find "
                  "test [ cd rm mv cp mkdir touch chmod open less more file stat basename dirname realpath readlink").split())
INTERPRETERS = frozenset(("node", "ruby", "perl", "php"))
INLINE_FLAGS = frozenset(("-", "--eval"))
INLINE_CLUSTER = re.compile(r"^-[A-Za-z]*[ceErp][A-Za-z]*$|^--eval=")  # `-c`, `-uc`, `-le`, `-r` (php), `-pe`, `--eval=...`
FIND_EXEC = frozenset(("-exec", "-execdir", "-ok", "-okdir"))
# Programs whose arguments and heredoc bodies are data: they print, list, copy or search and never run what they are given.
DATA = frozenset("cat tee echo printf grep rg head tail wc sort uniq diff jq ls".split())
# Programs that take a heredoc or a `$(cat <<EOF)` argument as text (a commit message, a PR body, a report written to
# the inbox or the questions folder), not as commands. The inbox and questions names are not in DATA: only their stdin
# is text, and `orch-notify` reads none, so it is not listed.
HEREDOC_DATA = DATA | frozenset("git gh orch-inbox orc-inbox orch-questions orc-questions".split())
SUDO_VALUE_OPTS = frozenset(("-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t"))
XARGS_VALUE_OPTS = frozenset(("-n", "-I", "-P", "-L", "-s", "-d", "-E", "-a", "-J", "-R", "-S"))
TIMEOUT_VALUE_OPTS = frozenset(("-s", "-k", "--signal", "--kill-after"))
SIGNAL_VALUE_OPTS = frozenset(("-s", "-n"))

REFUSAL = ("kill guard: this Bash call runs `%s`, which stops every process whose name or command line matches, other "
           "sessions' and the human's included, so it was not started.\n"
           "Stop only a process you started: a background task by its harness task id, any other process by the pid you "
           "recorded when you started it (`$!`, or a pid file you wrote), with `kill <pid>`. Do not rebuild the same kill "
           "with `pgrep`, `kill -9 -1` or a loop over `ps`.\n"
           "If a broad kill is really needed, say so and the human types `! <command>` in this pane (a `!` command is not "
           "refused). If the call only names the command as text, write that text with the Write tool instead of a Bash "
           "command line.\n")


def pid_words(args):
    """`kill`'s pid words: its words after the program without the signal. The first word is the signal when it is an option
    (`-9`, `-KILL`, `-s 9`); a lone `-1` there is SIGHUP, not a pid. None for `kill -l`."""
    i = 0
    if args and args[0] in SIGNAL_VALUE_OPTS:
        i = 2
    elif args and args[0] not in ("--", "-") and args[0].startswith("-"):
        if args[0] in ("-l", "-L"):
            return None
        i = 1
    rest = args[i:]
    return rest[1:] if rest and rest[0] == "--" else rest


def is_broad_pid(word):
    """`0` or `-1`, in any spelling a number has (`00`, `-01`, `+0`)."""
    try:
        return int(word) in (0, -1)
    except ValueError:
        return False


def substitutions(text):
    """The texts of the substitutions in `text` that run: `$(...)`, backticks, `<(...)`, `>(...)`, outermost first (each is
    read in turn, so a nested one is found then). Not one inside single quotes or after a backslash, and `<(`/`>(` are
    text inside double quotes. An unclosed one runs to the end of the text."""
    out, pos = [], 0
    opener = re.compile(r"\$\((?!\()|[<>]\(|`")
    while True:
        m = opener.search(text, pos)
        if not m:
            return out
        quote = shellsplit.quote_at(text, m.start())
        if quote == "'" or shellsplit.escaped(text, m.start()) or (quote and m.group()[0] in "<>"):
            pos = m.end()
            continue
        if m.group() == "`":
            end = m.end()
            while end < len(text) and not (text[end] == "`" and not shellsplit.escaped(text, end)):
                end += 1
            out.append(text[m.end():end])
            pos = end + 1
            continue
        depth, end, q = 1, m.end(), None
        while end < len(text):
            c = text[end]
            if q:
                if c == "\\" and q == '"':
                    end += 1
                elif c == q:
                    q = None
            elif c in "'\"":
                q = c
            elif c == "\\":
                end += 1
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        out.append(text[m.end():end])
        pos = end + 1


def skip_env(words):
    """`env`'s words after the program: options and NAME=value words dropped. None when `-S` (a string it splits and runs)."""
    i = 0
    while i < len(words):
        w = words[i]
        if w == "-S" or w.startswith("--split-string"):
            return None
        if w in ("-u", "-C", "--unset", "--chdir"):
            i += 2
        elif w.startswith("-") or shellsplit.ASSIGN.match(w):
            i += 1
        else:
            break
    return words[i:]


def skip_sudo(words):
    """`sudo`'s words after the program with its options (and their values) dropped; a `-i`, `-s` or `-e` mode is not one
    command, so None."""
    i = 0
    while i < len(words):
        w = words[i]
        if w == "--":
            i += 1
            break
        if w in ("-i", "-s", "-e") or w.startswith(("--login", "--shell", "--edit")):
            return None
        if w in SUDO_VALUE_OPTS:
            i += 2
        elif w.startswith("-") or shellsplit.ASSIGN.match(w):
            i += 1
        else:
            break
    return words[i:]


def skip_timeout(words):
    """`timeout`'s words after the program: its options and the duration dropped."""
    i = 0
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in TIMEOUT_VALUE_OPTS else 1
    return words[i + 1:]


def strip_head(cmd):
    """(the words from the program word on, reason). Keywords, function definitions and the transparent wrappers are read
    through. The reason is set when a wrapper hides the program (`env -S`, `sudo -i`)."""
    while cmd:
        word = cmd[0]
        base = os.path.basename(word)
        if word == "function":
            cmd = cmd[2:]  # `function name { ... }`
        elif word in KEYWORDS or FUNCTION_DEF.match(word):
            cmd = cmd[1:]
        elif len(cmd) > 1 and cmd[1] in ("()", "(") and re.match(r"^[A-Za-z_][\w.-]*$", word):
            cmd = cmd[2:]  # `name () { ... }`
        elif base == "env":
            cmd = skip_env(cmd[1:])
            if cmd is None:
                return [], "env -S"
        elif base == "sudo":
            cmd = skip_sudo(cmd[1:])
            if cmd is None:
                return [], "sudo with a shell mode"
        elif base == "timeout":
            cmd = skip_timeout(cmd[1:])
        elif base == "command" and any(w in ("-v", "-V") for w in cmd[1:2]):
            return [], None  # a lookup, not a run
        elif base in TRANSPARENT:
            cmd = cmd[1:]
            while cmd and cmd[0].startswith("-"):
                cmd = cmd[2:] if base == "nice" and cmd[0] == "-n" else cmd[1:]
        else:
            break
    return cmd, None


REDIRECT = re.compile(r"^\d*[<>]+&?(?!\()(.*)$")


def drop_redirects(words):
    """`words` without redirections (`2>/dev/null`, `>&2`, `> file`): they sit anywhere in a command and are not its program
    or its arguments."""
    out, skip = [], False
    for w in words:
        if skip:
            skip = False
        elif REDIRECT.match(w):
            skip = not REDIRECT.match(w).group(1)  # a bare operator takes the next word as its target
        else:
            out.append(w)
    return out


def xargs_command(words):
    """The command `xargs` runs: its words after the program with the options (and their values) dropped."""
    i = 0
    while i < len(words) and words[i].startswith("-") and words[i] != "--":
        i += 2 if words[i] in XARGS_VALUE_OPTS else 1
    if i < len(words) and words[i] == "--":
        i += 1
    return words[i:]


class Walk(object):
    """The state of one call's read: the names it runs, the programs that feed pids, and the reasons the text of a piece must
    be read raw (each with the text it came from)."""

    def __init__(self):
        self.names = []
        self.reasons = []  # (reason, the text a raw read searches)
        self.sources = set()  # the PID_SOURCES programs the call runs
        self.kill_dynamic = False  # a `kill` whose pid words are not all literal
        self.stdin_kill = False  # a `kill` that takes its pids from `xargs`
        self.whole = ""  # the whole call's text
        self.in_sub = False  # the text being read sits in a substitution
        self.host_check = False  # that substitution is an argument of a check host (`[`, `test`, `echo`)
        self.fed = False  # the piece being read feeds a reader later in its pipeline
        self.to_file = False  # the piece being read writes its output to a file

    def raw(self, reason, text):
        if (reason, text) not in self.reasons:
            self.reasons.append((reason, text))

    def add(self, name):
        if name not in self.names:
            self.names.append(name)

    def text(self, command, depth):
        if depth > MAX_DEPTH:
            self.raw("nesting deeper than %d" % MAX_DEPTH, command)
            return
        command = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", r"$\1", command)  # `${NAME}` is a variable, not an unmodelled expansion
        bodies = []
        try:
            clean, _count = shellsplit.scan(command, bodies)
        except shellsplit.Raw as why:
            self.raw(str(why), command)
            if KILL_TEXT.search(command):
                self.add("kill (pid 0 or -1, or pids from a pid source)")
            return
        marked = [(p, sep) for p, sep in shellsplit.split_marked(clean) if p.strip()]
        pieces, seps = [p for p, _sep in marked], [sep for _p, sep in marked]
        toks = [shellsplit.tokens(p) for p in pieces]
        holders = [t for p, t in zip(pieces, toks) for _ in range(p.count(shellsplit.PLACEHOLDER))]
        idiom = 0
        for k, body in bodies:  # a heredoc body is data only when a data program owns it
            tag = re.compile(r"<<HD%d(?!\d)" % k)
            owner = [t for p, t in zip(pieces, toks) if tag.search(p)]
            if not owner and idiom < len(holders):  # `$(cat <<'W' ... W)` left a placeholder word: its holder owns the body
                owner = [holders[idiom]]
                idiom += 1
            head = strip_head(shellsplit.command_of(owner[0]))[0] if len(owner) == 1 and owner[0] else []
            base = os.path.basename(head[0]) if head else ""
            if base in HEREDOC_DATA:
                continue
            if base == "eval" or (base in shellsplit.SHELLS and shellsplit.shell_payload(head) is None):
                self.text(body, depth + 1)  # a shell reads the body as commands
            elif base in shellsplit.SHELLS or not owner:
                self.text(body, depth + 1)  # `bash -c "$(cat <<EOF ...)"` or a body no piece owns
            else:
                self.raw("a heredoc fed to a program that is not on the data list", command)
        for i, (piece, tok) in enumerate(zip(pieces, toks)):
            self.piece(piece, tok, depth, self.reads_on(pieces, seps, i))

    @staticmethod
    def reads_on(pieces, seps, i):
        """A later piece of piece i's pipeline starts with a reader (`xargs`, `while read`): its output is taken as pids."""
        for j in range(i + 1, len(pieces)):
            if seps[j] != "|":
                return False
            first = pieces[j].lstrip("({ \t").split(None, 1)
            if first and first[0] in READERS:
                return True
        return False

    def piece(self, piece, toks, depth, fed=False):
        words = shellsplit.command_of(toks) if toks is not None else []
        head = strip_head(drop_redirects(words))[0] if words else words
        check_host = bool(head) and os.path.basename(head[0]) in CHECK_HOSTS
        for inner in substitutions(piece):
            before = (self.in_sub, self.host_check)
            self.host_check = self.host_check if self.in_sub else check_host
            self.in_sub = True
            self.text(inner, depth + 1)
            self.in_sub, self.host_check = before
        self.fed, self.to_file = fed, bool(FILE_REDIRECT.search(piece))
        if toks is None:
            self.raw("a piece the tokeniser cannot read", piece)
            return
        cmd, why = strip_head(drop_redirects(shellsplit.command_of(toks)))
        if why:
            self.raw(why, piece)
        if cmd:
            self.command(piece, cmd, depth)

    def feeds(self, piece):
        """The text a raw read of `piece` searches: the whole call when the call pipes into it or writes text (a file it then
        runs), else the piece's own."""
        return self.whole if re.search(r"[|>]|<<", self.whole) else piece

    def command(self, piece, cmd, depth):
        first = re.split(r"[<>]", cmd[0])[0] or cmd[0]  # `pkill>/dev/null` is `pkill`
        if "$" in first or shellsplit.BACKTICK in first or first.startswith(("(", "<", ">")):
            self.raw("a substitution or variable in program position", self.whole)  # its value is set anywhere in the call
            return
        base = os.path.basename(first)
        if base in BROAD:
            self.add(base)
        elif base in PID_SOURCES:
            # Only a check is let through (`pgrep -f x || echo gone`, `[ "$(pgrep x | wc -l)" = 0 ]`); any other shape, a process
            # substitution, an array assignment or a file included, may feed a kill, and an unknown shape is refused.
            if (not self.host_check) if self.in_sub else (self.fed or self.to_file):
                self.sources.add(base)
        elif base == "kill":
            words = pid_words(cmd[1:])
            if words and any(is_broad_pid(w) for w in words):
                self.add("kill (pid 0 or -1)")
            elif words and (any(h in PID_SOURCES for h in shellsplit.sub_heads(piece))):
                self.add("kill (pids from pgrep)")
            elif words and not all(LITERAL_PID.match(w) for w in words):
                self.kill_dynamic = True
        elif base == "xargs":
            inner = xargs_command(cmd[1:])
            if inner:
                inner, why = strip_head(inner)
                if why:
                    self.raw(why, piece)
                if inner and os.path.basename(inner[0]) == "kill":
                    self.stdin_kill = True
                elif inner:
                    self.command(piece, inner, depth)
        elif base in shellsplit.SHELLS:
            got = shellsplit.shell_payload(cmd)
            if got is None:
                self.raw("a shell the splitter cannot unwrap: %s" % base, self.feeds(piece))
            else:
                self.text(got[1], depth + 1)
        elif base in ALWAYS_RAW:
            self.raw("a word that runs a program: %s" % base, piece)
            if base == "eval":
                self.text(" ".join(cmd[1:]), depth + 1)
        elif base == "find" and any(w in FIND_EXEC for w in cmd[1:]):
            args = cmd[1:]
            for at in [i for i, w in enumerate(args) if w in FIND_EXEC]:
                end = next((i for i in range(at + 1, len(args)) if args[i] in (";", "+")), len(args))
                inner, why = strip_head(args[at + 1:end])
                if why:
                    self.raw(why, piece)
                if inner:
                    self.command(piece, inner, depth)
        elif (base.startswith("python") or base in INTERPRETERS) and ("<<" in piece or any(w in INLINE_FLAGS or INLINE_CLUSTER.match(w) for w in cmd[1:])):
            self.raw("an inline interpreter: %s" % ("python" if base.startswith("python") else base), piece)
        elif base.startswith("python") or base in INTERPRETERS:
            self.raw("an interpreter that reads a script or its input: %s" % base, self.feeds(piece))
        elif "/" in cmd[0] and base not in SAFE:
            self.raw("a program run by path", self.feeds(piece))
        elif base == "git" and any("=!" in w for w in cmd[1:]):
            self.raw("a git alias that runs a shell command", piece)
        elif base not in SAFE and any(os.path.basename(w.split(None, 1)[0]) in BROAD for w in cmd[1:] if w.strip()):
            self.add(next(os.path.basename(w.split(None, 1)[0]) for w in cmd[1:]
                          if w.strip() and os.path.basename(w.split(None, 1)[0]) in BROAD))


def refused(command):
    """(names, raw_reason): see the module docstring. `names` is empty for a call that is allowed."""
    if not isinstance(command, str) or not FAST.search(command):
        return [], None
    walk = Walk()
    walk.whole = command
    walk.text(command, 0)
    names, reason = list(walk.names), None
    if walk.sources & {"pgrep", "pidof"} and walk.kill_dynamic or (walk.stdin_kill and walk.sources):
        names.append("kill (pids from pgrep)")
    if walk.reasons and not names:
        for why, text in walk.reasons:
            found = words_of(text)
            if found:  # the text names a broad kill the parse did not run: the call is refused on the raw read
                reason, names = why, found
                break
    return names, reason


def words_of(text):
    """The broad-kill programs `text` names as plain words. A JSON-escaped or `$'...'` line break (`\\n`) before the word is a
    blank here, not a word character."""
    return sorted({m.group(1) for m in RAW_WORD.finditer(re.sub(r"\\[ntr]", " ", text))})


def oversize(prefix):
    """The outcome for a hook input over the size cap: refused when its first MiB holds `pkill` or `killall` as a word (a miss
    costs more than a retry), else allowed with a note."""
    found = words_of(prefix)
    if found:
        return Outcome(2, refusal(found, "the call is over 1 MiB"))
    return Outcome(message="kill guard: the hook input is over 1 MiB, so the call was allowed")


def refusal(names, reason):
    """The stderr text of a refusal."""
    text = REFUSAL % ", ".join(names)
    if reason:
        text += "(Matched on the call's text because: %s.)\n" % reason
    return text


class Outcome(object):
    """What the hook does: exit `code`, write `stderr` (the refusal), and show `message` to the session."""

    def __init__(self, code=0, stderr="", message=None):
        self.code, self.stderr, self.message = code, stderr, message


def run(stdin_text):
    """Decide one hook call. Raises on an internal error: the hook script turns that into a note and exit 0."""
    try:
        payload = json.loads(stdin_text or "{}")
    except ValueError:
        return Outcome(message="kill guard: could not read the hook input, so the call was allowed")
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return Outcome()
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    names, reason = refused(command)
    if not names:
        return Outcome()
    return Outcome(2, refusal(names, reason))
