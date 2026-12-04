#!/bin/sh
# Judges one `claude plugin validate --strict` run: strict-filter.sh <output-file> <exit-status>. Exit 0 when the run
# passed, or failed ONLY on the claude.ai bin/ warning; exit 1 otherwise (it prints why).
#
# Claude Code 2.1.336 warns "bin: claude.ai refuses a plugin with files in its bin/ folder, though Claude Code loads
# it" and --strict turns that warning into exit 1 (docs/platform-notes.md § Version). This plugin keeps bin/ (Claude
# Code is its target), so that one line is tolerated, matched by its stable parts, and nothing else is: another
# warning, an error, or the same line reworded (say, Claude Code itself refusing) fails.
# The header must read exactly one warning and the line is matched whole. The problem lines are the "  ❯ " lines before the "Provides:" section; the directory notes after it are informational.
[ $# -eq 2 ] || { echo "usage: strict-filter.sh <output-file> <exit-status>"; exit 1; }
out=$1; rc=$2
TOL='^  ❯ bin: claude\.ai refuses a plugin with files in its bin/ folder, though Claude Code loads it\. To publish there, move the files to another folder and run them by path\.$'
[ "$rc" -eq 0 ] && exit 0
[ "$rc" -eq 1 ] || { echo "exit $rc"; exit 1; }
grep -q '^✘ Validation failed (--strict treats warnings as errors)$' "$out" || { echo "not a warnings-only strict failure"; exit 1; }
# every header before the Provides section counts exactly one problem, and none is an error
hdr=$(awk '/^Provides:/ || /^Plugin directory checks/ {exit} /^(⚠|✘) Found / {print}' "$out")
[ "$(printf '%s\n' "$hdr" | grep -c .)" -eq 1 ] && [ "$hdr" = '⚠ Found 1 warning:' ] || { echo "problem headers: $(printf '%s' "$hdr" | tr '\n' '|')"; exit 1; }
indented=$(awk '/^Provides:/ || /^Plugin directory checks/ {exit} /^[ \t]/ && !/^  ❯ / {print}' "$out" | grep -c .)
[ "$indented" -eq 0 ] || { echo "$indented indented line(s) that are not problem lines"; exit 1; }
lines=$(awk '/^Provides:/ || /^Plugin directory checks/ {exit} /^  ❯ / {print}' "$out")
other=$(printf '%s\n' "$lines" | grep -v '^$' | grep -vc "$TOL" )
seen=$(printf '%s\n' "$lines" | grep -c "$TOL")
[ "$seen" -eq 1 ] && [ "$other" -eq 0 ] && exit 0
echo "$seen tolerated bin/ line(s), $other other problem line(s)"
exit 1
