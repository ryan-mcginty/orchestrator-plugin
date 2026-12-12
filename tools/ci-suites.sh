#!/bin/sh
# Runs every test suite that costs no Claude usage and judges each one by its own pass line, not only its exit status
# (a suite once shipped `1 failed` beside exit 0). One `suite: <name> ok|FAIL (<reason>)` line per suite; exit 1
# when any suite failed. Run from anywhere; it works at the repository root.
#
# A suite is `<name>|<pass-line ERE>|<command>`. It passes only when the command exits 0 AND the last non-empty line of
# its output matches the ERE (a count in the ERE is written `[1-9][0-9]*`, so a suite that ran nothing fails). The ERE
# field ends at the next `|`, so an alternation inside it is written `<OR>`. The unit suite, the lane suite and the
# lint suite also get the checks below.
#
# CI_SUITES_ONLY      newline-separated suites in that form, replacing the default set (the tests inject fakes).
# CI_REQUIRE_PY      a `<major>.<minor>` the python3 must be (CI sets 3.9); unset = any, the version is only printed.
# CI_UNIT_FLOOR       fewest unit tests that may run (default 1300; the suite had 1367 when the floor was set).
# CI_UNIT_SHARDS     how many parallel processes the unit suite runs in (default 1: one process over every file; CI sets more).
#                     tools/unit-shards.py sums the shards into one `Ran <n> tests` and one `OK (skipped=<k>)` line, so the floor
#                     and the skip count below judge the whole suite.
# CI_EXPECT_UNIT_SKIPS, CI_EXPECT_LANE_SKIPS
#                     the exact skip count the unit or lane suite must report on this platform; unset = not compared.
# CI_SUITES_SKIP     space-separated suite names not to run (printed as `skipped`; tools/acceptance.sh --suites skips `lane`).
# CI_SUITES_NAMES    space-separated suite names to run, and only those; unset or empty = every suite. CI sets `lane` on the
#                     lane-linux and lane-macos jobs, which run that suite beside the unit jobs (those skip it). A name not
#                     in the active set is an error (exit 2, nothing runs). CI_SUITES_SKIP still applies on top. The suites
#                     themselves never see it, so a nested ci-suites.sh runs its own list.
# CI_SUITES_LOGDIR    where each suite's whole output is kept (default: a new temp dir, printed).
# CI_REQUIRE_LINT     set: the lint suite must end `lint: ok`, so a missing or wrong-version linter fails it (CI sets 1 on
#                     unit-linux); unset, that suite prints `suite: lint skipped (<reason>)` instead of ok.
# LINT_RUFF, LINT_SHELLCHECK, LINT_ROOT, LINT_REQUIREMENTS
#                     read by tools/lint.sh (the tool commands, the tree and the pin file); see its header.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT" || exit 2
LOGDIR=${CI_SUITES_LOGDIR:-$(mktemp -d)} || { echo "ci-suites: cannot create a log directory" >&2; exit 2; }
mkdir -p "$LOGDIR" || { echo "ci-suites: cannot create $LOGDIR" >&2; exit 2; }
FLOOR=${CI_UNIT_FLOOR:-1300}
FAILED=0

DEFAULT_SUITES='unit|^OK( \([a-z0-9=, ]+\))?$|python3 -B tools/unit-shards.py --shards "${CI_UNIT_SHARDS:-1}"
lane|^test_lane: [1-9][0-9]* checks, 0 failed, [0-9]+ skipped$|sh plugins/orchestrator/tests/test_lane.sh
prereqs|^test_prereqs: [1-9][0-9]* checks, 0 failed$|sh plugins/orchestrator/tests/test_prereqs.sh
leak-check-tests|^[1-9][0-9]* passed, 0 failed$|sh tools/test_leak_check.sh
section-refs|^0 dangling of [1-9][0-9]* reference\(s\) checked$|python3 tools/check-section-refs.py
lint|^lint: (ok \([1-9][0-9]* python files, [1-9][0-9]* shell files\)<OR>skipped \(.+\))$|sh tools/lint.sh
lint-tests|^test_lint: [1-9][0-9]* passed, 0 failed$|sh tools/test_lint.sh'

verdict() { # verdict <name> ok|FAIL [reason]
    if [ "$2" = ok ]; then
        printf 'suite: %s ok\n' "$1"
    else
        printf 'suite: %s FAIL (%s)\n' "$1" "$3"
        FAILED=1
        # the log is the only copy of why: show the last lines of it here, in the job log
        echo "----- last 60 lines of $1 -----"
        tail -n 60 "$LOGDIR/$1.log"
        echo "----- end of $1 -----"
    fi
}

# extras <name> <log>: prints a reason and returns 1 when a suite-specific check fails
extras() {
    case $1 in
    unit)
        n=$(sed -n 's/^Ran \([0-9][0-9]*\) tests\{0,1\} in .*/\1/p' "$2" | tail -n 1)
        [ -n "$n" ] || { echo "no 'Ran <n> tests' line"; return 1; }
        [ "$n" -ge "$FLOOR" ] || { echo "ran $n tests, below the floor $FLOOR"; return 1; }
        if [ -n "${CI_EXPECT_UNIT_SKIPS:-}" ]; then
            s=$(tail -n 1 "$2" | sed -n 's/.*skipped=\([0-9][0-9]*\).*/\1/p')
            [ "${s:-0}" = "$CI_EXPECT_UNIT_SKIPS" ] || { echo "skipped ${s:-0} unit tests, expected $CI_EXPECT_UNIT_SKIPS"; return 1; }
        fi ;;
    lint)
        if [ -n "${CI_REQUIRE_LINT:-}" ]; then
            tail -n 1 "$2" | grep -q '^lint: ok' || { echo "CI_REQUIRE_LINT is set and lint did not end 'lint: ok'"; return 1; }
        fi ;;
    lane)
        if [ -n "${CI_EXPECT_LANE_SKIPS:-}" ]; then
            s=$(tail -n 1 "$2" | sed -n 's/^.* \([0-9][0-9]*\) skipped$/\1/p')
            [ "${s:-}" = "$CI_EXPECT_LANE_SKIPS" ] || { echo "lane skipped ${s:-?} checks, expected $CI_EXPECT_LANE_SKIPS"; return 1; }
        fi ;;
    esac
    return 0
}

python3 --version
if [ -n "${CI_REQUIRE_PY:-}" ]; then
    [ "$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')" = "$CI_REQUIRE_PY" ] || { echo "ci-suites: python3 is not $CI_REQUIRE_PY" >&2; exit 1; }
fi

echo "logs: $LOGDIR"
SUITES=${CI_SUITES_ONLY-$DEFAULT_SUITES}   # unset = the default set; set but empty = no suites, which fails below
TMPLIST=$(mktemp) || { echo "ci-suites: cannot create the suite list" >&2; exit 2; }
trap 'rm -f "$TMPLIST"' EXIT
printf '%s\n' "$SUITES" > "$TMPLIST" || { echo "ci-suites: cannot write the suite list" >&2; exit 2; }
if [ -n "${CI_SUITES_NAMES:-}" ]; then
    # checked against the active set before anything runs, so a misspelt name cannot pass over zero suites; names are
    # compared as plain strings (no globbing of the list, no pattern match against the suite names)
    set -f
    for want in $CI_SUITES_NAMES; do
        found=
        while IFS= read -r entry; do
            [ "${entry%%|*}" = "$want" ] && found=1
        done < "$TMPLIST"
        [ -n "$found" ] || { echo "ci-suites: CI_SUITES_NAMES names no suite called '$want'" >&2; exit 2; }
    done
    set +f
fi
RAN=0
while IFS= read -r entry; do
    [ -n "$entry" ] || continue
    name=${entry%%|*}
    rest=${entry#*|}
    ere=$(printf '%s\n' "${rest%%|*}" | sed 's/<OR>/|/g')
    cmd=${rest#*|}
    if [ -n "${CI_SUITES_NAMES:-}" ]; then
        case " $CI_SUITES_NAMES " in *" $name "*) ;; *) continue ;; esac
    fi
    case " ${CI_SUITES_SKIP:-} " in *" $name "*) printf 'suite: %s skipped (CI_SUITES_SKIP)\n' "$name"; continue ;; esac
    log=$LOGDIR/$name.log
    RAN=$((RAN + 1))
    (unset CI_SUITES_NAMES; exec sh -c "$cmd") > "$log" 2>&1 </dev/null
    rc=$?
    last=$(grep -v '^[[:space:]]*$' "$log" | tail -n 1)
    if [ "$rc" -ne 0 ]; then
        verdict "$name" FAIL "exit $rc; last line: $last"
    elif ! printf '%s\n' "$last" | grep -E -q "$ere"; then
        verdict "$name" FAIL "last line does not match the pass line; got: $last"
    elif ! reason=$(extras "$name" "$log"); then
        verdict "$name" FAIL "$reason"
    elif [ "$name" = lint ] && printf '%s\n' "$last" | grep -q '^lint: skipped'; then
        # not a pass: nothing was linted, and a gate reader must be able to tell
        printf 'suite: lint skipped (%s)\n' "$(printf '%s\n' "$last" | sed 's/^lint: skipped (\(.*\))$/\1/')"
    else
        verdict "$name" ok
        printf '  %s\n' "$last"
        # the sharded unit suite's per-shard seconds, so a lopsided split shows in the job log
        [ "$name" = unit ] && grep -E '^(unit-shards:|shard [0-9]+ done)' "$log"
    fi
done < "$TMPLIST"

[ "$RAN" -gt 0 ] || { echo "ci-suites: no suite ran" >&2; exit 1; }
[ "$FAILED" -eq 0 ]
