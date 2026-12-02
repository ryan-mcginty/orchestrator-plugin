#!/usr/bin/env python3
"""Opt-in Nx wait hook: a Bash call that runs Nx waits for the Nx lane to clear before it starts.

A PreToolUse hook on Bash. Reads the hook's stdin JSON. It waits, it never locks: it calls `orch-nx-lane wait`.

  switch off (the default), non-Bash call, no nx in the command   -> allow at once, the lane is never called
  nx in the command, lane clear (or clears within the wait)       -> allow
  wait ran out                                                    -> exit 2: the call is blocked, stderr names the
                                                                     holders and says how to retry
  a command wrapped in `orch-nx-lane run` / `orch-lane run`       -> that part passes through (the lane serialises it)
  hook-internal error (lane tool missing, bad regex, bad stdin)   -> allow, with a `systemMessage` note

Which text "names nx" is decided by `orch-nx-lane names-nx` (one definition, in that script); this hook only splits the
command into pieces at `&&`, `||`, `;`, `|`, `&` and newlines, drops the lane-wrapped ones, and drops text that is data:
a piece whose program is on a short list of programs whose arguments are data (`cat`, `echo`, `grep`, `git commit`...),
heredoc bodies owned by such a program, and the `$(cat <<'EOF' ... EOF)` commit-message idiom. Kept text goes to
`names-nx` unchanged. Anything that could run Nx (an executor among the shell words, a file the call writes and then
uses, a write to a file a tool runs by convention, a substitution, an option that names a program, an unterminated
heredoc) makes the call match raw, as before, and an exception in the new passes falls back
to the same raw match. The data decisions rest on a short list, so a program off it that reads the text is waited
for. `nx_wait_extra_match` is applied to the pieces
before the data pieces are dropped. A background Bash call
is waited for when it starts, not while it runs. Platform facts this relies on (docs/platform-notes.md, § Nx wait
hook): exit 2 blocks, any other failure and a timeout let the call run, and a plugin's bin/ is NOT on a hook's PATH.

Options: CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED / _NX_WAIT_SECONDS / _NX_WAIT_EXTRA_MATCH, set only after a user
configured them; anything unset falls back to the defaults in this plugin's manifest.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
PREFIX = "CLAUDE_PLUGIN_OPTION_"
MARGIN = 10  # seconds kept between the wait and the hooks.json timeout, for the lane's own start-up and our output
# a lane run at command position: optional `(`, optional VAR=value words, optional path, then `orch-nx-lane run`
WRAPPED = re.compile(r"^\s*\(?\s*([A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(\S*/)?(orch-nx-lane|orch-lane)\s+run(\s|$)")


class Note(Exception):
    """A hook-internal problem: allow the call and say why."""


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def settings():
    """(enabled, wait_seconds, extra_regex, hook_timeout). Env first, the manifest default for what is unset."""
    manifest = load_json(os.path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json")) or {}
    cfg = manifest.get("userConfig") or {}

    def pick(key):
        raw = os.environ.get(PREFIX + key.upper())
        if raw is not None:
            return raw
        opt = cfg.get(key)
        return opt.get("default") if isinstance(opt, dict) else None

    enabled = pick("nx_wait_enabled")
    if isinstance(enabled, str):
        enabled = {"true": True, "false": False}.get(enabled.strip().lower())
    enabled = enabled is True

    secs = pick("nx_wait_seconds")
    try:
        secs = int(float(str(secs).strip()))
    except (TypeError, ValueError, OverflowError):
        secs = None
    if secs is None or secs < 1:
        default = (cfg.get("nx_wait_seconds") or {}).get("default")
        secs = int(default) if isinstance(default, (int, float)) and default >= 1 else 60

    extra = pick("nx_wait_extra_match")
    extra = extra if isinstance(extra, str) else ""

    timeout = None
    hooks = load_json(os.path.join(PLUGIN_ROOT, "hooks", "hooks.json")) or {}
    try:
        timeout = int(hooks["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"])
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    if timeout:
        secs = max(1, min(secs, timeout - MARGIN))
    return enabled, secs, extra, timeout


_LANE_ENV = []


def lane_env():
    """The environment for the lane tool: a hook's PATH has no plugin bin/, so put the core's bin/ on it."""
    if not _LANE_ENV:
        env = dict(os.environ)
        core = core_bin()
        if core:
            env["PATH"] = core + os.pathsep + env.get("PATH", "")
        _LANE_ENV.append(env)
    return _LANE_ENV[0]


def core_bin():
    """The core plugin's bin/ directory, or None. From installed_plugins.json (`orchestrator@<marketplace>`), else the
    sibling of this plugin (a marketplace loaded in place)."""
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    data = load_json(os.path.join(cfg, "plugins", "installed_plugins.json")) or {}
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
    for name, entries in sorted(plugins.items()):
        if name.split("@")[0] != "orchestrator" or not isinstance(entries, list):
            continue
        for entry in entries:
            path = entry.get("installPath") if isinstance(entry, dict) else None
            if path and os.path.isfile(os.path.join(path, "bin", "orch-lane")):
                return os.path.join(path, "bin")
    sibling = os.path.join(os.path.dirname(PLUGIN_ROOT), "orchestrator", "bin")
    return sibling if os.path.isfile(os.path.join(sibling, "orch-lane")) else None


def split(command):
    """Split at `&&`, `||`, `;`, `|`, `&` and newlines that are outside quotes, so `sh -c 'a && b'` stays one piece."""
    return [piece for piece, _sep in split_marked(command)]


def split_marked(command):
    """`split`, with each piece's separator: a list of (piece, the separator character before it, "" for the first)."""
    out, cur, quote, i, sep = [], [], None, 0, ""
    while i < len(command):
        c = command[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < len(command):
                cur.append(c)
                i += 1
                c = command[i]
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "\\" and i + 1 < len(command):
            cur.append(c)
            i += 1
            c = command[i]
        elif c in ";|&\n":
            out.append(("".join(cur), sep))
            cur, sep = [], c
            i += 1
            continue
        cur.append(c)
        i += 1
    out.append(("".join(cur), sep))
    return out


def pieces(command):
    """The command's pieces that are not wrapped in a lane run."""
    return [p.strip() for p in split(command) if p.strip() and not WRAPPED.match(p)]


class Raw(Exception):
    """The scanner cannot prove a heredoc body is data: match the call raw, as before this pass existed."""


PLACEHOLDER = "HEREDOC_TEXT"
BACKTICK = chr(96)
# `<<` or `<<-`, optional blanks, then one word of bare characters, '...', "..." and \x parts
DELIM = re.compile(r"<<(-?)[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s'\"\\;|&()<>])+)")
IDIOM_HEAD = re.compile(r"^\$\(cat[ \t]+$")
IDIOM_TAIL = re.compile(r"[ \t\r\n]*\)")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Programs whose arguments are data: they print, list, copy or search, and never start the program they are given.
DATA = frozenset("cat tee echo printf grep rg ls cd pwd mkdir touch cp mv rm head tail wc sort uniq diff jq gh which type "
                 "orch-inbox orch-questions orch-workspace-mark orch-continuation-lint orch-resume-pointer "
                 "orch-skill-diff orch-boot orch-own-workspace true false : exit return".split())
# `gh` runs an extension or an alias named by its first argument, so only the built-in command groups are data
GH_DATA = frozenset("pr issue repo run workflow release api auth browse codespace gist label ruleset search secret variable "
                    "status project cache org ssh-key gpg-key completion alias config".split())
GIT_DATA = frozenset("status add commit log diff show push pull fetch branch switch checkout tag stash rev-parse remote".split())
# A word that can run what it is given. Matched by basename on every word outside heredoc bodies, quoted or not.
EXECUTORS = frozenset("bash sh zsh dash ksh fish source eval xargs parallel node ruby perl".split())
WORD_SPLIT = re.compile(r"[\s;|&()<>$`'\"=]+")
WRITE_TARGET = re.compile(r">>?\|?[ \t]*('[^']*'|\"[^\"]*\"|[^\s;|&<>()'\"]+)")


def scan(command):
    """Steps 0 and 1 in one pass over the original text. Returns (text, heredocs): the text with backslash-newlines
    deleted (outside single quotes), comments removed, every heredoc body and its terminator removed and each operator
    rewritten to `<<HD<k>`, and `$(cat <<'W' ... W )` replaced by one placeholder word. Raises Raw for an unterminated
    heredoc, or an unquoted one whose body has `$(` or a backtick."""
    out, stack, subs, pending, heredocs = [], ["top"], [], [], 0
    i, n, escaped = 0, len(command), -1  # `escaped`: the index just after the last backslash pair
    while i < n:
        c, mode = command[i], stack[-1]
        if c == "\\" and i + 1 < n and mode != "sq":
            if command[i + 1] != "\n":
                out.append(command[i:i + 2])
            i += 2
            escaped = i
            continue
        if mode == "sq":
            out.append(c)
            if c == "'":
                stack.pop()
            i += 1
            continue
        if mode == "arith":
            out.append(c)
            if c == ")":
                stack.pop()
            i += 1
            continue
        if c == "$" and command.startswith("$((", i):
            out.append("$((")
            stack += ["arith", "arith"]
            i += 3
            continue
        if c == "$" and command.startswith("$(", i):
            subs.append(len(out))
            out.append("$(")
            stack.append("sub")
            i += 2
            continue
        if mode == "dq":
            out.append(c)
            if c == '"':
                stack.pop()
            i += 1
            continue
        # a command context: top, sub or paren
        if c == "$" and command.startswith(("$'", "${"), i):  # ANSI-C quotes and parameter expansions: not modelled here
            raise Raw("`$'` or `${` in a command context")
        if c in "'\"":
            stack.append("sq" if c == "'" else "dq")
        elif c == "(" and mode != "top":
            stack.append("paren")
        elif c == ")" and mode != "top":
            stack.pop()
            if mode == "sub":
                subs.pop()
        elif c == "#" and (i == 0 or command[i - 1] in " \t\n;&|") and escaped != i:
            while i < n and command[i] != "\n":
                i += 1
            continue
        elif command.startswith("<<", i):
            m = DELIM.match(command, i)
            if m:
                word = re.sub(r"['\"\\]", "", m.group(2))
                quoted = any(ch in m.group(2) for ch in "'\"\\")
                rest = command[m.end():command.find("\n", m.end()) if "\n" in command[m.end():] else n]
                idiom = mode == "sub" and not rest.strip() and IDIOM_HEAD.match("".join(out[subs[-1]:]) or "")
                pending.append((m.group(1) == "-", word, quoted, bool(idiom)))
                out.append("<<HD%d" % heredocs)
                heredocs += 1
                i = m.end()
                continue
            out.append("<<")  # also a here-string `<<<`: no delimiter follows its first two characters, so it lands here
            i += 2
            continue
        out.append(c)
        i += 1
        if c == "\n" and pending:
            for dash, word, quoted, idiom in pending:
                body, i = read_body(command, i, dash, word, quoted)
                if not quoted and ("$(" in body or BACKTICK in body):
                    raise Raw("unquoted heredoc with a substitution")
                tail = IDIOM_TAIL.match(command, i) if idiom else None
                if tail:
                    del out[subs.pop():]
                    out.append(PLACEHOLDER)
                    stack.pop()
                    i = tail.end()
            pending = []
    if pending:
        raise Raw("heredoc without a body")
    return "".join(out), heredocs


def read_body(command, i, dash, word, quoted):
    """The heredoc body that starts at command[i]: (its text, the index after its terminator line)."""
    n, lines = len(command), []
    while i < n:
        end = command.find("\n", i)
        end = n if end < 0 else end
        line, i = command[i:end], end + 1
        while not quoted and re.search(r"(?<!\\)(\\\\)*\\$", line) and i <= n:  # an unquoted body joins continuations
            end = command.find("\n", i)
            end = n if end < 0 else end
            line, i = line[:-1] + command[i:end], end + 1
        if (line.lstrip("\t") if dash else line) == word:
            return "\n".join(lines), min(i, n)
        lines.append(line)
    raise Raw("unterminated heredoc")


def tokens(piece):
    """The piece's words (parens and braces trimmed), or None when it does not tokenise."""
    lex = shlex.shlex(piece.lstrip("({ \t").rstrip(")} \t"), posix=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        return None


def command_of(toks):
    """The tokens from the first word on (leading NAME=value words skipped), or [] for a piece of assignments."""
    k = 0
    while k < len(toks) and ASSIGN.match(toks[k]):
        k += 1
    return toks[k:]


def is_data(toks):
    """On the data list. A piece with a leading NAME=value word is not (that word is not a listed program), since the
    variable can name a program to run."""
    if not toks:
        return False
    rest = toks[1:]
    if toks[0] == "git" and rest[:1] == ["-C"]:
        rest = rest[2:]
    nxt = rest[0] if rest else ""
    if toks[0] == "gh":
        return nxt in GH_DATA
    return toks[0] in DATA or (toks[0] == "command" and nxt in ("-v", "-V")) or (toks[0] == "git" and nxt in GIT_DATA)


def outside_single(piece, needle):
    quoted, i = False, 0
    while i < len(piece):
        if piece[i] == "\\" and not quoted:
            i += 2
            continue
        if piece[i] == "'":
            quoted = not quoted
        elif not quoted and piece.startswith(needle, i):
            return True
        i += 1
    return False


def abbreviates(arg, *full):
    """`arg` (before any `=`) is one of the long options or an abbreviation of one (git and GNU sort accept unambiguous
    prefixes): at least `--` and one more character."""
    name = arg.split("=", 1)[0]
    return len(name) >= 3 and name.startswith("--") and any(f.startswith(name) for f in full)


def option_runs_program(toks):
    """A data-list piece holding an option that names a program to run: `rg --pre`, `sort --compress-program`, `git`'s
    `--upload-pack`, `--receive-pack`, `--exec` (and `--exec-path`) or a global `-c` (config can name a program),
    `gh alias set --shell` or a `!` expansion."""
    if not toks:
        return False
    head, args = toks[0], toks[1:]
    if head == "rg":
        return any(a == "--pre" or a.startswith(("--pre=", "--hostname-bin")) for a in args)
    if head == "sort":
        return any(abbreviates(a, "--compress-program") for a in args)
    if head == "git":
        global_opts = []
        for a in args:  # the options before the subcommand; `-C <dir>` takes a value
            if not a.startswith("-"):
                break
            global_opts.append(a)
        return (any(abbreviates(a, "--upload-pack", "--receive-pack", "--exec-path", "--exec") for a in args)
                or any(a == "-c" or (a.startswith("-c") and not a.startswith("--")) or a.startswith("--config-env")
                       for a in global_opts))
    if head == "gh" and args[:2] == ["alias", "set"]:
        return any(a in ("--shell", "-s") or a.startswith("!") for a in args[2:])
    return False


ASSIGNING_EXPANSION = re.compile(r"\$\{[^}]*=")


def assigns_variable(piece, toks):
    """A data-list piece that can set a variable a later piece runs: `: ${c:=...}`, `echo ${t=...}`, `printf -v c ...`."""
    return bool(ASSIGNING_EXPANSION.search(piece)) or bool(toks and toks[0] == "printf" and "-v" in toks[1:])


def keep_raw(piece, toks=None):
    """A data-list piece that can still run something: a substitution, a process substitution or an option that names a
    program (a piece that does not tokenise is not a data-list piece at all, so it is kept without this)."""
    return ("$(" in piece or outside_single(piece, BACKTICK)
            or any(outside_single(piece, op) for op in ("<(", ">(", "=("))
            or option_runs_program(toks) or assigns_variable(piece, toks))


def runs_a_program(toks_per_piece):
    """An executor among the shell words (the words the tokeniser yields, so a quoted multi-word argument is one word
    and `-m "bump node"` is not read as `node`, while a quoted `"bash"` is), or `.` as a first word. A piece that does not
    tokenise is kept raw on its own. The heredoc bodies are already gone. A word is read by basename, and by the part
    after its last `=` (`--shell=bash`)."""
    for toks in toks_per_piece:
        for word in toks or ():
            for part in {word, word.rsplit("=", 1)[-1]}:
                base = part.rsplit("/", 1)[-1]
                if base in EXECUTORS or base.startswith("python"):
                    return True
    return any(command_of(t)[:1] == ["."] for t in toks_per_piece if t is not None)


def written_files(text, pieces_toks):
    """The names (basenames) of the files the call writes: redirect targets (spaced or not), the arguments of `tee`,
    and the arguments of `cp` and `mv`, so a file reached by another path, or copied, is still linked."""
    found = redirect_targets(text)
    for toks in pieces_toks:
        cmd = command_of(toks) if toks is not None else []
        if cmd[:1] in (["tee"], ["cp"], ["mv"]):
            found += [t for t in cmd[1:] if not t.startswith("-")]
    names = {f.rstrip("/").rsplit("/", 1)[-1] for f in found if f.rstrip("/")}
    for f in found:  # the folders a file is written into: `find scripts -exec`, `make -C dir` reach it without its name
        names |= {part for part in f.split("/")[:-1] if part not in ("", ".", "..")}
    return names


# Files a task runner, build tool, hook manager or shell reads by convention, compared by lowercase basename. This is an
# enumeration: a convention file it misses is a known lost wait (the trade-off of keeping routine message-file writes free).
CONVENTION = frozenset("""
makefile gnumakefile justfile package.json project.json nx.json turbo.json lerna.json deno.json deno.jsonc bunfig.toml
rakefile taskfile.yml taskfile.yaml gruntfile.js gulpfile.js build.xml build.gradle build.gradle.kts settings.gradle
settings.gradle.kts pom.xml build build.bazel workspace workspace.bazel module.bazel cmakelists.txt gemfile brewfile
vagrantfile jenkinsfile earthfile dockerfile containerfile procfile setup.py setup.cfg pyproject.toml conftest.py
noxfile.py tox.ini lefthook.yml lefthook.yaml .lefthook.yml .lefthook.yaml .pre-commit-config.yaml .pre-commit-hooks.yaml
.envrc .yarnrc.yml .bazelrc
""".split())
CONVENTION_SUFFIXES = (".mk", ".config.js", ".config.cjs", ".config.mjs", ".config.ts", ".config.cts", ".config.mts")
HOOK_DIRS = (".husky", (".git", "hooks"))


def hooks_path(cwd):
    """The configured `core.hooksPath` of the repo at `cwd`, or "". A failure to ask raises, and the call goes raw."""
    res = subprocess.run(["git", "config", "--get", "core.hooksPath"], capture_output=True, text=True, cwd=cwd or None, timeout=5)
    return res.stdout.strip()


def runs_by_convention(target, hooks, cwd=None):
    """A write target a tool runs without being told its name: a build or task file (`Makefile`, `*.mk`, `justfile`,
    `package.json`...), a file in a hooks folder (`.husky/`, `.git/hooks/`, the configured `core.hooksPath`), or a glob."""
    if any(ch in target for ch in "*?["):
        return True
    parts = [x for x in target.split("/") if x not in ("", ".")]
    base = parts[-1].lower() if parts else ""
    if base in CONVENTION or base.endswith(CONVENTION_SUFFIXES):
        return True
    if ".husky" in parts or any(a == ".git" and b == "hooks" for a, b in zip(parts, parts[1:])):
        return True
    if hooks:
        want = [x for x in hooks.split("/") if x not in ("", ".")]
        if os.path.isabs(hooks) or hooks.startswith("~"):
            want = [x for x in os.path.expanduser(hooks).split("/") if x]
            full = os.path.normpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(target))).split("/")
            full = [x for x in full if x]
            # a relative target is judged against the payload cwd; its tail also counts when it ends in the folder's name
            return full[:len(want)] == want or any(parts[i:i + 1] == want[-1:] for i in range(len(parts)))
        return any(parts[i:i + len(want)] == want for i in range(len(parts)))
    return False


def escaped(text, i):
    """The character at text[i] follows an odd number of backslashes."""
    n, j = 0, i - 1
    while j >= 0 and text[j] == "\\":
        n, j = n + 1, j - 1
    return n % 2 == 1


def redirect_targets(text):
    """The redirect targets (`>`, `>>`, `>|`, with or without a space) whose operator sits outside quotes, so an arrow in
    a quoted message (`-m "a -> [b]"`) is not read as a write."""
    quoted, bounds, q = [], [], None
    for i, c in enumerate(text):
        if q:
            if c == q and not (q == '"' and escaped(text, i)):
                q = None
        elif c in "'\"" and not escaped(text, i):
            q = c
        quoted.append(q is not None)
    return [m.group(1).strip("'\"") for m in WRITE_TARGET.finditer(text) if not quoted[m.start()]]


MOVER = re.compile(r"(?:^|[;&|\n(){`]|\$\()\s*(?:cd|pushd|popd)(?:\s|$|;|&|\|)")
MOVER_OPTS = ("--chdir", "--git-dir", "--work-tree")


def moves_directory(text, pieces_toks):
    """Anything in the call that can change the working directory or git's repo: `cd`, `pushd`, `popd` (also inside a
    subshell or a substitution), `-C`, `--chdir`, `--git-dir`, `--work-tree` (`git -C`, `env -C`...). Read anywhere in the
    call, quoted or not, whether or not it comes before the write: the wider rule is the safe side."""
    if MOVER.search(text):
        return True
    return any(t == "-C" or t.startswith(MOVER_OPTS) for toks in pieces_toks for t in (toks or ()))


def unresolvable(target):
    """A write target the hook cannot resolve against the payload's directory: a `~` or an expansion."""
    return target.startswith("~") or "$" in target or BACKTICK in target


def convention_targets(text, pieces_toks):
    """The places the call writes: redirect targets, the arguments of `tee`, the destination of `cp` and `mv`, and
    `dd`'s `of=` (reported as a glob-like wildcard, since dd can write anywhere a tool then runs)."""
    found = redirect_targets(text)
    for toks in pieces_toks:
        cmd = command_of(toks) if toks is not None else []
        args = [t for t in cmd[1:] if not t.startswith("-")]
        if cmd[:1] == ["tee"]:
            found += args
        elif cmd[:1] in (["cp"], ["mv"]) and args:
            found.append(args[-1])
        elif cmd[:1] == ["dd"] and any(t.startswith("of=") for t in cmd[1:]):
            found.append("*")
    return found


def prune(command, cwd=None):
    """(kept pieces, all pieces for `extra`) per spec steps 0-5, or None when the call must be matched raw."""
    try:
        text, heredocs = scan(command)
    except Raw:
        return None
    every, fed, pipe = [], [], False
    for piece, sep in split_marked(text):  # `fed`: the piece may read a pipe (`|`, `|&`, and over-reading `||`)
        if piece.strip():
            if not WRAPPED.match(piece):
                every.append(piece.strip())
                fed.append(pipe or sep == "|")
            pipe = False
        else:
            pipe = pipe or sep == "|"
    toks = [tokens(p) for p in every]
    for k in range(heredocs):  # a heredoc is data only when a data-list program owns it (an idiom's owner is `cat`)
        if not re.search(r"<<HD%d(?!\d)" % k, text):
            continue
        owner = [t for p, t in zip(every, toks) if re.search(r"<<HD%d(?!\d)" % k, p)]
        if len(owner) != 1 or not is_data(owner[0]):
            return None
    if runs_a_program(toks):
        return None
    for p, t, f in zip(every, toks, fed):  # a piece that is not on the list may run what a pipe hands it
        if f and not is_data(t):
            return None
        if PLACEHOLDER in p and not is_data(t):  # the idiom's text goes to this piece, which must only read it
            return None
    targets = convention_targets(text, toks)
    if targets:
        if any(unresolvable(t) for t in targets):
            return None
        if moves_directory(text, toks) and any(t != "/dev/null" for t in targets):  # the cwd no longer names the repo
            return None
        if "hookspath" in text.lower():  # the call may set the hooks folder itself
            return None
        hooks = hooks_path(cwd)
        if any(runs_by_convention(t, hooks, cwd) for t in targets):
            return None
    files = written_files(text, toks)
    for p, t in zip(every, toks):
        words = {w.rstrip("/").rsplit("/", 1)[-1] for w in (t if t is not None else p.split())}
        if not is_data(t) and (files & words or any(fnmatch.fnmatchcase(f, w) for w in words if any(g in w for g in "*?[") for f in files)):
            return None
    return [p for p, t in zip(every, toks) if keep_raw(p, t) or not is_data(t)], every


def analyse(command, cwd=None):
    """(kept pieces, all pieces for `extra`). A bug in the new passes falls back to today's `pieces(command)` on the
    original text, so an error there costs a wait and never removes one."""
    try:
        got = prune(command, cwd)
    except Exception:
        got = None
    if got is None:
        parts = pieces(command)
        return parts, parts
    return got


def run(argv, text=None, timeout=None):
    try:
        return subprocess.run(argv, input=text, capture_output=True, text=True, env=lane_env(), timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Note("could not run %s: %s" % (os.path.basename(argv[0]), exc))


def relevant(lane, kept, every, extra):
    if kept:
        res = run([lane, "names-nx"], "\n".join(kept))
        if res.returncode == 0:
            return True
        if res.returncode != 1:
            raise Note("orch-nx-lane names-nx failed (exit %d): %s" % (res.returncode, res.stderr.strip()[:200]))
    if extra:
        res = run(["grep", "-Eq", "--", extra], "\n".join(every))
        if res.returncode == 0:
            return True
        if res.returncode != 1:
            raise Note("the extra match is not a valid extended regex: %s" % extra)
    return False


def final_holders(stderr):
    """The holders named when the wait timed out (the lane prints them at the start and again at the end)."""
    lines = stderr.strip().splitlines()
    for i in range(len(lines) - 1, -1, -1):
        if "timed out" in lines[i]:
            return "\n".join(lines[i:])
    return stderr.strip()


def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return 0
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return 0
    enabled, secs, extra, _timeout = settings()
    if not enabled:
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return 0
    kept, every = analyse(command, payload.get("cwd") if isinstance(payload.get("cwd"), str) else None)
    if not every:
        return 0
    lane = os.path.join(PLUGIN_ROOT, "bin", "orch-nx-lane")
    if not os.path.isfile(lane):
        raise Note("%s is missing" % lane)
    if not relevant(lane, kept, every, extra):
        return 0
    res = run([lane, "wait", "--timeout", str(secs)])
    if res.returncode == 0:
        return 0
    if res.returncode == 124:
        sys.stderr.write(
            "nx wait hook: the Nx lane stayed busy for %ds, so this Bash call was not started.\n%s\n"
            "If this call does not run Nx and its text only mentions it, the hook misread it: put the text in a file with the "
            "Write tool, or move the line that names Nx out of this call.\n"
            "Retry it through the lane, which queues behind the holder: `orch-nx-lane run -- <your command>`. "
            "To see who holds the lane: `orch-nx-lane busy`; if a holder is not really using it, "
            "`orch-nx-lane busy --exclude <substring of its argv>`.\n" % (secs, final_holders(res.stderr))
        )
        return 2
    raise Note("orch-nx-lane wait failed (exit %d): %s" % (res.returncode, res.stderr.strip()[:200]))


if __name__ == "__main__":
    try:
        code = main()
    except Note as note:
        json.dump({"systemMessage": "nx wait hook: %s; the Bash call was allowed without waiting." % note}, sys.stdout)
        code = 0
    except Exception as exc:  # a broken helper must not wedge every Bash call
        json.dump({"systemMessage": "nx wait hook: internal error (%s: %s); the Bash call was allowed." % (type(exc).__name__, exc)}, sys.stdout)
        code = 0
    sys.exit(0 if code is None else code)
