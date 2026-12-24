#!/bin/sh
# Two jobs, in this order, for every Bash call; usage `gate.sh <script.py>`:
#  1. While the option nx_daemon_idle_minutes is above 0, start `orch-nx-lane sweep` (it stops Nx daemons that sit idle),
#     at most once every 5 minutes per plugin data folder. The sweep runs in a new session with every stream on
#     /dev/null, so the hook returns at once and the sweep outlives it; the Bash call waits only for the one short
#     Python start that launches it. A failure here is never the call's failure: nothing below this block depends on it.
#  2. Start nx_wait.py only while the option nx_wait_enabled is true. The option is off by default, so a session pays one
#     `sh` instead of one python per Bash call. No marker test: the Nx lane protects the machine, so it applies in every
#     session. The value test mirrors the core's gate (whitespace trimmed, any letter case).

n=$CLAUDE_PLUGIN_OPTION_NX_DAEMON_IDLE_MINUTES
n=${n#"${n%%[![:space:]]*}"}
n=${n%"${n##*[![:space:]]}"}
case $n in
    '' | 0 | 0.0) ;;
    *)
        # owner-only (umask 077): the data folder then holds the stop log, which records worktree paths. The stamp is
        # written with `touch`, never a `:` redirection: a failed redirection on a special builtin ends a POSIX shell
        # (dash exits 2, which blocks the Bash call). touch also refreshes the mtime of a stamp that already exists.
        if [ -n "${CLAUDE_PLUGIN_DATA:-}" ] && (umask 077; mkdir -p "$CLAUDE_PLUGIN_DATA") 2>/dev/null; then
            stamp=$CLAUDE_PLUGIN_DATA/nx-idle-sweep
            if [ -z "$(find "$stamp" -mmin -5 2>/dev/null)" ] && (umask 077; touch "$stamp") 2>/dev/null; then
                # stdin is /dev/null: the hook's own stdin carries the payload nx_wait.py reads below
                python3 -I -c 'import subprocess, sys
d = subprocess.DEVNULL
subprocess.Popen([sys.argv[1], "sweep", "--idle-minutes", sys.argv[2], "--hook", sys.argv[3], "--log", sys.argv[4]],
                 stdin=d, stdout=d, stderr=d, start_new_session=True)' \
                    "${0%/hooks/gate.sh}/bin/orch-nx-lane" "$n" "$PWD" "$CLAUDE_PLUGIN_DATA/nx-idle-stops.log" \
                    </dev/null >/dev/null 2>&1
            fi
        fi
        ;;
esac

v=$CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED
v=${v#"${v%%[![:space:]]*}"}
v=${v%"${v##*[![:space:]]}"}
case $v in
    [Tt][Rr][Uu][Ee]) exec python3 "$1" ;;
esac
exit 0
