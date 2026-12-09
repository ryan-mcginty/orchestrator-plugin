#!/bin/sh
# Start a hook's python only in the sessions it acts in. One rule, here and nowhere else (the python hooks do not
# re-check it): usage `gate.sh <mode> <script.py>`.
#   marked  run when this session is marked      (<data dir>/active/<session id> exists)
#   seam    run when marked, or when the option seam_all_sessions is true
#   state   run when marked, or when the session is watched (<data dir>/watch/<session id>/ exists)
# The data dir is $CLAUDE_PLUGIN_DATA and the session id $CLAUDE_CODE_SESSION_ID, both in every hook's environment.
# When either is missing, or the id is not one the markers can name, the script runs: a plain session then gets the
# behaviour it had before the gate. An unknown mode exits 0. `exec` keeps python's parent the Claude process.

mode=$1
script=$2
d=$CLAUDE_PLUGIN_DATA
s=$CLAUDE_CODE_SESSION_ID

# opt_is <value> <want>: the value, whitespace-trimmed, equals true or false in any letter case. Mirrors config._bool
# on ASCII values; python's str.strip also trims a few non-ASCII characters this does not.
opt_is() {
    v=$1
    v=${v#"${v%%[![:space:]]*}"}
    v=${v%"${v##*[![:space:]]}"}
    case $2 in
        true) case $v in [Tt][Rr][Uu][Ee]) return 0 ;; esac ;;
        false) case $v in [Ff][Aa][Ll][Ss][Ee]) return 0 ;; esac ;;
    esac
    return 1
}

run() {
    exec python3 "$script"
}

case $mode in
    marked | seam | state) ;;
    *) exit 0 ;;
esac

[ -n "$d" ] && [ -n "$s" ] || run
case $s in *[!A-Za-z0-9-]*) run ;; esac
[ "${#s}" -le 64 ] || run

[ -e "$d/active/$s" ] && run
case $mode in
    seam) opt_is "$CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS" true && run ;;
    state) [ -d "$d/watch/$s" ] && run ;;
esac
exit 0
