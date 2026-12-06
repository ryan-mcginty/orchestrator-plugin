# The nx wait hook skips data commands instead of matching every mention

Status: design.

## Problem

The `orchestrator-nx` PreToolUse hook (`plugins/orchestrator-nx/hooks/nx_wait.py`) decides whether a Bash call names
Nx by splitting the command text at unquoted `&&`, `||`, `;`, `|`, `&` and newlines (`split`), dropping lane-wrapped
pieces (`pieces`), and piping the rest, one piece per line, to `orch-nx-lane names-nx` (`relevant`). `names-nx` applies
the lane's argv pattern: a word `nx`, or a path ending in `/nx`, anywhere in the piece.

So a call that only mentions Nx waits for the lane, and is refused when the wait times out:
- a heredoc that writes a file whose body quotes an Nx command line;
- a commit or pull-request body passed as `"$(cat <<'EOF' ... EOF)"` that quotes one;
- a quoted string or a plain argument (`git commit -m "..."`, `printf`, `grep -rn nx docs/`).

The refusal then advises `orch-nx-lane run -- <cmd>`, which for a file write queues a plain write behind a long Nx run.
The text-only match was a documented limit when the hook shipped. In use, writing dispatches, reports, continuations,
commit messages and PR bodies that quote Nx commands is routine, so the limit stalls normal work whenever another
worktree runs Nx.

## Goal

A call whose Nx mentions are all inside data is not waited for. Every call that waits today and runs Nx still waits.
When the hook can't parse the call, or a program off the data list may read the text, it waits.

Non-goals (documented limits, unchanged): Nx started by a package script (`pnpm test`), by a script file the call
doesn't contain (`bash x.sh`, `./x.sh`, `cat x | bash`, `source x.sh`, where the call didn't write `x`), by a human or by
another config directory; wait-then-run is not atomic; a background call is waited for at start only. Recursing into a
shell's `-c` script (`zsh -ic 'nx build'` already passes today, because the pattern needs a space, `/` or line start
before `nx`) is a possible follow-up, not this change. The process probe (`busy`, `wait`) is untouched.

## Constraints

- **One match definition stays.** `orch-nx-lane names-nx` and the lane's argv pattern still decide what Nx is. The hook
  adds only a list of programs whose arguments are data, which is a different question. Kept text is fed to `names-nx`
  exactly as today, so the dev-server excludes keep working.
- Python 3.9, stdlib only. Fail open on the hook's own internal errors, block on a wait timeout, as today.
- **A bug in the new passes must not lose a wait.** The hook's last `except` allows the call with a note, so an
  exception inside steps 0-5 is caught where it is raised and the hook falls back to today's path: `pieces(command)` on
  the call's original text, fed to `names-nx`. The new code can then only cost a wait, never remove one.
- **"Matched raw" has one meaning everywhere below:** the call's original text through today's `pieces()`, never the
  comment-stripped or placeholder-rewritten text. A fallback never removes anything today keeps.
- No change to the `userConfig` keys, `hooks.json` timeouts or the opt-in default.

## Approaches considered

1. **Positive grammar** (find the executed program, follow runners such as `npx` and `pnpm exec`, and match only that).
   Rejected: every gap in the runner and prefix tables is a lost wait (`cross-env`, `dotenv`, `corepack`, `find -exec`,
   `watch`, `git bisect run`, shell keywords such as `for` and `if`, line continuations), and it becomes a second
   definition of how Nx gets launched, which drifts from the lane's.
2. **Data list (chosen).** Drop only what is known to be data; match everything else raw, as today. An unlisted data
   program that mentions Nx still waits, and the refusal text gives the way out.

## Design

Processing order for one Bash call:

0. **One scanner for steps 0 and 1, over the original text.** It finds heredocs (step 1), and outside heredoc bodies
   and quotes it (a) deletes every backslash-newline outside single quotes, and (b) removes an unquoted `#` at word
   start through the end of its line, so an apostrophe in a comment cannot pair with another across lines and glue an
   Nx line into a dropped piece. The bodies of quoted heredocs are skipped by both (the shell joins no continuation
   there). The result feeds step 3's `split`; the original text is kept for every raw fallback.
1. **Heredocs.** A heredoc starts at an unquoted `<<` or `<<-` that is not inside `$(( ))`, not after a `#` that starts
   a comment, and not `<<<`. Delimiter grammar: optional blanks, then one word built from bare characters, `'...'`,
   `"..."` and `\x` parts; the heredoc is **quoted** if any part is quoted or escaped (`<<'EOF'`, `<< "EOF"`, `<<\EOF`).
   The body is the following lines up to the first line exactly equal to the delimiter (leading tabs stripped only for
   `<<-`). Several heredocs on one line take their bodies in order. An unterminated heredoc: no stripping for that call
   (match raw).
   A body is **data**, and is removed, only when all of these hold:
   - the heredoc is quoted, or its body has no `$(` and no backtick (this condition is the **data-body test**; step 2
     uses it too); and
   - **the piece that owns the `<<` has a data-list first word** (step 5's list: `cat`, `tee`, `git commit`, `gh`,
     `orch-inbox`...). The idiom's owner is `cat`. Any other owner reads the body, so the call is matched raw; and
   - **the scanner models neither an ANSI-C quote nor a parameter expansion in a command context:** `$'` or `${`
     outside quotes makes the call raw (inside double quotes they are ordinary text); and
   - **no executor appears outside heredoc bodies.** The test reads the shell words (the tokens step 5's tokeniser
     yields, so a quoted multi-word argument is one word: `git commit -m "bump node"` does not trip it, while a quoted
     single word, `| "bash"`, does) by basename, and by the part after the last `=` (`--shell=bash`): `bash sh zsh dash
     ksh fish source eval xargs parallel node ruby perl`, and any word starting `python` (`/bin/bash`, `sudo bash`, `env
     CI=1 bash`, `python3.11`, `echo '...' | sudo sh`, `cat <<'EOF' | bash` all count). A piece that fails to tokenise
     is kept raw by step 5. Only `.` is read as a first word alone (`git add .` is routine). The test errs toward
     today's behaviour, never past it; and
   - **no file the call writes is then used by a piece that is not a data-list piece.** Collect the call's write
     targets (redirect targets with or without a space, and the arguments of `tee`, `cp` and `mv`), reduce each to its
     basename, and if one appears by basename as a word in any non-data-list piece (checked after step 3's split), or a glob word in such a piece matches one, the call is matched raw. The folders a file is written into count as written names too (`find scripts -exec`, `make -C d` reach the file
     without its name). Redirect operators are read only outside quotes (a quote closes unless an odd number of backslashes
     precedes it), so an arrow inside a quoted message is not a write. `orch-inbox write --file f` and `git
     add f` are data-list pieces, so the routine write-then-hand-over form still passes. `chmod +x g.sh` is not listed,
     so it also triggers raw: the error is a wait, the same as today; and
   - **no write target is a file a tool runs without being told its name.** The call is matched raw when a write
     target (a redirect target, an argument of `tee`, or the destination of `cp` or `mv`) has a basename that is a
     convention file a tool runs (`CONVENTION` in `nx_wait.py`: `Makefile`, `GNUmakefile`, `*.mk`, `justfile`, `Rakefile`,
     `Taskfile.yml`, `package.json`, `project.json`, `nx.json`, `setup.py`, `conftest.py`, `tox.ini`, `noxfile.py`,
     `pyproject.toml`, `build.gradle`, `pom.xml`, `CMakeLists.txt`, `Gemfile`, `Procfile`, `lefthook.yml`,
     `.pre-commit-config.yaml`, `.envrc`, `*.config.{js,cjs,mjs,ts,cts,mts}` and similar task-runner, build-tool and
     hook-manager files; compared without case). **The list is an enumeration:** a convention file it misses is a
     known lost wait. That is the trade-off of ruling (a): the inverted rule (any in-tree write followed by a program
     off the data list goes raw) would make the routine message-file write then commit wait, or lies under a hooks folder (`.husky/`, `.git/hooks/`, the repo's configured
     `core.hooksPath`, read with `git config` in the payload's working directory, relative or absolute; a call that writes and mentions
     `hooksPath` is matched raw, since it may set the folder itself), or is a glob (`*`, `?`, `[`), or when a piece is
     `dd` with an `of=` word. **A write whose target cannot be resolved against the payload's working directory goes
     raw too:** the target starts with `~` or holds a `$` expansion or a backtick, or the call moves the working
     directory or git's repo anywhere in its text (`cd`, `pushd`, `popd`, also in a subshell or a substitution; `-C`,
     `--chdir`, `--git-dir`, `--work-tree`, as in `git -C` and `env -C`) and writes anywhere but `/dev/null`. The rule
     reads the whole call, before or after the write, quoted or not: the wider rule is the safe side. A call with a
     directory change and no write is unaffected. This is by target, not by what else the call runs, so the routine `cat > /tmp/msg
     <<'EOF'` ... `git commit -F /tmp/msg` form still passes. Each rule only adds waits.
   Otherwise the call is matched raw, as today.
   **Documented limit:** a file reached through a loop, a variable or a writer other than the ones above (`sed -i`,
   `curl -o`) is not recognised. The data list is the place to tune a false wait.
2. **The substitution idiom.** `$(cat <<'WORD'` ... body ... `WORD` alone on its line, then optional whitespace
   **including newlines**, then `)`, wherever it sits (double quotes included), is replaced by one placeholder word.
   `WORD)` on one line is not the idiom. The harness writes `)` on the line after the terminator, which is why newlines
   count. It uses step 1's data-body test for the delimiter (quoted, or a substitution-free body) and every other
   step 1 condition (owner, executor, written-file). This covers commit messages and PR bodies written the harness's
   usual way.
3. **Split** as now (quote-aware), over the step 0 text. Lane-wrapped pieces still pass straight through.
4. **The `extra` regex** (the `userConfig` option for repos whose commit hooks run Nx) is applied to all pieces that
   are not lane-wrapped (the same set today's `pieces()` hands to `extra`), from step 3, before step 5, so a configured
   `git commit` still matches `git commit -m "..."`, and no longer matches a heredoc body that mentions it. A
   lane-wrapped `git commit` does not start waiting.
5. **Drop data pieces.** For each piece: strip leading `(` and `{` characters and trailing `)` and `}` characters, take the first word (a piece with a leading `NAME=value` word is not a data piece: the variable can name a program; a `git -C <dir>` prefix is skipped)
   (tokenise with `shlex`, `posix=True`, `whitespace_split=True`, `commenters=''`). The piece is kept raw if it fails
   to tokenise, or holds `$(`, a backtick outside single quotes, or a process substitution (`<(`, `>(`, or zsh's `=(`,
   outside single quotes). Otherwise it is **dropped** if its first word is on the data list:
   - `cat tee echo printf grep rg ls cd pwd mkdir touch cp mv rm head tail wc sort uniq diff jq which type
     orch-inbox orch-continuation-lint orch-resume-pointer true false : exit return`;
   - `command` followed by `-v` or `-V`;
   - `gh` followed by a built-in command group (`pr issue repo run workflow release api auth browse codespace gist label
     ruleset search secret variable status project cache org ssh-key gpg-key completion alias config`): `gh` runs an
     extension or an alias named by its first argument, so `gh extension exec ...`, `gh <extension> ...` and an alias
     are kept raw;
   - `git` followed by one of `status add commit log diff show push pull fetch branch switch checkout tag stash
     rev-parse remote` (not `bisect`, `rebase`, `config` (an alias can run Nx), `run`-style or unknown subcommands).
   A data-list piece is also kept raw when it holds an option that names a program to run: `rg --pre` and
   `--hostname-bin`, `sort --compress-program`, `git`'s `--upload-pack`, `--receive-pack`, `--exec`/`--exec-path` and a
   global `-c` (config can name a program), `gh alias set` with `--shell`/`-s` or a `!` expansion. Git and GNU `sort` accept
   an unambiguous abbreviation of a long option, so an abbreviation of one of these (`--upl`, `--rec`, `--ex`, `--compr`)
   counts. A data-list piece is also kept raw when it can set a variable a later piece runs: a `${name:=...}` or
   `${name=...}` expansion, or `printf -v`.
   Every other piece is kept raw. A piece that a pipe feeds (`|`, `|&`) and that is not a data piece makes the whole call
   matched raw (`echo 'nx build' | ssh host`), and so does a step 2 placeholder handed to a piece that is not a data piece. A data-list program that passes its output to an executor (`echo 'nx build' | bash`)
   is covered by step 1's executor rule: an executor word anywhere outside heredoc bodies means the call is matched
   raw, so nothing is dropped.
6. **Kept pieces** go to `names-nx` unchanged, as today.

Containers and remote shells (`docker exec c nx build`, `ssh host 'nx build'`) are not on the data list, so they stay
raw and keep waiting, as today, including `docker exec -i c sh <<'EOF'` (the owner of the `<<` is not on the list, so
step 1 keeps the body). A real Nx line whose quoted argument happens to contain an exclude phrase is matched as
today (raw text is not rewritten).

### The refusal text

On a wait timeout the block message keeps its first line (why the call was stopped), the holders and the
`orch-nx-lane run --` advice, and adds, before the advice: "If this call does not run Nx and its text only mentions it,
the hook misread it: put the text in a file with the Write tool, or move the line that names Nx out of this call."

When the call was matched raw, the message also names the first route taken, after the holders: `matched raw because:
<reason>`. Every route to a raw match has a short reason (an unmodelled expansion, an unquoted heredoc with a
substitution, a heredoc without a body or terminator, a heredoc fed to a program off the data list, a word that runs a
program, a piece fed by `|` or `||` off the list, the body idiom handed to a program off the list, a write to a `~` or expansion
target, a write in a call that changes directory, `core.hooksPath` in the text, a write to a file a tool runs by
convention, a substitution running a written file, a later piece naming a written file or folder, an error in the match pass). A call judged on its own text
adds no line.

### The lead-in after an opener or a quote

`names-nx` needs a line start, a blank or a `/` before the word nx, so `nx` written straight after `$(`, a backtick or
`(`, or a double quote, single quote or backslash (`bash -c "nx build"`), was invisible. The hook hands `names-nx` each
kept line and a copy with a blank after every such character (the copy alone
could create an exclude match, `(nx serve`, that hides a real run on its line). The lane's own definition is not
widened: it also builds the process match, where a wider lead-in would change who holds the lane. A quoted mention in
a program off the data list now waits (a false wait, accepted: it only waits); a data program's piece is dropped first.

### The cut copies

The excludes drop a whole line, and the hook splits only outside quotes, so a dev server and a build in one quoted
string (`bash -c 'cd x && nx serve web && nx build'`) share a line and the build is not waited for. The hook also hands
`names-nx` each kept line and each lead-in copy cut at `;`, `&` and `|`, quotes or not. A part that opens a
substitution it does not close, or has an odd number of backticks, is dropped: it could name Nx and lose the `serve`
word that excludes a dev server. A part that ends in a bare `nx` is dropped too: it prints help, and a regex or a
sentence with `nx` before a separator (`pkill -f "nx.js|vite"`) is not a run. The originals still go, so a part only
ever adds a wait to the text the match reads. A bracket is not a cut point (a commit scope `fix(nx)` would wait), and
neither is a quote (a quoted `"nx"` would wait), so a bare `nx` closed by a bracket or a quote is not seen.

### Substitutions

A shell word keeps `$(` and backticks (`$(bash`), so the executor scan alone never saw a program a substitution
starts. The match reads the first word of each `$(`, `<(`, `>(` and backtick pair. It skips an escaped opener, any
opener in single quotes (text there), and `<(` or `>(` in double quotes (text there too). An executor there makes the call raw, and so does a file the call writes, in any piece, a
data-list piece included, since a substitution runs it there (`echo $(./t.sh)`); `"$(cat f)"` runs `cat`, which is on
the data list, and still passes. A folder the call writes into is not a file a substitution runs. Only the first word counts, so a wrapper (`$(env ./t.sh)`) is not seen. A raw match reads the original text,
where a backslash-newline splits a word, so such a run is not seen there; a raw call with no Nx text still passes.

### `orch-notify`

`orch-notify scope` and `match` only read records and join the data list; `send` copies a file the call may have
written into another folder and stays off it, so the written-file link still judges it.

### The core seam notice

`plugins/orchestrator/hooks/context_seam.py` tells a session at the soft seam to "ask your human to run /clear". An
orchestrator whose policy grants self re-seat, with a backend that launches sessions, should follow
`orchestrator-reseat` instead, and must decide that before writing to its address file; writing `reseating` by hand
for the human path makes the self re-seat unreachable. Seats are never told to re-seat themselves.
- **Soft message** (model-facing), inserted before "(2) tell your human": "Orchestrators only (a seat never does this):
  if your policy grants self re-seat and a backend preset that launches sessions is installed, follow
  orchestrator-reseat instead of asking for /clear, and decide that before you write anything to your address file.
  Otherwise, and for every seat:".
- **Hard message** (model-facing): one clause BEFORE the sentence that ends with the path-last instruction: "an
  orchestrator authorised to re-seat itself follows orchestrator-reseat's hard-stop row".
- **Both system messages** (shown to the human): add "unless this is an orchestrator that re-seats itself; then let it."

## Docs

- `plugins/orchestrator-nx/skills/nx-lane/SKILL.md` (section "The opt-in wait hook", its limits): what is skipped now
  (data commands, data heredocs, the substitution idiom), what still waits, the script-file limit and the
  naming-convention limit, the misread way out.
- `README.md` (the `userConfig` options table row for `nx_wait_extra_match`, and the `orchestrator-nx` paragraph that
  states the hook's limits), `plugins/orchestrator-nx/.claude-plugin/plugin.json` (`nx_wait_extra_match`'s
  description: applied before data commands are skipped), the `nx_wait.py` module docstring, and the `names-nx`
  comment in the header of `bin/orch-nx-lane`.
