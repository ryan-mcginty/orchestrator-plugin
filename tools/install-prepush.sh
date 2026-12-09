#!/bin/sh
# install-prepush.sh [--check]
#
# The owner's one-time step for a clone: installs a pre-push hook that runs the leak check on what a push publishes.
# The hook is a small shim in the clone's common hooks directory (shared by every worktree and every branch). It is
# not tracked, and no `core.hooksPath` points into the tree: a branch checked out here can neither add hooks that run
# at checkout nor weaken the check it is pushed through. The shim extracts `tools/` from refs/remotes/origin/main into
# a temporary directory and runs tools/prepush-check.sh from there, so the check is whatever origin's main holds as
# of the last fetch. (In a contributor's clone origin is their fork: its main must carry tools/ too.)
#
# Run it after a fetch that brought tools/prepush-check.sh into origin/main. It never overwrites a hook: remove an
# existing pre-push file yourself first (a later shim change is a reinstall). `--check` only reports whether the shim
# is installed and can run: a core.hooksPath set after the install makes git skip it silently.
# Exit 0 done or healthy, 1 `--check` found a problem, 2 refused (one line on stderr).
set -u

fail() {
    echo "install-prepush: $1" >&2
    exit "${2:-2}"
}

MODE=install
case ${1:-} in
    '') ;;
    --check) MODE=check ;;
    *) fail "unknown argument: $1" ;;
esac
[ $# -le 1 ] || fail "too many arguments"

git rev-parse --git-dir > /dev/null 2>&1 || fail "not inside a git repository"
COMMON=$(cd "$(git rev-parse --git-common-dir)" && pwd -P) || fail "cannot find the git directory"
HOOK=$COMMON/hooks/pre-push
TRUSTED=refs/remotes/origin/main

if [ "$MODE" = check ]; then
    [ -x "$HOOK" ] || fail "the pre-push shim is not installed or not executable" 1
    grep -q 'prepush-check.sh' "$HOOK" 2> /dev/null || fail "the pre-push hook here is not this shim" 1
    [ -z "$(git config --get core.hooksPath)" ] || fail "core.hooksPath is set: git runs no hook from $COMMON/hooks" 1
    echo "install-prepush: the pre-push shim is installed"
    exit 0
fi

[ -z "$(git config --get core.hooksPath)" ] || fail "core.hooksPath is set: git would not run the shim; unset it first"
[ ! -e "$HOOK" ] || fail "a pre-push hook already exists; remove it first, nothing was changed"
git rev-parse --verify -q "$TRUSTED" > /dev/null || fail "$TRUSTED does not exist; fetch first"
git cat-file -e "$TRUSTED:tools/prepush-check.sh" 2> /dev/null || fail "$TRUSTED does not carry tools/prepush-check.sh; fetch first"
mkdir -p "$COMMON/hooks" || fail "cannot create the hooks directory"

cat > "$HOOK" << 'SHIM'
#!/bin/sh
# Installed by tools/install-prepush.sh. Runs the leak check from origin's main, never from the checked-out branch.
# The ref is spelled in full: a local branch named origin/main must not stand in for it.
T=$(mktemp -d "${TMPDIR:-/tmp}/prepush-trusted.XXXXXX") || {
    echo "pre-push: leak check could not run: no temporary directory; push refused (git push --no-verify skips this check)" >&2
    exit 1
}
trap 'rm -rf "$T"' EXIT
trap 'exit 1' HUP INT TERM
git archive refs/remotes/origin/main tools 2> /dev/null | tar -x -C "$T" 2> /dev/null
if [ ! -f "$T/tools/prepush-check.sh" ]; then
    echo "pre-push: leak check could not run: no trusted copy of tools/ on refs/remotes/origin/main; push refused (git push --no-verify skips this check)" >&2
    exit 1
fi
sh "$T/tools/prepush-check.sh" "$@"
exit $?
SHIM
chmod 755 "$HOOK" || fail "cannot make the shim executable"
echo "install-prepush: installed the pre-push shim"
