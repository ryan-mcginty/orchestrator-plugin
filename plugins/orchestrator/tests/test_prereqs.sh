#!/bin/sh
# Tests for orch-prereqs: absent tools are reported "missing", never an error; nothing is installed; exit is always 0.
# Run: sh plugins/orchestrator/tests/test_prereqs.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
BIN="$HERE/../bin/orch-prereqs"
PY=$(command -v python3)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
FAILS=0
CASES=0

fail() { FAILS=$((FAILS + 1)); echo "FAIL: $*"; }
check() { # check <label> <haystack> <needle>
    CASES=$((CASES + 1))
    case $2 in *"$3"*) ;; *) fail "$1: expected '$3' in: $2" ;; esac
}
check_not() {
    CASES=$((CASES + 1))
    case $2 in *"$3"*) fail "$1: did not expect '$3' in: $2" ;; *) ;; esac
}

# A PATH that holds only the fakes a case wants (plus the python the script runs under, by absolute path).
newcase() { # newcase <name>  -> sets BINDIR, CFG
    BINDIR="$TMP/$1/bin"
    CFG="$TMP/$1/cfg"
    mkdir -p "$BINDIR" "$CFG/plugins"
    echo '{"version": 2, "plugins": {}}' > "$CFG/plugins/installed_plugins.json"
}
fake() { # fake <name> <script body>
    printf '#!/bin/sh\n%s\n' "$2" > "$BINDIR/$1"
    chmod +x "$BINDIR/$1"
}
run() { # run [args...] -> $OUT, $RC
    OUT=$(PATH="$BINDIR" CLAUDE_CONFIG_DIR="$CFG" "$PY" "$BIN" "$@" 2>&1)
    RC=$?
}
install_plugin() { # install_plugin <name@mp>
    echo "{\"version\": 2, \"plugins\": {\"$1\": [{\"scope\": \"user\"}]}}" > "$CFG/plugins/installed_plugins.json"
}

# 1. Every tool absent: missing or n/a, never an error.
newcase absent
run
check "absent exit" "rc=$RC" "rc=0"
check "absent gh" "$OUT" "missing gh"
check "absent superset n/a" "$OUT" "n/a superset"
check "absent superpowers n/a" "$OUT" "n/a superpowers"
echo "$OUT" | while IFS= read -r line; do
    case $line in ok\ *|missing\ *|n/a\ *) ;; *) echo "FAIL: malformed line: $line" ;; esac
done | grep -q FAIL && fail "malformed output line"

# 2. gh present and authenticated, then present but logged out.
newcase gh
fake gh 'exit 0'
run
check "gh ok" "$OUT" "ok gh"
fake gh 'echo "not logged in" >&2; exit 1'
run
check "gh logged out" "$OUT" "missing gh"
check "gh hint" "$OUT" "gh auth login"
check "gh logged-out exit" "rc=$RC" "rc=0"

# 3. superset or paradev on PATH is ok; absent with the paradev preset installed is missing.
newcase superset
fake superset 'exit 0'
run
check "superset ok" "$OUT" "ok superset"
newcase paradev
fake paradev 'exit 0'
run
check "paradev binary ok" "$OUT" "ok superset"
newcase supersetout
fake superset 'if [ "$1" = auth ]; then exit 1; fi; echo 2.0.15'
run
check "superset logged out" "$OUT" "missing superset not logged in"
check "superset login command" "$OUT" "superset auth login"
check "logged-out exit" "rc=$RC" "rc=0"
newcase supersetin
fake superset 'if [ "$1" = --version ]; then echo 2.0.15; fi; exit 0'
run
check "superset logged in shows version" "$OUT" "ok superset found superset 2.0.15"
newcase presetnobin
install_plugin orchestrator-paradev@mp
run
check "preset installed, binary absent" "$OUT" "missing superset"

# 4. superpowers: installed -> ok; absent -> n/a, or missing when its preset is installed.
newcase sp
install_plugin superpowers@claude-plugins-official
run
check "superpowers ok" "$OUT" "ok superpowers"
newcase spmissing
install_plugin orchestrator-superpowers@mp
run
check "superpowers missing with preset" "$OUT" "missing superpowers"
newcase spname
install_plugin superpowers-extras@mp
run
check "superpowers name is exact" "$OUT" "n/a superpowers"

# 5. MCP servers from a profile's fenced ```text block, checked against `claude mcp list`.
newcase mcp
cat > "$TMP/profile.md" <<'PROFILE'
---
name: orchestrator-profile
---
# Profile

## Required MCP servers

```text
browser
tracker
```

## Other section

```text
not-a-server
```
PROFILE
fake claude 'if [ "$1 $2" = "mcp list" ]; then echo "Checking MCP server health…"; echo; echo "browser: npx browser-mcp - ✔ Connected"; echo "plugin:other:thing: x - ✔ Connected"; fi'
run --profile "$TMP/profile.md"
check "mcp present" "$OUT" "ok browser"
check "mcp missing" "$OUT" "missing tracker"
check_not "mcp ignores other blocks" "$OUT" "not-a-server"
check "mcp exit" "rc=$RC" "rc=0"
# a name is matched whole, not as a substring
cat > "$TMP/profile2.md" <<'PROFILE'
## Required MCP servers

```text
brow
thing
```
PROFILE
run --profile "$TMP/profile2.md"
check "mcp substring is not a match" "$OUT" "missing brow"
check "plugin-provided server matches by its last segment" "$OUT" "ok thing"
# claude absent: every server is missing, not an error
newcase noclaude
run --profile "$TMP/profile.md"
check "no claude exit" "rc=$RC" "rc=0"
check "no claude browser" "$OUT" "missing browser"
# unreadable profile: reported, still exit 0
run --profile "$TMP/does-not-exist.md"
check "bad profile exit" "rc=$RC" "rc=0"
check "bad profile" "$OUT" "profile"
# a profile that is not UTF-8 text: reported as unreadable, never a traceback, still exit 0
printf '## Required MCP servers\n```text\nbro\377wser\n```\n' > "$TMP/not-utf8.md"
run --profile "$TMP/not-utf8.md"
check "non-UTF-8 profile exit" "rc=$RC" "rc=0"
check_not "non-UTF-8 profile is no traceback" "$OUT" "Traceback"
check "non-UTF-8 profile is reported" "$OUT" "missing profile"
check "non-UTF-8 profile: the other checks still ran" "$OUT" "missing gh"
# a profile with no section is fine
printf '# empty\n' > "$TMP/empty.md"
run --profile "$TMP/empty.md"
check "no section exit" "rc=$RC" "rc=0"
check "no section note" "$OUT" "n/a mcp"

# 6. It installs nothing: the config dir is unchanged by a run.
newcase pure
install_plugin orchestrator-superpowers@mp
BEFORE=$(find "$CFG" -type f | sort | xargs cksum)
run
AFTER=$(find "$CFG" -type f | sort | xargs cksum)
CASES=$((CASES + 1))
[ "$BEFORE" = "$AFTER" ] || fail "config dir changed"

# 2. A hung or noisy probe is reported as what it was, never as the wrong cause, and never breaks the contract.
newcase probes
fake gh 'if [ "$1" = auth ]; then sleep 30; fi'
OUT=$(PATH="$BINDIR:/bin:/usr/bin" ORCH_PREREQ_TIMEOUT=2 CLAUDE_CONFIG_DIR="$CFG" "$PY" "$BIN" 2>&1); RC=$?
check "hung gh exit" "rc=$RC" "rc=0"
check "hung gh is a timeout, not an auth failure" "$OUT" "timed out"
check_not "hung gh is not reported as unauthenticated" "$OUT" "not authenticated"
newcase probes2
fake gh 'printf "\377\376 auth noise\n"; exit 0'
run
check "non-utf-8 probe output exit" "rc=$RC" "rc=0"
check_not "non-utf-8 probe output is no traceback" "$OUT" "Traceback"
check "non-utf-8 probe output still reports gh" "$OUT" "gh"
newcase probes3
fake gh 'cat >/dev/null; exit 0'  # a probe that reads stdin must not block on the terminal
OUT=$(PATH="$BINDIR:/bin:/usr/bin" ORCH_PREREQ_TIMEOUT=5 CLAUDE_CONFIG_DIR="$CFG" "$PY" "$BIN" 2>&1 < /dev/zero | head -c 4000); 
check "a stdin-reading probe does not hang" "$OUT" "ok gh authenticated"

newcase seam
fake gh 'exit 0'
OUT=$(PATH="$BINDIR:/bin:/usr/bin" ORCH_PREREQ_TIMEOUT="$(printf '\302\262')" CLAUDE_CONFIG_DIR="$CFG" "$PY" "$BIN" 2>&1); RC=$?
check "a non-ascii digit timeout seam exit" "rc=$RC" "rc=0"
check_not "a non-ascii digit timeout seam is no traceback" "$OUT" "Traceback"
# a digit int() does accept keeps meaning what it meant (here: a 1 s probe timeout, so a hung gh is cut short)
fake gh 'if [ "$1" = auth ]; then sleep 30; fi'
T0=$(date +%s)
OUT=$(PATH="$BINDIR:/bin:/usr/bin" ORCH_PREREQ_TIMEOUT="$(printf '\331\241')" CLAUDE_CONFIG_DIR="$CFG" "$PY" "$BIN" 2>&1); RC=$?
ELAPSED=$(( $(date +%s) - T0 ))
check "an arabic-indic digit seam is still a timeout" "$OUT" "timed out"
check "an arabic-indic digit seam is still 1 s" "elapsed_ok=$([ "$ELAPSED" -le 10 ] && echo yes || echo no)" "elapsed_ok=yes"

# an ASCII value too large for a timeout is ignored like any other value that is not a usable timeout (no traceback)
fake gh 'exit 0'
OUT=$(PATH="$BINDIR:/bin:/usr/bin" ORCH_PREREQ_TIMEOUT=99999999999999999999999999 CLAUDE_CONFIG_DIR="$CFG" "$PY" "$BIN" 2>&1); RC=$?
check "an oversized timeout seam exit" "rc=$RC" "rc=0"
check_not "an oversized timeout seam is no traceback" "$OUT" "Traceback"
check "an oversized timeout seam still probes" "$OUT" "ok gh authenticated"

# the seam's accepted range: whole seconds from 1 to 86400 (a day); anything else, 86401 included, means the default 90
for pair in 1:1 86400:86400 86401:90 0:90; do
    v=${pair%%:*}; want=${pair#*:}
    GOT=$(ORCH_PREREQ_TIMEOUT=$v "$PY" -c 'import importlib.machinery as im, importlib.util as iu, sys; ld = im.SourceFileLoader("p", sys.argv[1]); m = iu.module_from_spec(iu.spec_from_loader("p", ld)); ld.exec_module(m); print(m.TIMEOUT)' "$BIN" 2>&1)
    check "ORCH_PREREQ_TIMEOUT=$v is $want s" "timeout=$GOT" "timeout=$want"
    check_not "ORCH_PREREQ_TIMEOUT=$v is not more" "timeout=$GOT" "timeout=${want}0"
done

# 7. The auth probe is started by name (the same `gh` the PATH lookup found), as `ghrun.run_gh` starts it: no prompt.
newcase runner
fake gh 'printf "%s|%s|%s\n" "$0" "$*" "${GH_PROMPT_DISABLED:-unset}" > "${0%/*}/../gh.args"; exit 0'
OUT=$(GH_PROMPT_DISABLED='' PATH="$BINDIR" CLAUDE_CONFIG_DIR="$CFG" "$PY" "$BIN" 2>&1)
check "the probe is authenticated" "$OUT" "ok gh authenticated"
check "the probe's program, argv and prompt setting" "$(cat "$BINDIR/../gh.args" 2>&1)" "$BINDIR/gh|auth status|1"

# 8. git: `repin` needs 2.38; an older or absent one is a note, and the exit stays 0.
newcase gitnew
fake git 'echo "git version 2.38.0"'
run
check "git new enough" "$OUT" "ok git 2.38.0"
newcase gitold
fake git 'echo "git version 2.37.9"'
run
check "git too old" "$OUT" "missing git 2.38 or later is needed by orch-questions repin (found 2.37.9)"
check "git too old exit" "rc=$RC" "rc=0"
newcase gitabsent
run
check "git absent" "$OUT" "missing git 2.38 or later is needed by orch-questions repin (found none)"

echo "test_prereqs: $CASES checks, $FAILS failed"
[ "$FAILS" -eq 0 ]
