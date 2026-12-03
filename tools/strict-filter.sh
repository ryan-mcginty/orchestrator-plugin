#!/bin/sh
# Judges one `claude plugin validate --strict` run: strict-filter.sh <output-file> <exit-status>. Exit 0 when the run
# passed, or failed ONLY on the claude.ai bin/ warning; exit 1 otherwise (it prints why).
#
# Claude Code 2.1.336 warns "bin: claude.ai refuses a plugin with files in its bin/ folder, though Claude Code loads
# it" and --strict turns that warning into exit 1 (docs/platform-notes.md § Version). This plugin keeps bin/ (Claude
# Code is its target), so that one line is tolerated, matched by its stable parts, and nothing else is: another
# warning, an error, or the same line reworded (say, Claude Code itself refusing) fails.
# The problem lines are the "  ❯ " lines before the "Provides:" section; the directory notes after it are informational.
out=$1; rc=$2
[ "$rc" -eq 0 ] && exit 0
[ "$rc" -eq 1 ] || { echo "exit $rc"; exit 1; }
grep -q '^✘ Validation failed (--strict treats warnings as errors)$' "$out" || { echo "not a warnings-only strict failure"; exit 1; }
lines=$(awk '/^Provides:/ || /^Plugin directory checks/ {exit} /^  ❯ / {print}' "$out")
other=$(printf '%s\n' "$lines" | grep -v '^$' | grep -vc '^  ❯ bin: claude\.ai refuses a plugin with files in its bin/ folder, though Claude Code loads it\.' )
seen=$(printf '%s\n' "$lines" | grep -c '^  ❯ bin: claude\.ai refuses a plugin with files in its bin/ folder, though Claude Code loads it\.')
[ "$seen" -eq 1 ] && [ "$other" -eq 0 ] && exit 0
echo "$seen tolerated bin/ line(s), $other other problem line(s)"
exit 1
