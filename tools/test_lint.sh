#!/bin/sh
# Tests for tools/lint.sh, against fake `ruff` and `shellcheck` (LINT_RUFF / LINT_SHELLCHECK) in throwaway git trees.
# Last line: `test_lint: <n> passed, 0 failed`; exit 1 when any case failed.
#
# Every case names both tools explicitly (a fake, or a path that does not exist) and runs with CI_REQUIRE_LINT unset
# unless the case is about it: `unit-linux` sets it for the whole suite run, and a real ruff may sit beside python3
# there, so a case that trimmed PATH to "remove" a tool would test the wrong thing.
# Every planted suppression is assembled at run time, so this file carries no string the scan would flag
# (the same house pattern as tools/test_leak_check.sh).
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
LINT=$HERE/lint.sh
WORK=$(mktemp -d) || { echo "test_lint: cannot create a temp dir" >&2; exit 2; }
trap 'rm -rf "$WORK"' EXIT
PASSED=0
FAILED=0

NQ="no""qa"
SC="shell""check"

# The versions the cases pin (not the repo's real pins: a version bump must not break these tests).
REQ=$WORK/requirements.txt
printf 'ruff==1.2.3 \\\n    --hash=sha256:00\nshellcheck-py==4.5.6.7 \\\n    --hash=sha256:00\n' > "$REQ"

cat > "$WORK/ruff" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "--version" ]; then echo "ruff ${FAKE_RUFF_VER:-1.2.3}"; exit 0; fi
echo "ruff $*" >> "${FAKE_LOG:-/dev/null}"
if [ -n "${FAKE_RUFF_RC:-}" ]; then echo "tools/a.py:1:1: F401 planted hit"; exit "$FAKE_RUFF_RC"; fi
exit 0
EOF
cat > "$WORK/shellcheck" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "--version" ]; then printf 'ShellCheck - shell script analysis tool\nversion: %s\n' "${FAKE_SC_VER:-4.5.6}"; exit 0; fi
echo "shellcheck $*" >> "${FAKE_LOG:-/dev/null}"
if [ -n "${FAKE_SC_RC:-}" ]; then echo "tools/a.sh:2:1: warning: planted [SC2086]"; exit "$FAKE_SC_RC"; fi
exit 0
EOF
chmod +x "$WORK/ruff" "$WORK/shellcheck"
NONE=$WORK/no-such-dir/tool

# mk_tree <name>: a git tree with two python files (one extensionless bin script) and one shell file; prints its path
mk_tree() {
    t=$WORK/tree-$1
    mkdir -p "$t/tools" "$t/plugins/p/bin"
    git init -q "$t"
    printf 'x = 1\n' > "$t/tools/a.py"
    printf '#!/usr/bin/env python3\nprint(1)\n' > "$t/plugins/p/bin/orch-a"
    printf '#!/bin/sh\ntrue\n' > "$t/tools/a.sh"
    git -C "$t" add -A
    printf '%s\n' "$t"
}

# plant <tree> <path> <text>: writes the file (printf %b) and stages it
plant() {
    mkdir -p "$(dirname "$1/$2")"
    printf '%b' "$3" > "$1/$2"
    git -C "$1" add -A
}

# run_lint <tree> <ruff> <shellcheck> [VAR=value ...]: sets RC, OUT (the file) and LAST (the last non-empty line)
run_lint() {
    tree=$1 ruff=$2 sc=$3
    shift 3
    OUT=$WORK/out.txt
    : > "$WORK/calls.log"
    env -u CI_REQUIRE_LINT FAKE_LOG="$WORK/calls.log" LINT_ROOT="$tree" LINT_RUFF="$ruff" LINT_SHELLCHECK="$sc" \
        LINT_REQUIREMENTS="$REQ" "$@" sh "$LINT" > "$OUT" 2>&1
    RC=$?
    LAST=$(grep -v '^[[:space:]]*$' "$OUT" | tail -n 1)
}

# expect <name> <rc> <ERE the last line must match>
expect() {
    if [ "$RC" = "$2" ] && printf '%s\n' "$LAST" | grep -E -q "$3"; then
        PASSED=$((PASSED + 1))
    else
        FAILED=$((FAILED + 1))
        printf 'FAIL: %s (rc %s, want %s; last line: %s; wanted /%s/)\n' "$1" "$RC" "$2" "$LAST" "$3"
        sed 's/^/    | /' "$OUT"
    fi
}

# expect_in_log <name> <fixed text>: the fake tools' call log holds the text
expect_in_log() {
    if grep -F -q -- "$2" "$WORK/calls.log"; then
        PASSED=$((PASSED + 1))
    else
        FAILED=$((FAILED + 1))
        printf 'FAIL: %s (call log lacks: %s)\n' "$1" "$2"
        sed 's/^/    | /' "$WORK/calls.log"
    fi
}

T=$(mk_tree base)

run_lint "$T" "$WORK/ruff" "$WORK/shellcheck"
expect "both tools ok" 0 '^lint: ok \(2 python files, 1 shell files\)$'
expect_in_log "the extensionless python bin script is passed to ruff" "plugins/p/bin/orch-a"
expect_in_log "ruff runs without a cache" "--no-cache"
expect_in_log "ruff is given the repo config" "--config"
expect_in_log "shellcheck runs as POSIX sh at warning level" "-s sh -S warning"
expect_in_log "shellcheck gets the shell file" "tools/a.sh"

run_lint "$T" "$NONE" "$NONE"
expect "both tools absent: skipped, exit 0" 0 '^lint: skipped \(ruff not installed, shellcheck not installed\)$'

run_lint "$T" "$NONE" "$NONE" CI_REQUIRE_LINT=1
expect "both tools absent with CI_REQUIRE_LINT: FAIL" 1 '^lint: FAIL \(.*ruff not installed.*\)$'

run_lint "$T" "$WORK/ruff" "$WORK/shellcheck" FAKE_RUFF_VER=9.9.9
expect "wrong ruff version: skipped, not run" 0 '^lint: skipped \(ruff 9\.9\.9, pinned 1\.2\.3; shellcheck ok\)$'
if grep -q '^ruff ' "$WORK/calls.log"; then FAILED=$((FAILED + 1)); echo "FAIL: a wrong-version ruff was run"; else PASSED=$((PASSED + 1)); fi

run_lint "$T" "$WORK/ruff" "$WORK/shellcheck" FAKE_RUFF_VER=9.9.9 CI_REQUIRE_LINT=1
expect "wrong ruff version with CI_REQUIRE_LINT: FAIL" 1 '^lint: FAIL \(.*ruff 9\.9\.9, pinned 1\.2\.3.*\)$'

run_lint "$T" "$WORK/ruff" "$WORK/shellcheck" FAKE_SC_VER=0.0.1
expect "wrong shellcheck version: skipped" 0 '^lint: skipped \(shellcheck 0\.0\.1, pinned 4\.5\.6; ruff ok\)$'

run_lint "$T" "$WORK/ruff" "$NONE"
expect "ruff present, shellcheck absent: the present one runs, the line names the skip" 0 '^lint: skipped \(shellcheck not installed; ruff ok\)$'
expect_in_log "the present tool ran" "plugins/p/bin/orch-a"

run_lint "$T" "$NONE" "$WORK/shellcheck"
expect "shellcheck present, ruff absent" 0 '^lint: skipped \(ruff not installed; shellcheck ok\)$'

run_lint "$T" "$WORK/ruff" "$NONE" FAKE_RUFF_RC=1
expect "a planted python hit FAILs even beside a skipped tool" 1 '^lint: FAIL \(.*ruff.*\)$'

run_lint "$T" "$WORK/ruff" "$WORK/shellcheck" FAKE_SC_RC=1
expect "a planted shell hit FAILs" 1 '^lint: FAIL \(.*shellcheck.*\)$'

# the hooks' shell gates are in scope (the fakes never read content, so the proof is shellcheck's argv)
T10=$(mk_tree hooks)
plant "$T10" plugins/x/hooks/bad.sh '#!/bin/sh\n[[ -n "$1" ]]\n'
plant "$T10" plugins/x/hooks/notes.txt 'not a script\n'
run_lint "$T10" "$WORK/ruff" "$WORK/shellcheck"
expect_in_log "shellcheck gets a hooks shell file" "plugins/x/hooks/bad.sh"
if grep -F -q "plugins/x/hooks/notes.txt" "$WORK/calls.log"; then
    FAILED=$((FAILED + 1)); echo "FAIL: a non-shell file under hooks/ was passed to shellcheck"
else
    PASSED=$((PASSED + 1))
fi

# the suppression scan: it needs neither tool, so every case below runs with both absent
T2=$(mk_tree bare)
plant "$T2" tools/b.py "x = 1  # $NQ\n"
run_lint "$T2" "$NONE" "$NONE"
expect "a bare suppression comment FAILs, naming file:line" 1 '^lint: FAIL \(.*suppressions? 1.*\)$'
grep -q 'tools/b\.py:1' "$OUT" && PASSED=$((PASSED + 1)) || { FAILED=$((FAILED + 1)); echo "FAIL: the bare suppression is not named as tools/b.py:1"; }

T3=$(mk_tree code-only)
plant "$T3" tools/b.py "x = 1  # $NQ: B006\n"
run_lint "$T3" "$NONE" "$NONE"
expect "a rule code with no reason FAILs" 1 '^lint: FAIL \(.*suppressions? 1.*\)$'

T4=$(mk_tree sc-bare)
plant "$T4" tools/b.sh "#!/bin/sh\n# $SC disable=SC2086\necho \$1\n"
run_lint "$T4" "$NONE" "$NONE"
expect "a shell suppression with no reason FAILs" 1 '^lint: FAIL \(.*suppressions? 1.*\)$'

T5=$(mk_tree sc-nocode)
plant "$T5" tools/b.sh "#!/bin/sh\n# $SC disable\necho 1\n"
run_lint "$T5" "$NONE" "$NONE"
expect "a shell suppression with no code FAILs" 1 '^lint: FAIL \(.*suppressions? 1.*\)$'

T6=$(mk_tree reasoned)
plant "$T6" tools/b.py "x = 1  # $NQ: B006  the default is read-only here\n"
plant "$T6" tools/b.sh "#!/bin/sh\n# $SC disable=SC2086 # the words are split on purpose\necho \$1\n"
run_lint "$T6" "$WORK/ruff" "$WORK/shellcheck"
expect "a suppression with a code and a reason passes" 0 '^lint: ok \(3 python files, 2 shell files\)$'

T7=$(mk_tree multi)
plant "$T7" tools/b.py "x = 1  # $NQ: E402, F401  a reason after two codes\n"
run_lint "$T7" "$NONE" "$NONE"
expect "two codes and a reason pass the scan" 0 '^lint: skipped '

# stray backup files: `sed -i -E` on macOS leaves `<file>-E` behind, and an editor or a merge leaves the others. The scan
# needs neither tool, so each case runs with both absent. Names are assembled at run time like the suppressions above.
# (a counter names the tree and file: -E and -e must not collide on a case-insensitive filesystem)
n=0
for suffix in -E -e '~' .bak .orig .rej; do
    n=$((n + 1))
    TB=$(mk_tree "stray$n")
    plant "$TB" "plugins/p/tests/test_x$n.py$suffix" "x = 1\n"
    run_lint "$TB" "$NONE" "$NONE"
    expect "a tracked file ending $suffix FAILs" 1 '^lint: FAIL \(.*stray backup files? 1.*\)$'
    grep -F -q "stray backup file: plugins/p/tests/test_x$n.py$suffix" "$OUT" && PASSED=$((PASSED + 1)) || { FAILED=$((FAILED + 1)); echo "FAIL: the $suffix file is not named on its own line"; sed "s/^/  | /" "$OUT"; }
done

TB2=$(mk_tree stray-two)
plant "$TB2" tools/a.py-E "x = 1\n"
plant "$TB2" tools/c.orig "x = 1\n"
run_lint "$TB2" "$NONE" "$NONE"
expect "two stray files are counted" 1 '^lint: FAIL \(.*stray backup files 2.*\)$'
[ "$(grep -c '^stray backup file: ' "$OUT")" = 2 ] && PASSED=$((PASSED + 1)) || { FAILED=$((FAILED + 1)); echo "FAIL: each stray file is not on its own line"; }

# a non-ASCII name is listed as is (git's default would quote it and hide the suffix behind a closing quote)
TB4=$(mk_tree stray-utf8)
plant "$TB4" "tools/caf$(printf '\303\251').md-E" "x\n"
run_lint "$TB4" "$NONE" "$NONE"
expect "a stray file with a non-ASCII name FAILs" 1 '^lint: FAIL \(.*stray backup file 1.*\)$'

# near misses and untracked files pass: only a tracked file whose NAME ends in a listed suffix is a stray
TB3=$(mk_tree stray-near)
plant "$TB3" tools/notes.bak.md "x\n"
plant "$TB3" tools/rejected "x\n"
plant "$TB3" tools/mode-Ex.txt "x\n"
plant "$TB3" tools/e "x\n"
printf 'x\n' > "$TB3/tools/untracked.bak"
run_lint "$TB3" "$NONE" "$NONE"
expect "near-miss names and an untracked backup pass" 0 '^lint: skipped '

# an empty or unreadable file set never reads as ok
T8=$WORK/tree-empty
mkdir -p "$T8"
git init -q "$T8"
printf 'nothing to lint\n' > "$T8/README.md"
git -C "$T8" add -A
run_lint "$T8" "$WORK/ruff" "$WORK/shellcheck"
expect "an empty file set FAILs" 1 '^lint: FAIL \(.*no (python|shell) files.*\)$'

T9=$(mk_tree no-shell)
git -C "$T9" rm -q -f tools/a.sh
run_lint "$T9" "$WORK/ruff" "$WORK/shellcheck"
expect "no shell file FAILs: a set that came back empty is not a pass" 1 '^lint: FAIL \(.*no shell files.*\)$'

# a tracked symlink in bin/ (an orc-* alias) is the file it points to: listed once, not twice
T11=$(mk_tree alias)
plant "$T11" plugins/p/bin/orch-s '#!/bin/sh\ntrue\n'
ln -s orch-s "$T11/plugins/p/bin/orc-s"
ln -s orch-a "$T11/plugins/p/bin/orc-a"
git -C "$T11" add -A
run_lint "$T11" "$WORK/ruff" "$WORK/shellcheck"
expect "a tracked bin symlink is not counted as a second file" 0 '^lint: ok \(2 python files, 2 shell files\)$'
if grep -E -q 'plugins/p/bin/orc-' "$WORK/calls.log"; then
    FAILED=$((FAILED + 1)); echo "FAIL: a symlink under bin/ was passed to a linter"
else
    PASSED=$((PASSED + 1))
fi

NOGIT=$WORK/not-a-repo
mkdir -p "$NOGIT"
run_lint "$NOGIT" "$WORK/ruff" "$WORK/shellcheck"
expect "a tree git cannot list FAILs" 1 '^lint: FAIL \('

printf 'test_lint: %s passed, %s failed\n' "$PASSED" "$FAILED"
[ "$FAILED" -eq 0 ]
