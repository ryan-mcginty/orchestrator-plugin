#!/bin/sh
# prepush-check.sh <remote name or url> <url>   (git's pre-push arguments; stdin: one line per pushed ref,
#                                                "<local ref> <local sha> <remote ref> <remote sha>")
#
# Runs tools/leak-check.sh --range over exactly what the push would publish and refuses the push (exit 1) on a hit or
# when the check cannot run. Installed git hooks run it from a copy of origin's main (tools/install-prepush.sh), never
# from the checked-out branch, so a branch cannot weaken the guard it is pushed through. `git push --no-verify` skips
# it; CI's leak check is the backstop.
#
# The range: each pushed tip, minus what the remote already holds: the old tip when it is known here, and the
# remote's tracking refs only when they provably describe this server (the remote is configured, its fetch and push
# URLs both equal the URL git pushes to, and no other remote's name starts with its name plus a slash). The pushed
# branch's own tracking ref never counts: a branch deleted on the server and pushed again keeps a stale local ref. When
# no tracking ref may be trusted the base is empty and the whole history of the tip is scanned.
set -u

HERE=$(cd "$(dirname "$0")" && pwd -P) || exit 1
REMOTE=${1:-}
URL=${2:-}
TAB=$(printf '\t')

# One line, always: the could-not-run message is the hook's own, and names the bypass.
refuse() {
    echo "pre-push: leak check could not run: $1; push refused (git push --no-verify skips this check)" >&2
    exit 1
}

WORK=$(mktemp -d "${TMPDIR:-/tmp}/prepush-check.XXXXXX") || refuse "no temporary directory"
trap 'rm -rf "$WORK"' EXIT
trap 'exit 1' HUP INT TERM

# A relative path would resolve against the worktree top here, which can be a file the branch itself tracks.
if [ -n "${LEAK_PATTERNS_PRIVATE:-}" ]; then
    case $LEAK_PATTERNS_PRIVATE in
        /*) ;;
        *) refuse "LEAK_PATTERNS_PRIVATE is not an absolute path" ;;
    esac
else
    echo "pre-push: LEAK_PATTERNS_PRIVATE is not set; private patterns not checked" >&2
fi

# Children (git, the checker) must not share this stdin.
cat > "$WORK/stdin"

# May this remote's tracking refs stand for what the server holds?
trusted=0
if fetch_url=$(git remote get-url "$REMOTE" 2> /dev/null) && push_url=$(git remote get-url --push "$REMOTE" 2> /dev/null) &&
    [ "$fetch_url" = "$URL" ] && [ "$push_url" = "$URL" ]; then
    trusted=1
    for other in $(git remote 2> /dev/null); do
        case $other in
            "$REMOTE"/*) trusted=0 ;;
        esac
    done
fi

: > "$WORK/pos"
: > "$WORK/neg"
set -- --range "$WORK/revs"
while IFS= read -r line || [ -n "$line" ]; do
    # shellcheck disable=SC2086 # the four fields are split on purpose
    set -- $line
    [ $# -ge 4 ] || continue
    lsha=$2
    rref=$3
    rsha=$4
    # Nothing is published by a delete (the local sha is all zeros; a SHA-256 repository sends 64 of them).
    case $lsha in
        *[!0]*) ;;
        *) continue ;;
    esac
    printf '%s\n' "$lsha" >> "$WORK/pos"
    printf '%s\t%s\n' "$rref" "$lsha" >> "$WORK/refs"
    case $rsha in
        *[!0]*)
            if git cat-file -e "$rsha^{commit}" 2> /dev/null; then
                printf '^%s\n' "$rsha" >> "$WORK/neg"
            fi
            ;;
    esac
    if [ "$trusted" = 1 ]; then
        own=""
        case $rref in
            refs/heads/*) own="refs/remotes/$REMOTE/${rref#refs/heads/}" ;;
        esac
        git for-each-ref --format='%(refname) %(objectname)' "refs/remotes/$REMOTE/" 2> /dev/null |
            while read -r name sha; do
                [ "$name" = "$own" ] && continue
                printf '^%s\n' "$sha"
            done >> "$WORK/neg"
    fi
done < "$WORK/stdin"

# Nothing to publish (only deletes, or nothing at all): nothing to check.
[ -s "$WORK/pos" ] || exit 0
cat "$WORK/pos" "$WORK/neg" | sort -u > "$WORK/revs"

set -- --range "$WORK/revs"
if [ -s "$WORK/refs" ]; then
    while IFS="$TAB" read -r rref lsha; do
        set -- "$@" --ref "$rref" "$lsha"
    done < "$WORK/refs"
fi

sh "$HERE/leak-check.sh" "$@" > "$WORK/out" 2> "$WORK/err"
rc=$?
case $rc in
    0) exit 0 ;;
    1)
        cat "$WORK/out"
        echo "pre-push: leak check hit; push refused (git push --no-verify skips this check)" >&2
        exit 1
        ;;
    *)
        reason=$(sed -n '1s/^leak-check: //p' "$WORK/err")
        refuse "${reason:-leak-check.sh exited $rc}"
        ;;
esac
