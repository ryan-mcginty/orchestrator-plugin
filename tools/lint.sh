#!/bin/sh
# The one lint command: ruff on every Python file (extensionless bin scripts included), shellcheck on every shell
# script, a scan that every suppression names a rule code and a reason, and a check that no backup file is tracked.
# Run locally and by CI's `lint` suite.
#
# Shell scope: tools/*.sh, plugins/*/tests/*.sh, plugins/*/hooks/*.sh and the bin files whose shebang is sh or dash; a bash script elsewhere
# is not linted.
#
# The LAST line is the verdict (tools/ci-suites.sh reads it):
#   lint: ok (<n> python files, <m> shell files)     exit 0
#   lint: skipped (<why>)                            exit 0  (a tool missing or not the pinned version, locally)
#   lint: FAIL (<why>)                               exit 1
# A tool that is missing or not the pinned version is a skip locally and a FAIL when CI_REQUIRE_LINT is set. A skip
# never hides a finding: a tool that did run and found something is a FAIL. An empty file set is a FAIL, never ok.
#
# The pins live in tools/lint-requirements.txt (install: python3 -m pip install --require-hashes -r that file).
# The suppression scan needs neither tool, so it always runs.
#
# LINT_RUFF, LINT_SHELLCHECK  the tool commands (default `ruff`, `shellcheck`); tests point them at fakes
# LINT_ROOT                   the tree to lint (default: this repository)
# LINT_REQUIREMENTS           the pin file (default: tools/lint-requirements.txt)
# CI_REQUIRE_LINT             set: a missing or wrong-version tool is a FAIL
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(dirname "$HERE")
ROOT=${LINT_ROOT:-$REPO}
RUFF=${LINT_RUFF:-ruff}
SHELLCHECK=${LINT_SHELLCHECK:-shellcheck}
REQ=${LINT_REQUIREMENTS:-$HERE/lint-requirements.txt}
CONFIG=$REPO/ruff.toml

die() { printf 'lint: FAIL (%s)\n' "$*"; exit 1; }

WORK=$(mktemp -d) || die "cannot create a temp dir"
trap 'rm -rf "$WORK"' EXIT
cd "$ROOT" 2>/dev/null || die "cannot enter $ROOT"

want_ruff=$(sed -n 's/^ruff==\([^[:space:]\\]*\).*/\1/p' "$REQ" 2>/dev/null | head -n 1)
want_pkg=$(sed -n 's/^shellcheck-py==\([^[:space:]\\]*\).*/\1/p' "$REQ" 2>/dev/null | head -n 1)
[ -n "$want_ruff" ] && [ -n "$want_pkg" ] || die "no ruff or shellcheck-py pin in $REQ"
want_sc=${want_pkg%.*}   # the pip package adds one packaging digit to the release

# The file sets. Python: the one owner, tools/pyfiles.py. Shell: tools, test and hook scripts, plus bin files with a sh shebang.
python3 -B "$HERE/pyfiles.py" --root "$ROOT" > "$WORK/py.txt" 2> "$WORK/py.err" || die "file list: $(head -n 1 "$WORK/py.err")"
git ls-files -- 'tools/*.sh' 'plugins/*/tests/*.sh' 'plugins/*/hooks/*.sh' > "$WORK/sh.txt" 2> "$WORK/sh.err" || die "file list: $(head -n 1 "$WORK/sh.err")"
# a tracked symlink (an orc-* alias) is the file it points to, so it is not listed a second time
git ls-files -s -- 'plugins/*/bin/*' 2> "$WORK/bin.err" > "$WORK/bin.all" || die "file list: $(head -n 1 "$WORK/bin.err")"
awk -F'\t' '$1 !~ /^120000/ { print $2 }' "$WORK/bin.all" > "$WORK/bin.txt"
while IFS= read -r f; do
    if head -n 1 "$f" 2>/dev/null | grep -E -q '^#![[:space:]]*([^[:space:]]*/)?(env[[:space:]]+)?(sh|dash)([[:space:]]|$)'; then
        printf '%s\n' "$f" >> "$WORK/sh.txt"
    fi
done < "$WORK/bin.txt"
n=$(grep -c . "$WORK/py.txt")
m=$(grep -c . "$WORK/sh.txt")
[ "$n" -gt 0 ] || die "no python files"
[ "$m" -gt 0 ] || die "no shell files"

FAILS=""
SKIPS=""
OKS=""
add_fail() { if [ -n "$FAILS" ]; then FAILS="$FAILS; $1"; else FAILS=$1; fi; }
add_skip() { if [ -n "$SKIPS" ]; then SKIPS="$SKIPS, $1"; else SKIPS=$1; fi; }
add_ok() { if [ -n "$OKS" ]; then OKS="$OKS, $1 ok"; else OKS="$1 ok"; fi; }

# unusable <reason>: a missing or wrong-version tool is a skip, or a FAIL under CI_REQUIRE_LINT
unusable() {
    if [ -n "${CI_REQUIRE_LINT:-}" ]; then add_fail "$1"; else add_skip "$1"; fi
}

# 1. suppressions: a rule code AND a reason, always checked
BADN=0
: > "$WORK/bad.txt"
while IFS= read -r f; do
    grep -n -E '#[[:space:]]*(ruff:[[:space:]]*)?noqa' "$f" \
        | grep -v -E '#[[:space:]]*(ruff:[[:space:]]*)?noqa:[[:space:]]*[A-Z]+[0-9]+([[:space:]]*,[[:space:]]*[A-Z]+[0-9]+)*[[:space:]]+[^[:space:]]' \
        | sed "s|^|$f:|" >> "$WORK/bad.txt"
done < "$WORK/py.txt"
while IFS= read -r f; do
    grep -n -E '#[[:space:]]*shellcheck[[:space:]]+disable' "$f" \
        | grep -v -E '#[[:space:]]*shellcheck[[:space:]]+disable=SC[0-9]+(,SC[0-9]+)*[[:space:]]+#[[:space:]]*[^[:space:]]' \
        | sed "s|^|$f:|" >> "$WORK/bad.txt"
done < "$WORK/sh.txt"
BADN=$(grep -c . "$WORK/bad.txt")
if [ "$BADN" -gt 0 ]; then
    echo "suppressions without a rule code and a reason:"
    sed 's/^/  /' "$WORK/bad.txt"
    add_fail "suppressions $BADN"
fi

# 1b. stray backup files: a tracked name ending -E or -e (what BSD `sed -i -E` leaves on macOS), ~, .bak, .orig or .rej.
# Always checked; it needs neither tool. Only tracked files count: an untracked backup is not in the PR.
git -c core.quotePath=false ls-files > "$WORK/all.txt" 2> "$WORK/all.err" || die "file list: $(head -n 1 "$WORK/all.err")"
grep -E -- '(-E|-e|~|\.bak|\.orig|\.rej)$' "$WORK/all.txt" | sed 's/^/stray backup file: /' > "$WORK/stray.txt"
STRAYN=$(grep -c . "$WORK/stray.txt")
if [ "$STRAYN" -gt 0 ]; then
    cat "$WORK/stray.txt"
    if [ "$STRAYN" -eq 1 ]; then add_fail "stray backup file 1"; else add_fail "stray backup files $STRAYN"; fi
fi

# 2. ruff
if ! command -v "$RUFF" > /dev/null 2>&1; then
    unusable "ruff not installed"
else
    found=$("$RUFF" --version 2>/dev/null | sed -n 's/^ruff \([^[:space:]]*\).*/\1/p')
    if [ "$found" != "$want_ruff" ]; then
        unusable "ruff ${found:-unreadable}, pinned $want_ruff"
    else
        set --
        while IFS= read -r f; do set -- "$@" "$f"; done < "$WORK/py.txt"
        "$RUFF" check --no-cache --config "$CONFIG" "$@"
        rc=$?
        if [ "$rc" -eq 0 ]; then add_ok ruff; else add_fail "ruff exit $rc"; fi
    fi
fi

# 3. shellcheck
if ! command -v "$SHELLCHECK" > /dev/null 2>&1; then
    unusable "shellcheck not installed"
else
    found=$("$SHELLCHECK" --version 2>/dev/null | sed -n 's/^version:[[:space:]]*\([^[:space:]]*\).*/\1/p')
    if [ "$found" != "$want_sc" ]; then
        unusable "shellcheck ${found:-unreadable}, pinned $want_sc"
    else
        set --
        while IFS= read -r f; do set -- "$@" "$f"; done < "$WORK/sh.txt"
        "$SHELLCHECK" -s sh -S warning "$@"
        rc=$?
        if [ "$rc" -eq 0 ]; then add_ok shellcheck; else add_fail "shellcheck exit $rc"; fi
    fi
fi

if [ -n "$FAILS" ]; then
    printf 'lint: FAIL (%s)\n' "$FAILS"
    exit 1
fi
if [ -n "$SKIPS" ]; then
    if [ -n "$OKS" ]; then printf 'lint: skipped (%s; %s)\n' "$SKIPS" "$OKS"; else printf 'lint: skipped (%s)\n' "$SKIPS"; fi
    exit 0
fi
printf 'lint: ok (%s python files, %s shell files)\n' "$n" "$m"
