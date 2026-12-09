#!/bin/sh
# Tests for leak-check.sh. Every planted string is assembled at runtime so this
# file never contains a string the check would flag.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
PASS=0
FAIL=0
TMP=$(mktemp -d "${TMPDIR:-/tmp}/leak-test.XXXXXX")
trap 'rm -rf "$TMP"' EXIT INT TERM

# --- planted strings, built by concatenation ---------------------------------
MAC_HOME="/Use""rs/jdoe/work"
LIN_HOME="/ho""me/jdoe/work"
MAIL="jdoe""@example.""com"
MONEY='$'"12""34.50"
TICKET="ABC""-1234"
PRNUM="see #""4321"
PRIV_WORD="zorb""lax"
BAD_ID="jdoe""@corp.example"
GOOD_ID="u+1""@users.noreply.github.com"
DECO="@py""test.mark.skip"

ok() { PASS=$((PASS + 1)); printf 'ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf 'FAIL %s\n' "$1"; }

# new_repo <name>: a clean repo with the tools copied in and one clean commit.
new_repo() {
    R="$TMP/$1"
    mkdir -p "$R/tools"
    cp "$HERE/leak-check.sh" "$HERE/leak-patterns.txt" "$HERE/leak-allowlist.txt" "$HERE/leak-history-accepted.txt" "$R/tools/"
    (
        cd "$R" || exit 1
        git init -q .
        git config user.email "$GOOD_ID"
        git config user.name "Test"
        git config commit.gpgsign false
        printf 'hello world\n' > README.md
        git add -A
        git commit -q -m "chore: seed"
    )
}

# run <repo> [args...]: sets RC and OUT.
run() {
    r=$1
    shift
    OUT=$(cd "$r" && sh tools/leak-check.sh "$@" 2>&1)
    RC=$?
}

expect() { # expect <name> <rc> [substring]
    name=$1
    want=$2
    sub=${3:-}
    if [ "$RC" -ne "$want" ]; then
        bad "$name (rc=$RC, want $want): $OUT"
        return
    fi
    if [ -n "$sub" ]; then
        case $OUT in
            *"$sub"*) ;;
            *) bad "$name (output lacks '$sub'): $OUT"; return ;;
        esac
    fi
    ok "$name"
}

sha12() { (cd "$1" && git rev-parse "${2:-HEAD}" | cut -c1-12); }
commit_all() { (cd "$1" && git add -A && git commit -q -m "$2"); }

# --- 1. clean tree -----------------------------------------------------------
new_repo clean
run "$TMP/clean"
expect "clean tree exits 0" 0

# --- 2. private pattern hit (with positive control: absent -> clean) ---------
new_repo priv
printf '%s\n' "$PRIV_WORD" > "$TMP/priv.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/priv.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/priv"
expect "private patterns, nothing planted -> clean" 0
printf 'x %s y\n' "$PRIV_WORD" > "$TMP/priv/notes.md"
run "$TMP/priv"
expect "private pattern hit exits 1 and names pattern" 1 "$PRIV_WORD"
case $OUT in *notes.md*) ok "hit names the file" ;; *) bad "hit names the file: $OUT" ;; esac
printf 'x %s y\n' "$(printf '%s' "$PRIV_WORD" | tr a-z A-Z)" > "$TMP/priv/notes.md"
run "$TMP/priv"
expect "private patterns are case-insensitive" 1
unset LEAK_PATTERNS_PRIVATE

# --- 3. generic shapes -------------------------------------------------------
for pair in "macOS home path|$MAC_HOME" "Linux home path|$LIN_HOME" "email|$MAIL" \
    "dollar figure|$MONEY" "ticket key|$TICKET" "PR number|$PRNUM"; do
    label=${pair%%|*}
    text=${pair#*|}
    new_repo shape
    printf '%s\n' "$text" > "$TMP/shape/f.txt"
    run "$TMP/shape"
    expect "caught: $label" 1
    rm -rf "$TMP/shape"
done

# placeholders and ordinary text are NOT flagged (negative controls)
new_repo placeholders
{
    printf '%s\n' "path: /Use""rs/<partner>/x and /ho""me/\$USER/y and ~/.claude"
    printf '%s\n' "enc UTF""-8 and SHA""-256 and a shell \$1 \$0 and PORT=8080"
} > "$TMP/placeholders/f.txt"
run "$TMP/placeholders"
expect "placeholders and allowlisted names are clean" 0

# --- 4. the patterns and allowlist files may hold the very strings -----------
new_repo selfref
printf '%s\n' "$MAC_HOME" >> "$TMP/selfref/tools/leak-allowlist.txt"
printf '%s\n' "$MAC_HOME" >> "$TMP/selfref/tools/leak-patterns.txt"
commit_all "$TMP/selfref" "chore: tweak lists"
run "$TMP/selfref" --history
expect "pattern/allowlist files inside the tree do not self-flag (tree+history)" 0
printf '%s\n' "$MAC_HOME" > "$TMP/selfref/elsewhere.txt"
run "$TMP/selfref"
expect "control: same string in another file is caught" 1

# private patterns file kept inside the tree is excluded by path
new_repo privin
printf '%s\n' "$PRIV_WORD" > "$TMP/privin/mine.private"
LEAK_PATTERNS_PRIVATE="$TMP/privin/mine.private"
export LEAK_PATTERNS_PRIVATE
run "$TMP/privin"
expect "private patterns file inside the tree is not scanned" 0
printf 'a %s\n' "$PRIV_WORD" > "$TMP/privin/other.txt"
run "$TMP/privin"
expect "control: private pattern still caught elsewhere" 1
unset LEAK_PATTERNS_PRIVATE

# --- 5. history: a leak committed then deleted -------------------------------
new_repo hist
printf 'k %s\n' "$MAIL" > "$TMP/hist/tmp.txt"
commit_all "$TMP/hist" "chore: add"
(cd "$TMP/hist" && git rm -q tmp.txt && git commit -q -m "chore: remove")
run "$TMP/hist"
expect "deleted leak: tree-only scan is clean (control)" 0
run "$TMP/hist" --history
expect "deleted leak: --history catches it" 1
(cd "$TMP/hist" && git commit -q --allow-empty -m "fix: thing $PRNUM")
new_repo histmsg
(cd "$TMP/histmsg" && git commit -q --allow-empty -m "fix: thing $PRNUM")
run "$TMP/histmsg" --history
expect "commit message leak caught by --history" 1

# --- 5a. history: a diff line is scanned without its diff marker ---------------
# A top-level dotted decorator line reads as an address only through the "+" or "-" the diff puts in front of it.
new_repo deco_add
printf '%s\ndef t():\n    pass\n' "$DECO" > "$TMP/deco_add/t.py"
commit_all "$TMP/deco_add" "test: add a decorated test"
run "$TMP/deco_add" --history
expect "an added dotted decorator line passes --history" 0
new_repo deco_del
printf '%s\ndef t():\n    pass\n' "$DECO" > "$TMP/deco_del/t.py"
commit_all "$TMP/deco_del" "test: add a decorated test"
printf 'def t():\n    pass\n' > "$TMP/deco_del/t.py"
commit_all "$TMP/deco_del" "test: drop the decorator"
run "$TMP/deco_del" --history
expect "a removed dotted decorator line passes --history" 0
new_repo deco_real
printf '%s %s\n' "$DECO" "$MAIL" > "$TMP/deco_real/t.py"
commit_all "$TMP/deco_real" "test: add a line"
run "$TMP/deco_real" --history
expect "control: a real address after a decorator on the same line is caught" 1
new_repo deco_msg
(cd "$TMP/deco_msg" && git commit -q --allow-empty -m "docs: note" -m "+$DECO")
run "$TMP/deco_msg" --history
expect "control: a message line is not stripped, so its leading + still reads as an address" 1
# A message line that looks like a diff header must not switch diff mode on: it would skip the rest of the message
# (an excluded path) or hide its own line.
HDR_EXCL="diff --""git a/tools/leak-patterns.txt b/tools/leak-patterns.txt"
new_repo hdr_skip
(cd "$TMP/hdr_skip" && git commit -q --allow-empty -m "docs: note" -m "$(printf '%s\n%s' "$HDR_EXCL" "$MAIL")")
run "$TMP/hdr_skip" --history
expect "a message line shaped like a header for an excluded path does not hide the next line" 1
new_repo hdr_self
(cd "$TMP/hdr_self" && git commit -q --allow-empty -m "docs: note" -m "diff --""git a/f b/f $MAIL")
run "$TMP/hdr_self" --history
expect "a message line shaped like a header is itself scanned" 1
new_repo hdr_priv
printf '%s\n' "$PRIV_WORD" > "$TMP/hdr_priv.private"
(cd "$TMP/hdr_priv" && git commit -q --allow-empty -m "docs: note" -m "$(printf '%s\n%s' "$HDR_EXCL" "$PRIV_WORD later")")
LEAK_PATTERNS_PRIVATE="$TMP/hdr_priv.private"
export LEAK_PATTERNS_PRIVATE
run "$TMP/hdr_priv" --history
expect "a private pattern on the line after a header-shaped message line is caught" 1
unset LEAK_PATTERNS_PRIVATE
# The indent that keeps message lines apart from diff lines must not disturb an empty message or a message line that
# already starts with spaces. The six-space header case guards against widening the header test to leading spaces.
new_repo msg_empty
printf '%s\n' "$MAIL" > "$TMP/msg_empty/e.txt"
(cd "$TMP/msg_empty" && git add -A && git commit -q --allow-empty-message -m "")
MSG_EMPTY_SHA=$(sha12 "$TMP/msg_empty")
run "$TMP/msg_empty" --history
expect "a commit with an empty message still has its diff scanned" 1 "$MSG_EMPTY_SHA:e.txt"
new_repo msg_deep
printf '%s\n' "$PRIV_WORD" > "$TMP/msg_deep.private"
(cd "$TMP/msg_deep" && git commit -q --allow-empty --cleanup=verbatim -m "docs: note" -m "      $PRIV_WORD later")
MSG_DEEP_SHA=$(sha12 "$TMP/msg_deep")
LEAK_PATTERNS_PRIVATE="$TMP/msg_deep.private"
export LEAK_PATTERNS_PRIVATE
run "$TMP/msg_deep" --history
expect "a message line with six leading spaces is still scanned, at the message" 1 "$MSG_DEEP_SHA:message"
unset LEAK_PATTERNS_PRIVATE
new_repo msg_deephdr
(cd "$TMP/msg_deephdr" && git commit -q --allow-empty --cleanup=verbatim -m "docs: note" -m "$(printf '      %s\n%s' "$HDR_EXCL" "$MAIL")")
run "$TMP/msg_deephdr" --history
expect "a message line of spaces then header text does not switch diff mode on" 1
# A repo that sets diff.noprefix writes no a/ b/ in its diff headers, which the scan reads the path from.
new_repo noprefix
(cd "$TMP/noprefix" && git config diff.noprefix true && mkdir sub && printf '%s\n' "$MAIL" > sub/n.txt && git add -A && git commit -q -m "docs: add")
NOPREFIX_SHA=$(sha12 "$TMP/noprefix")
run "$TMP/noprefix" --history
expect "diff.noprefix does not change the path the history scan reports" 1 "$NOPREFIX_SHA:sub/n.txt"
# A git failure in the history scan must fail the check (exit 2) with git's message, never read as a clean scan. The
# seam is a git on PATH that fails only for `log` and hands every other call to the real git.
REAL_GIT=$(command -v git)
mkdir -p "$TMP/failgit"
printf '#!/bin/sh\nfor a in "$@"; do\n    if [ "$a" = log ]; then echo "fatal: planted failure" >&2; exit 128; fi\ndone\nexec "%s" "$@"\n' "$REAL_GIT" > "$TMP/failgit/git"
chmod +x "$TMP/failgit/git"
new_repo gitfail
OLD_PATH=$PATH
PATH="$TMP/failgit:$PATH"
run "$TMP/gitfail" --history
HIST_RC=$RC
HIST_OUT=$OUT
run "$TMP/gitfail"
PATH=$OLD_PATH
TREE_RC=$RC
TREE_OUT=$OUT
RC=$HIST_RC
OUT=$HIST_OUT
expect "a failing git log makes --history exit 2 and print git's message" 2 "planted failure"
RC=$TREE_RC
OUT=$TREE_OUT
expect "control: the same git (shim on PATH) does not disturb a tree-only scan" 0
# Non-ASCII, a path that holds " b/", and an unusual prefix config: each hit is located by its real path.
EACUTE=$(printf '\303\251')
new_repo nonascii
printf '%s\n' "$MAIL" > "$TMP/nonascii/$EACUTE.txt"
(cd "$TMP/nonascii" && git add -A && git commit -q -m "docs: add")
NONASCII_SHA=$(sha12 "$TMP/nonascii")
run "$TMP/nonascii" --history
expect "a non-ASCII path is located by its real name" 1 "$NONASCII_SHA:$EACUTE.txt"
new_repo spaceb
mkdir "$TMP/spaceb/x b"
printf '%s\n' "$MAIL" > "$TMP/spaceb/x b/y.txt"
(cd "$TMP/spaceb" && git add -A && git commit -q -m "docs: add")
SPACEB_SHA=$(sha12 "$TMP/spaceb")
run "$TMP/spaceb" --history
expect "a path that contains ' b/' is located by its real name" 1 "$SPACEB_SHA:x b/y.txt"
new_repo srcdst
(cd "$TMP/srcdst" && git config diff.srcPrefix S/ && git config diff.dstPrefix D/ && mkdir sub && printf '%s\n' "$MAIL" > sub/n.txt && git add -A && git commit -q -m "docs: add")
SRCDST_SHA=$(sha12 "$TMP/srcdst")
run "$TMP/srcdst" --history
expect "diff.srcPrefix and diff.dstPrefix do not change the path the scan reports" 1 "$SRCDST_SHA:sub/n.txt"
new_repo col0
printf '%s\n' "$MAIL" > "$TMP/col0/a.txt"
commit_all "$TMP/col0" "docs: add a file"
COL0_SHA=$(sha12 "$TMP/col0")
(cd "$TMP/col0" && git rm -q a.txt && git commit -q -m "docs: drop it")
run "$TMP/col0"
expect "control: a deleted whole-line address is clean in the tree scan" 0
run "$TMP/col0" --history
expect "control: a deleted whole-line address is caught by --history, at its adding commit" 1 "$COL0_SHA:a.txt"

# --- 5b. squash-merge subjects: only a trailing "(#N)" on the subject is allowed in history ---
SQ="(#""12)"
new_repo sq
(cd "$TMP/sq" && git commit -q --allow-empty -m "feat: add the thing $SQ")
run "$TMP/sq" --history
expect "squash subject with a trailing (#N) passes --history" 0
new_repo sqmid
(cd "$TMP/sqmid" && git commit -q --allow-empty -m "fix: see #""12 now")
run "$TMP/sqmid" --history
expect "control: a bare #N mid-subject is still caught" 1
new_repo sqparen
(cd "$TMP/sqparen" && git commit -q --allow-empty -m "fix: $SQ then more")
run "$TMP/sqparen" --history
expect "control: (#N) that is not trailing is still caught" 1
new_repo sqbody
(cd "$TMP/sqbody" && git commit -q --allow-empty -m "feat: add the thing $SQ" -m "refs $SQ")
run "$TMP/sqbody" --history
expect "control: (#N) in the message body is still caught" 1
new_repo sqfile
printf 'notes %s\n' "$SQ" > "$TMP/sqfile/n.txt"
commit_all "$TMP/sqfile" "feat: add notes $SQ"
(cd "$TMP/sqfile" && git rm -q n.txt && git commit -q -m "chore: drop notes")
run "$TMP/sqfile" --history
expect "control: #N in file content is still caught in history" 1
new_repo sqtwo
(cd "$TMP/sqtwo" && git commit -q --allow-empty -m "feat: a (#""11) b $SQ")
run "$TMP/sqtwo" --history
expect "control: only the one trailing (#N) is allowed" 1

# --- 5c. a closing keyword's #N passes in a commit message, never in a file or diff ---
new_repo kwhist
(cd "$TMP/kwhist" && git commit -q --allow-empty -m "fix: do it" -m "Closes #""12")
run "$TMP/kwhist" --history
expect "a history commit message with 'Closes #N' passes --history" 0
new_repo kwhistbad
(cd "$TMP/kwhistbad" && git commit -q --allow-empty -m "fix: do it" -m "Closes #""12 and #""13")
run "$TMP/kwhistbad" --history
expect "control: a second #N on a closing-keyword message line is still caught in history" 1
new_repo kwhistsubj
(cd "$TMP/kwhistsubj" && git commit -q --allow-empty -m "Fixes #""12: do it" -m "Fixes #""3, closes #""4")
run "$TMP/kwhistsubj" --history
expect "a closing keyword's #N passes on a commit subject and twice on a body line in --history" 0
new_repo kwnext
printf 'Fixes #%s\n' "71" > "$TMP/kwnext/n.txt"
(cd "$TMP/kwnext" && git add -A && git commit -q -m "fix: do it" -m "Fixes #""12")
run "$TMP/kwnext" --history
expect "control: a message's keyword exemption does not reach the diff lines of the same commit" 1 ":n.txt:"
new_repo kwfile
printf 'Fixes #%s\n' "71" > "$TMP/kwfile/n.txt"
commit_all "$TMP/kwfile" "chore: add notes"
run "$TMP/kwfile"
expect "control: a tracked file holding 'Fixes #N' still fails the tree scan" 1 "n.txt"
run "$TMP/kwfile" --history
expect "control: a diff line holding 'Fixes #N' still fails --history" 1
new_repo kwhdr
printf 'mail %s\n' "$MAIL" > "$TMP/kwhdr/Fixes #""5.txt"
commit_all "$TMP/kwhdr" "chore: add a file"
run "$TMP/kwhdr" --history
expect "control: a diff header is not message text, so its path keeps its closing keyword and #N" 1 ":Fixes #""5.txt:"

# --- 6. author and committer emails are not checked; the same address in a message still is ---
new_repo ident
(cd "$TMP/ident" && GIT_COMMITTER_EMAIL="$BAD_ID" git -c user.email="$BAD_ID" commit -q --allow-empty -m "chore: x")
run "$TMP/ident" --history
expect "a non-noreply author and committer email passes --history" 0
new_repo ident_msg
(cd "$TMP/ident_msg" && git commit -q --allow-empty -m "chore: x $BAD_ID")
run "$TMP/ident_msg" --history
expect "control: the same address in a commit message is still caught" 1

# --- 7. dead-filter guards ---------------------------------------------------
new_repo guard
printf '# only a comment\n\n' > "$TMP/empty.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/empty.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/guard"
expect "private file with no patterns fails loudly" 2
printf '%s\n' "$PRIV_WORD" > "$TMP/p2.patterns"
printf 'some unrelated corpus line\n' > "$TMP/guard.corpus"
LEAK_PATTERNS_PRIVATE="$TMP/p2.patterns"
run "$TMP/guard" --canary "$TMP/guard.corpus"
expect "pattern file matching no line of the canary corpus fails loudly" 2
printf 'a line with %s inside\n' "$PRIV_WORD" > "$TMP/guard.corpus2"
run "$TMP/guard" --canary "$TMP/guard.corpus2"
expect "control: canary corpus that matches passes the guard" 0
printf '(unclosed\n' > "$TMP/bad.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/bad.patterns"
run "$TMP/guard"
expect "invalid regex in the private file fails loudly" 2
LEAK_PATTERNS_PRIVATE="$TMP/does-not-exist"
run "$TMP/guard"
expect "missing private file fails loudly" 2
run "$TMP/guard" --canary
expect "--canary with no file argument fails loudly" 2 "needs a file"
unset LEAK_PATTERNS_PRIVATE

# --- 7b. --help prints usage and exits 0 without scanning --------------------
new_repo help
printf 'x %s x\n' "$MAIL" > "$TMP/help/leaky.txt"
for flag in --help -h; do
    run "$TMP/help" "$flag"
    expect "$flag exits 0 with usage, even in a leaky tree (no scan ran)" 0 "Usage: leak-check.sh"
    case $OUT in
        *--history*--canary*) ok "$flag names --history and --canary" ;;
        *) bad "$flag usage lacks --history or --canary: $OUT" ;;
    esac
done
run "$TMP/help" --history --help
expect "--help after another flag still prints usage" 0 "Usage: leak-check.sh"
run "$TMP/help"
expect "control: the same leaky tree without --help reports the leak" 1 "leaky.txt"
run "$TMP/help" --bogus
expect "control: an unknown argument still fails loudly" 2 "unknown argument"
OUT=$(cd "$TMP" && sh "$HERE/leak-check.sh" --help 2>&1)
RC=$?
expect "--help works outside a git repository" 0 "Usage: leak-check.sh"

# --- 9. accepted history hits: commit-scoped, generic only --------------------
# The accepted file shipped in the repo holds the real entry; each test repo starts from just its header.
PRPAT=$(grep -F -e '#[0-9]{1,6}' "$HERE/leak-patterns.txt" | head -1)
EMAILPAT=$(grep -F -e '@' "$HERE/leak-patterns.txt" | head -1)
[ -n "$PRPAT" ] && [ -n "$EMAILPAT" ] && ok "the PR-number and email patterns were found in leak-patterns.txt" ||
    bad "could not pick the PR-number and email patterns from leak-patterns.txt"
BODYHIT="builds on the detector merged in #""19"
TAB=$(printf '\t')
# accept <repo> <sha12> <location> <pattern>: append one accepted line.
accept() { printf '%s\t%s\t%s\t%s\n' "$2" "$3" "$4" "test reason" >> "$1/tools/leak-history-accepted.txt"; }

new_repo acc
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc/tools/leak-history-accepted.txt"
(cd "$TMP/acc" && git commit -q --allow-empty -m "feat: add the thing" -m "$BODYHIT")
ACC_SHA=$(sha12 "$TMP/acc")
run "$TMP/acc" --history
expect "control: a body hit with nothing accepted fails --history, naming its commit" 1 "$ACC_SHA:message"
accept "$TMP/acc" "$ACC_SHA" message "$PRPAT"
run "$TMP/acc" --history
expect "an accepted line drops exactly its hit" 0
run "$TMP/acc"
expect "tree scan is clean with an accepted file in the tree (excluded by path)" 0

# the same pattern in another commit still fails, and only that commit is named
(cd "$TMP/acc" && git commit -q --allow-empty -m "feat: another" -m "$BODYHIT")
ACC2_SHA=$(sha12 "$TMP/acc")
run "$TMP/acc" --history
expect "same pattern in another commit still fails" 1 "$ACC2_SHA:message"
case $OUT in *"$ACC_SHA"*) bad "accepted commit reappears in the output: $OUT" ;; *) ok "the accepted commit is not named" ;; esac

# the same pattern in another location of the same commit still fails
new_repo acc_loc
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc_loc/tools/leak-history-accepted.txt"
printf 'x %s\n' "$BODYHIT" > "$TMP/acc_loc/n.txt"
(cd "$TMP/acc_loc" && git add -A && git commit -q -m "feat: both" -m "$BODYHIT")
LOC_SHA=$(sha12 "$TMP/acc_loc")
accept "$TMP/acc_loc" "$LOC_SHA" message "$PRPAT"
run "$TMP/acc_loc" --history
expect "same commit, another location (a file) still fails" 1 "$LOC_SHA:n.txt"
case $OUT in *"$LOC_SHA:message"*) bad "the accepted message hit reappears: $OUT" ;; *) ok "only the accepted location is dropped" ;; esac

# another pattern at the same commit and location still fails
new_repo acc_pat
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc_pat/tools/leak-history-accepted.txt"
(cd "$TMP/acc_pat" && git commit -q --allow-empty -m "feat: two" -m "$BODYHIT $MAIL")
PAT_SHA=$(sha12 "$TMP/acc_pat")
accept "$TMP/acc_pat" "$PAT_SHA" message "$PRPAT"
run "$TMP/acc_pat" --history
expect "same commit and location, another pattern still fails" 1 "$PAT_SHA:message:$EMAILPAT"

# a private hit is never exempted
new_repo acc_priv
grep '^#' "$HERE/leak-history-accepted.txt" > "$TMP/acc_priv/tools/leak-history-accepted.txt"
printf '%s\n' "$PRIV_WORD" > "$TMP/accpriv.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/accpriv.patterns"
export LEAK_PATTERNS_PRIVATE
(cd "$TMP/acc_priv" && git commit -q --allow-empty -m "feat: three" -m "$BODYHIT $PRIV_WORD")
PRIV_SHA=$(sha12 "$TMP/acc_priv")
accept "$TMP/acc_priv" "$PRIV_SHA" message "$PRPAT"
run "$TMP/acc_priv" --history
expect "the generic hit is accepted but the private hit in the same message still fails" 1 "$PRIV_SHA:message:$PRIV_WORD"
case $OUT in *"$PRIV_SHA:message:$PRPAT"*) bad "the accepted generic hit reappears: $OUT" ;; *) ok "only the private hit remains" ;; esac
accept "$TMP/acc_priv" "$PRIV_SHA" message "$PRIV_WORD"
run "$TMP/acc_priv" --history
expect "an accepted line naming a private pattern fails loudly (never written down or exempted)" 2 "not a line of"
unset LEAK_PATTERNS_PRIVATE

# malformed accepted lines fail loudly
for bad_line in "abc${TAB}message${TAB}$PRPAT${TAB}reason" "${ACC_SHA}${TAB}message${TAB}$PRPAT" \
    "${ACC_SHA}${TAB}message${TAB}$PRPAT${TAB}"; do
    new_repo acc_bad
    printf '%s\n' "$bad_line" >> "$TMP/acc_bad/tools/leak-history-accepted.txt"
    run "$TMP/acc_bad" --history
    expect "malformed accepted line fails loudly" 2 "malformed line"
    rm -rf "$TMP/acc_bad"
done

# the accepted file is excluded by path (its header comments may hold anything); its location and reason are still scanned
new_repo acc_self
printf '# reviewed by %s\n' "$MAIL" >> "$TMP/acc_self/tools/leak-history-accepted.txt"
accept "$TMP/acc_self" "$ACC_SHA" message "$PRPAT"
commit_all "$TMP/acc_self" "chore: accept"
run "$TMP/acc_self" --history
expect "a comment line in the accepted file is excluded by path (tree+history)" 0
new_repo acc_reason
printf '%s\t%s\t%s\t%s\n' "$ACC_SHA" message "$PRPAT" "seen by $MAIL" >> "$TMP/acc_reason/tools/leak-history-accepted.txt"
run "$TMP/acc_reason"
expect "control: a leak in an accepted line's reason is caught in the tree scan" 1 "leak-history-accepted.txt"
new_repo acc_locleak
printf '%s\t%s\t%s\t%s\n' "$ACC_SHA" "$MAC_HOME/x" "$PRPAT" "reason" >> "$TMP/acc_locleak/tools/leak-history-accepted.txt"
run "$TMP/acc_locleak"
expect "control: a leak in an accepted line's location is caught in the tree scan" 1 "leak-history-accepted.txt"

# --- 10. --message: one commit message, before a PR is handed off -------------
new_repo msg
printf 'x %s x\n' "$MAIL" > "$TMP/msg/leaky.txt"
printf 'fix(thing): do it\n\nA clean body.\n' > "$TMP/msg.clean"
run "$TMP/msg" --message "$TMP/msg.clean"
expect "--message passes a clean body, whatever the tree holds (the tree is not scanned)" 0
printf 'fix(thing): do it\n\n%s\n' "$BODYHIT" > "$TMP/msg.bad"
run "$TMP/msg" --message "$TMP/msg.bad"
expect "--message fails a body naming a PR number" 1 "message:$PRPAT"
printf 'fix(thing): do it %s\n\nA clean body.\n' "$SQ" > "$TMP/msg.subj"
run "$TMP/msg" --message "$TMP/msg.subj"
expect "a trailing (#N) on the subject is dropped like a commit subject" 0
printf 'fix(thing): do it\n\nrefs %s\n' "$SQ" > "$TMP/msg.body"
run "$TMP/msg" --message "$TMP/msg.body"
expect "control: (#N) in the body is still caught" 1
printf 'fix(thing) %s: do it\n\nclean\n' "$SQ" > "$TMP/msg.mid"
run "$TMP/msg" --message "$TMP/msg.mid"
expect "control: (#N) that is not trailing on the subject is still caught" 1
printf 'fix: do it\n\nmail %s\n' "$MAIL" > "$TMP/msg.mail"
run "$TMP/msg" --message "$TMP/msg.mail"
expect "--message catches the other generic shapes" 1
printf 'fix: do it\n\nhashes SHA""-256 and UTF""-8\n' | sed 's/""//g' > "$TMP/msg.allow"
run "$TMP/msg" --message "$TMP/msg.allow"
expect "--message applies the allowlist" 0
printf '%s\n' "$PRIV_WORD" > "$TMP/msgpriv.patterns"
printf 'fix: do it\n\nnotes %s\n' "$PRIV_WORD" > "$TMP/msg.priv"
LEAK_PATTERNS_PRIVATE="$TMP/msgpriv.patterns"
export LEAK_PATTERNS_PRIVATE
run "$TMP/msg" --message "$TMP/msg.priv"
expect "--message applies the private patterns" 1 "message:$PRIV_WORD"
run "$TMP/msg" --message "$TMP/msg.clean"
expect "control: the private patterns pass a clean message" 0
unset LEAK_PATTERNS_PRIVATE
# A GitHub closing keyword's own "#N" is the one message-only shape let through: the token, never the line.
H="#"
msgcase() { # msgcase <name> <body line> <expected exit> <label>
    printf 'fix: do it\n\n%s\n' "$2" > "$TMP/msg.$1"
    run "$TMP/msg" --message "$TMP/msg.$1"
    expect "$4" "$3"
}
msgcase kw1 "Fixes ${H}71" 0 "--message lets a closing keyword's #N through (Fixes)"
msgcase kw2 "closes: ${H}3" 0 "--message lets 'closes: #N' through (optional colon)"
msgcase kw3 "Resolved ${H}12" 0 "--message lets 'Resolved #N' through (case-insensitive)"
msgcase kw4 "RESOLVES   ${H}12" 0 "--message lets several spaces before #N through"
msgcase kw5 "see ${H}71" 1 "control: a bare #N after a non-keyword is still caught"
msgcase kw6 "Fixes ${H}71 and ${H}72" 1 "control: a second #N on a closing-keyword line is still caught"
msgcase kw7 "prefix${H}71" 0 "a #N glued to a word was never a hit, and is not one now"
msgcase kw8 "Prefixes ${H}71" 1 "control: a keyword inside a longer word is not a keyword"
msgcase kw9 "Fixes ${H}71, closes ${H}3" 0 "--message lets two closing-keyword tokens on one line through"
msgcase kw10 "Fixes (${H}71)" 1 "control: a parenthesised #N after a keyword is still caught"
msgcase kw11 "Fixes ${H}1fixes ${H}2" 1 "control: a keyword glued to the digits of the token before it is not a keyword"
# tolower() can change a multibyte letter's byte length in a UTF-8 locale (macOS awk), which would skew the offsets.
WIDE=$(printf '\310\272\310\272')
LC_ALL=en_US.UTF-8 msgcase kw12 "$WIDE Fixes ${H}1 ${H}2" 1 "control: multibyte letters before a keyword do not hide a later #N (UTF-8 locale)"
printf 'fix: do it\n\nFixes %s and mail %s\n' "${H}71" "$MAIL" > "$TMP/msg.kwmail"
run "$TMP/msg" --message "$TMP/msg.kwmail"
expect "control: another hit on a closing-keyword line still fires" 1
printf 'Fixes %s: do it\n\nclean\n' "${H}71" > "$TMP/msg.kwsubj"
run "$TMP/msg" --message "$TMP/msg.kwsubj"
expect "--message lets a closing keyword's #N through on the subject too" 0
: > "$TMP/msg.empty"
run "$TMP/msg" --message "$TMP/msg.empty"
expect "an empty message file fails loudly" 2 "empty"
run "$TMP/msg" --message "$TMP/msg.nope"
expect "an unreadable message file fails loudly" 2 "unreadable"
run "$TMP/msg" --message
expect "--message with no file argument fails loudly" 2 "needs a file"
OUT=$(cd "$TMP/msg" && sh tools/leak-check.sh --message "" 2>&1)
RC=$?
expect "--message with an empty value fails loudly, not a silent tree scan" 2 "needs a file"
run "$TMP/msg" --message --history
expect "--message does not swallow a following flag as its file" 2 "needs a file"
printf 'fix(thing): do it %s\r\n\r\nA clean body.\r\n' "$SQ" > "$TMP/msg.crlf"
run "$TMP/msg" --message "$TMP/msg.crlf"
expect "a CRLF message file: the subject (#N) is still dropped" 0
printf 'fix(thing): do it\r\n\r\n%s\r\n' "$BODYHIT" > "$TMP/msg.crlfbad"
run "$TMP/msg" --message "$TMP/msg.crlfbad"
expect "control: a CRLF message file with a body hit still fails" 1
run "$TMP/msg" --history --message "$TMP/msg.clean"
expect "--message with --history fails loudly" 2 "cannot be combined"
OUT=$(cd "$TMP/msg" && cp "$TMP/msg.bad" rel.msg && sh tools/leak-check.sh --message rel.msg 2>&1)
RC=$?
expect "a relative --message path resolves against the caller's directory" 1 "message:"
rm -f "$TMP/msg/rel.msg"
OUT=$(cd "$TMP/msg/tools" && sh leak-check.sh --message "$TMP/msg.bad" 2>&1)
RC=$?
expect "--message works from a subdirectory" 1 "message:"
run "$TMP/msg" --help
case $OUT in *--message*) ok "--help documents --message" ;; *) bad "--help lacks --message: $OUT" ;; esac
case $OUT in *leak-history-accepted*) ok "--help documents the accepted-hits file" ;; *) bad "--help lacks the accepted file: $OUT" ;; esac

# --- 8. file names, relative private path, interruption ------------------------
new_repo names
printf '%s\n' "$PRIV_WORD" > "$TMP/p3.patterns"
LEAK_PATTERNS_PRIVATE="$TMP/p3.patterns"
export LEAK_PATTERNS_PRIVATE
printf 'clean body\n' > "$TMP/names/notes-for-$PRIV_WORD.md"
run "$TMP/names"
expect "a leak in a file name is caught" 1 "$PRIV_WORD"
rm -f "$TMP/names/notes-for-$PRIV_WORD.md"
printf 'caf\303\251 body\n' > "$TMP/names/caf$(printf '\303\251').md"
printf '%s\n' "$PRIV_WORD" > "$TMP/names/zz$(printf '\303\251').txt"
run "$TMP/names"
expect "a leak inside a non-ASCII path is scanned, not skipped" 1 "$PRIV_WORD"
rm -f "$TMP/names/zz"*.txt
run "$TMP/names"
expect "control: same repo without the planted word is clean" 0
RELDIR="$TMP/names/sub"
mkdir -p "$RELDIR"
printf '%s\n' "$PRIV_WORD" > "$RELDIR/rel.patterns"
printf 'x %s x\n' "$PRIV_WORD" > "$TMP/names/leaky.txt"
OUT=$(cd "$RELDIR" && LEAK_PATTERNS_PRIVATE=rel.patterns sh ../tools/leak-check.sh 2>&1)
RC=$?
[ "$RC" -eq 1 ] && ok "relative LEAK_PATTERNS_PRIVATE resolves against the caller's directory" || bad "relative private path (rc=$RC: $OUT)"
unset LEAK_PATTERNS_PRIVATE

# An interrupted scan must not report clean. A fake git stalls the file listing so the signal lands mid-scan.
new_repo sig
mkdir -p "$TMP/fakebin"
REAL_GIT=$(command -v git)
cat > "$TMP/fakebin/git" <<EOF
#!/bin/sh
if [ "\$1" = ls-files ]; then sleep 2; exit 0; fi
exec "$REAL_GIT" "\$@"
EOF
chmod +x "$TMP/fakebin/git"
# (a background job ignores SIGINT in a non-interactive sh, so only TERM can be driven here; INT shares the handler form.)
# shellcheck disable=SC2043 # one signal is driven here; the loop keeps the shape for a second one
for sig in TERM; do
    (cd "$TMP/sig" && PATH="$TMP/fakebin:$PATH" exec sh tools/leak-check.sh > /dev/null 2>&1) &
    pid=$!
    sleep 0.7
    kill -$sig $pid 2> /dev/null
    wait $pid
    RC=$?
    [ "$RC" -ne 0 ] && ok "SIG$sig mid-scan does not exit clean (rc=$RC)" || bad "SIG$sig mid-scan exited 0"
done

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
