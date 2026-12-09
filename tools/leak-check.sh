#!/bin/sh
# leak-check.sh [--history | --message <file>] [--canary <file>] | --help
#
# Scans the repo for owner-identifying content. Exit 0 clean, 1 with one
# `where:pattern` line per hit, 2 when the check itself cannot be trusted
# (unreadable or empty pattern file, invalid regex, dead filter).
#
# Patterns: tools/leak-patterns.txt (case-sensitive) plus $LEAK_PATTERNS_PRIVATE
# (case-insensitive), minus tools/leak-allowlist.txt. Both pattern files, the
# allowlist and tools/leak-history-accepted.txt are excluded by path, in the tree
# scan and in the history scan.
#
# --history   also scans every commit message and diff (git log --all -p).
#             Author and committer emails are not checked. A diff line is scanned
#             without its leading diff marker. A generic hit listed
#             in tools/leak-history-accepted.txt is dropped.
# --message F scans only file F, as one commit message (a PR title and body), for
#             use before a PR is handed off: squash merge writes them into main.
# In a commit message (--message, and the message lines of --history) the "#N" right
# after a GitHub closing keyword (close, closes, closed, fix, fixes, fixed, resolve,
# resolves, resolved, any case; optional colon; one or more spaces; the keyword a
# whole word, so "prefixes" is not one) is not a hit, and neither is the one trailing
# " (#N)" on the subject; tracked files and diff lines get neither exemption.
# --canary F  the private pattern set must match at least one line of F, or the
#             check fails loudly (a filter that matches nothing proves nothing).
set -u

usage() {
    cat << 'EOF'
Usage: leak-check.sh [--history | --message <file>] [--canary <file>]
       leak-check.sh --help

Scans the tracked and untracked (not ignored) files for owner-identifying content.

  --history      also scan every commit message and diff (git log --all -p);
                 author and committer emails are not checked;
                 a diff line is scanned without its leading +, - or space;
                 a generic hit already on main and listed in
                 tools/leak-history-accepted.txt is dropped (see that file)
  --message FILE scan only FILE, as one commit message (line 1 the title, then the
                 body): generic and private
                 patterns, the allowlist, and the subject rule (one trailing
                 " (#N)" on the first line is dropped, and so is the "#N" right
                 after a closing keyword such as "Fixes"). Run it on a PR's title and
                 body before the PR is handed off, since squash merge writes both
                 into main. Not combinable with --history; an empty file exits 2
  --canary FILE  fail unless the private patterns match at least one line of FILE
  -h, --help     print this help and exit 0 without scanning

Patterns: tools/leak-patterns.txt (case-sensitive), plus the file named by
$LEAK_PATTERNS_PRIVATE (case-insensitive), minus tools/leak-allowlist.txt.

tools/leak-history-accepted.txt: one tab-separated line per accepted hit,
"<12-char sha><TAB><message or path><TAB><generic pattern><TAB><reason>". A hit is
dropped only when sha, location and pattern all match; location and reason are scanned. Private-pattern hits are
never dropped. The pattern must be a line of tools/leak-patterns.txt.

Exit: 0 clean; 1 hits, one "where:pattern" line each; 2 the check cannot be
trusted (an unreadable or empty pattern file or message file, an invalid regex or
accepted-hits line, a dead filter).
EOF
}

HISTORY=0
CANARY=""
MESSAGE=""
MESSAGE_SET=0
while [ $# -gt 0 ]; do
    case $1 in
        -h | --help)
            usage
            exit 0
            ;;
        --history) HISTORY=1 ;;
        --message)
            [ $# -ge 2 ] || {
                echo "leak-check: --message needs a file argument" >&2
                exit 2
            }
            shift
            case $1 in
                '' | -*)
                    echo "leak-check: --message needs a file argument, got: '$1'" >&2
                    exit 2
                    ;;
            esac
            MESSAGE=$1
            MESSAGE_SET=1
            ;;
        --canary)
            [ $# -ge 2 ] || {
                echo "leak-check: --canary needs a file argument" >&2
                exit 2
            }
            shift
            CANARY=$1
            ;;
        *)
            echo "leak-check: unknown argument: $1" >&2
            exit 2
            ;;
    esac
    shift
done

ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || {
    echo "leak-check: not inside a git repository" >&2
    exit 2
}
# A relative LEAK_PATTERNS_PRIVATE is relative to the caller, so resolve it before the cd.
case ${LEAK_PATTERNS_PRIVATE:-} in
    '' | /*) ;;
    *) LEAK_PATTERNS_PRIVATE=$(pwd -P)/$LEAK_PATTERNS_PRIVATE ;;
esac
# Likewise a relative --message file.
if [ "$MESSAGE_SET" -eq 1 ]; then
    [ "$HISTORY" -eq 0 ] || {
        echo "leak-check: --message cannot be combined with --history" >&2
        exit 2
    }
    case $MESSAGE in
        /*) ;;
        *) MESSAGE=$(pwd -P)/$MESSAGE ;;
    esac
fi
cd "$ROOT" || exit 2

GENERIC=tools/leak-patterns.txt
ALLOW=tools/leak-allowlist.txt
ACCEPTED=tools/leak-history-accepted.txt
PRIVATE=${LEAK_PATTERNS_PRIVATE:-}
WORK=$(mktemp -d "${TMPDIR:-/tmp}/leak-check.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail_guard() {
    echo "leak-check: $*" >&2
    exit 2
}

# strip <file> -> patterns, one per line, without comments and blanks
strip() { grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$1" || true; }

[ -r "$GENERIC" ] || fail_guard "missing $GENERIC"
strip "$GENERIC" > "$WORK/generic"
[ -s "$WORK/generic" ] || fail_guard "$GENERIC holds no patterns"
: > "$WORK/allow"
[ -r "$ALLOW" ] && strip "$ALLOW" > "$WORK/allow"

# Accepted history hits: "sha<TAB>location<TAB>pattern<TAB>reason" -> "sha:location:pattern" keys.
: > "$WORK/accepted"
if [ -r "$ACCEPTED" ]; then
    strip "$ACCEPTED" > "$WORK/accepted-lines"
    while IFS= read -r line; do
        printf '%s\n' "$line" | awk -F'\t' '
            NF != 4 || length($1) != 12 || $1 ~ /[^0-9a-f]/ || $2 == "" || $3 == "" || $4 == "" { exit 1 }'
        [ $? -eq 0 ] || fail_guard "malformed line in $ACCEPTED (want sha12, location, pattern, reason, tab-separated): $line"
    done < "$WORK/accepted-lines"
    awk -F'\t' '{ print $1 ":" $2 ":" $3 }' "$WORK/accepted-lines" > "$WORK/accepted"
    # The pattern field must be a generic pattern, so a private pattern is never written down or exempted here.
    awk -F'\t' '{ print $3 }' "$WORK/accepted-lines" | while IFS= read -r p; do
        grep -q -x -F -e "$p" "$WORK/generic" || fail_guard "accepted pattern is not a line of $GENERIC: $p"
    done
    [ $? -eq 0 ] || exit 2
fi

: > "$WORK/private"
if [ -n "$PRIVATE" ]; then
    [ -r "$PRIVATE" ] || fail_guard "LEAK_PATTERNS_PRIVATE is set but unreadable: $PRIVATE"
    strip "$PRIVATE" > "$WORK/private"
    [ -s "$WORK/private" ] || fail_guard "LEAK_PATTERNS_PRIVATE holds no patterns: $PRIVATE"
fi

# Every pattern must be a valid ERE in this grep (exit 2 means a regex error).
for set in generic private allow; do
    while IFS= read -r p; do
        printf '' | grep -E -e "$p" > /dev/null 2>&1
        [ $? -le 1 ] || fail_guard "invalid pattern in $set set: $p"
    done < "$WORK/$set"
done

# Canary for the generic set, built at runtime: each shape must hit, so a grep
# flavour that silently drops a construct (\b, intervals) cannot report clean.
{
    printf '%s\n' "/Use""rs/someone/x"
    printf '%s\n' "/ho""me/someone/x"
    printf '%s\n' "someone""@example.""org"
    printf '%s\n' '$'"12.50"
    printf '%s\n' "ABC""-123"
    printf '%s\n' "see #""77"
} > "$WORK/canary-generic"
n=$(grep -c -E -f "$WORK/generic" "$WORK/canary-generic")
[ "$n" -eq 6 ] || fail_guard "generic patterns matched $n of 6 canary lines: this grep cannot run them"

if [ -n "$CANARY" ]; then
    [ -r "$CANARY" ] || fail_guard "canary file unreadable: $CANARY"
    [ -s "$WORK/private" ] || fail_guard "--canary needs LEAK_PATTERNS_PRIVATE"
    grep -q -i -E -f "$WORK/private" "$CANARY" ||
        fail_guard "dead filter: the private patterns match no line of $CANARY"
fi

# Paths never scanned.
EXCL="$GENERIC
$ALLOW
$ACCEPTED"
if [ -n "$PRIVATE" ]; then
    PDIR=$(cd "$(dirname "$PRIVATE")" && pwd -P)
    RROOT=$(pwd -P)
    PREL=${PDIR#"$RROOT"}
    case $PDIR in
        "$RROOT"|"$RROOT"/*) EXCL="$EXCL
${PREL#/}${PREL:+/}$(basename "$PRIVATE")" ;;
    esac
fi
# A GitHub closing keyword ("Fixes #N") names this repo's own issue or PR, so in message text the "#N" right after one
# is dropped before matching. Only that token goes: the keyword stays and any other hit on the line still fires. The
# keyword must be a whole word, and "#" follows it after an optional ":" and one or more spaces. Used by the --message
# and --history awk programs only; tracked files and diff lines are never passed through it.
CLOSEKW_AWK='
function strip_closing(line,    out, m, h) {
    # The sentinel " " is the boundary before the first word, and after a stripped token it becomes "0", so a keyword
    # glued to the digits it follows is not a whole word. Case is matched by classes, not tolower(), so RSTART and
    # RLENGTH index the line itself whatever the locale does to a multibyte letter.
    out = ""
    line = " " line
    while (match(line, /[^A-Za-z0-9_]([Cc][Ll][Oo][Ss][Ee][SsDd]?|[Ff][Ii][Xx]([Ee][SsDd])?|[Rr][Ee][Ss][Oo][Ll][Vv][Ee][SsDd]?):? +#[0-9]+/)) {
        m = substr(line, RSTART, RLENGTH)
        h = index(m, "#")
        out = out substr(line, 1, RSTART + h - 2)
        line = "0" substr(line, RSTART + RLENGTH)
    }
    return substr(out line, 2)
}'
is_excluded() { printf '%s\n' "$EXCL" | grep -q -x -F -e "$1"; }

# --- build the corpus: parallel files of "where" and "text" lines -------------
: > "$WORK/where"
: > "$WORK/text"
emit() { # emit <where> reads stdin
    awk -v w="$1" -v wf="$WORK/where" -v tf="$WORK/text" '{ print w >> wf; print $0 >> tf }'
}

if [ "$MESSAGE_SET" -eq 1 ]; then
    # One commit message: the first line is the subject, so one trailing " (#N)" is dropped from it, as in history.
    [ -r "$MESSAGE" ] || fail_guard "message file unreadable: $MESSAGE"
    [ -s "$MESSAGE" ] || fail_guard "message file is empty: $MESSAGE"
    # A PR body edited on the web is often CRLF; a trailing CR would defeat the subject rule, so strip it.
    awk -v wf="$WORK/where" -v tf="$WORK/text" "$CLOSEKW_AWK"'
        { sub(/\r$/, "") }
        NR == 1 { sub(/ [(]#[0-9]+[)]$/, "") }
        { $0 = strip_closing($0) }
        { print "message" >> wf; print $0 >> tf }' "$MESSAGE"
else
    # NUL-separated, so a non-ASCII path is not quoted and skipped. The path itself is scanned too.
    git ls-files -z -c -o --exclude-standard | tr '\0' '\n' > "$WORK/files"
    while IFS= read -r f; do
        [ -f "$f" ] || continue
        is_excluded "$f" && continue
        printf '%s\n' "$f" | emit "$f"
        grep -I -q '' "$f" 2> /dev/null || continue
        emit "$f" < "$f"
    done < "$WORK/files"
    # The accepted file is excluded by path, but its free-text fields are not trusted: scan location and reason.
    [ -s "$WORK/accepted-lines" ] && awk -F'\t' '{ print $2; print $4 }' "$WORK/accepted-lines" | emit "$ACCEPTED"
fi

if [ "$HISTORY" -eq 1 ]; then
    # The prefixes are pinned because the awk reads each path from the " b/" in the diff header, and a repo that sets
    # diff.noprefix, diff.srcPrefix or diff.dstPrefix would otherwise write headers without it.
    # core.quotePath=false keeps a non-ASCII path out of the header's C-quoting. The log goes to a file, not a pipe, so
    # git's own exit status is read: a failure ends the check (exit 2) instead of scanning nothing and passing.
    git -c core.quotePath=false log --all -p --src-prefix=a/ --dst-prefix=b/ --format='@@COMMIT %H%n%w(0,4,4)%B' \
        > "$WORK/gitlog" 2> "$WORK/giterr" || fail_guard "git log failed: $(tr '\n' ' ' < "$WORK/giterr")"
    EXCL="$EXCL" awk -v wf="$WORK/where" -v tf="$WORK/text" "$CLOSEKW_AWK"'
            BEGIN { n = split(ENVIRON["EXCL"], a, "\n"); for (i = 1; i <= n; i++) ex[a[i]] = 1 }
            # GitHub squash-merges append " (#N)" to the subject (the first message line). That is this repo'"'"'s own
            # PR number, not a leak, so exactly one trailing one is dropped from the subject; nothing else is.
            /^@@COMMIT / { sha = substr($2, 1, 12); where = sha ":message"; skip = 0; subj = 1; indiff = 0; next }
            # %w(0,4,4) indents every message line by four spaces, and a real diff header starts in column 0, so a message
            # line cannot pass for one. The header test reads the line before the indent is dropped from message lines.
            { hdr = ($0 ~ /^diff --git /) }
            !indiff { sub(/^    /, "") }
            subj { subj = 0; if (where ~ /:message$/) sub(/ [(]#[0-9]+[)]$/, "") }
            # A message line that is not a diff header: the "#N" after a closing keyword is dropped. A real header (col 0,
            # before the first diff line) is left whole, so a path named like a closing keyword is read and labelled intact.
            !indiff && !hdr { $0 = strip_closing($0) }
            # A header is "diff --git a/P b/P" for a change in place, so P is taken by its known length (a path may itself
            # hold " b/"). A rename or copy has two different paths: the first " b/" is then the split.
            hdr {
                rest = substr($0, 12); n = length(rest); path = ""
                if (n % 2 == 1) {
                    l = (n - 5) / 2
                    if (substr(rest, 1, 2) == "a/" && substr(rest, l + 3, 3) == " b/" && substr(rest, 3, l) == substr(rest, l + 6, l)) path = substr(rest, 3, l)
                }
                if (path == "") { i = index($0, " b/"); path = substr($0, i + 3) }
                where = sha ":" path; skip = (path in ex); indiff = 1; next
            }
            # Inside a diff the first character is the diff marker (+, - or space), not content: left on, a line
            # that starts with a dotted decorator reads as an address. One marker is dropped; message lines are not.
            indiff && /^[-+ ]/ { $0 = substr($0, 2) }
            !skip { print where >> wf; print $0 >> tf }' "$WORK/gitlog"
fi

# --- scan ---------------------------------------------------------------------
scan_set() { # scan_set <patternfile> <case flag or empty>
    [ -s "$1" ] || return 0
    while IFS= read -r p; do
        # -o -n: "lineno:matched text"; the allowlist drops matches in full.
        grep -o -n $2 -E -e "$p" "$WORK/text" 2> /dev/null | while IFS= read -r hit; do
            ln=${hit%%:*}
            txt=${hit#*:}
            if [ -s "$WORK/allow" ] && printf '%s\n' "$txt" | grep -q -x -E -f "$WORK/allow"; then
                continue
            fi
            printf '%s:%s\n' "$(sed -n "${ln}p" "$WORK/where")" "$p"
        done
    done < "$1"
}
# Accepted history hits drop from the generic hits only: a private hit is a real leak and is never exempted.
scan_set "$WORK/generic" "" > "$WORK/hits-generic"
if [ -s "$WORK/accepted" ]; then
    grep -v -x -F -f "$WORK/accepted" "$WORK/hits-generic" > "$WORK/hits"
    [ $? -le 1 ] || fail_guard "cannot filter hits with $ACCEPTED"
else
    cp "$WORK/hits-generic" "$WORK/hits"
fi
scan_set "$WORK/private" "-i" >> "$WORK/hits"

if [ -s "$WORK/hits" ]; then
    sort -u "$WORK/hits"
    exit 1
fi
exit 0
