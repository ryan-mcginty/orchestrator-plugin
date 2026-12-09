#!/bin/sh
# Start the paradev hook's python only in a session the core plugin marked: usage `gate.sh marked <script.py>`.
# The core's data dir is derived from this plugin's: <base>/orchestrator-paradev-<marketplace> -> <base>/orchestrator-
# <marketplace> (names are <plugin>-<marketplace>, `-inline` for --plugin-dir). Whenever the marker cannot be read
# (no env, an odd layout, no `active` directory beside it: the core never ran there) the script runs, as it did before
# the gate. An unknown mode exits 0.

mode=$1
script=$2
d=$CLAUDE_PLUGIN_DATA
s=$CLAUDE_CODE_SESSION_ID

run() {
    exec python3 "$script"
}

[ "$mode" = marked ] || exit 0
[ -n "$d" ] && [ -n "$s" ] || run
case $s in *[!A-Za-z0-9-]*) run ;; esac
[ "${#s}" -le 64 ] || run
case $d in
    */orchestrator-paradev-*) core="${d%/orchestrator-paradev-*}/orchestrator-${d##*/orchestrator-paradev-}" ;;
    *) run ;;
esac
[ -d "$core/active" ] || run
[ -e "$core/active/$s" ] && run
exit 0
