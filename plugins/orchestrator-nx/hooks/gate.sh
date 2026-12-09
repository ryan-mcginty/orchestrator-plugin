#!/bin/sh
# Start nx_wait.py only while the option nx_wait_enabled is true: usage `gate.sh <script.py>`. The option is off by
# default, so a session pays one `sh` instead of one python per Bash call. No marker test: the Nx lane protects the
# machine, so it applies in every session. The value test mirrors the core's gate (whitespace trimmed, any letter case).

v=$CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED
v=${v#"${v%%[![:space:]]*}"}
v=${v%"${v##*[![:space:]]}"}
case $v in
    [Tt][Rr][Uu][Ee]) exec python3 "$1" ;;
esac
exit 0
