"""An effort's scope file: `<records>/SCOPE.md`, what the effort covers, public to every orchestrator on the machine.

Line-oriented `key: value`. `#` lines and blank lines are ignored. `repo:` may repeat (`owner/name` or a remote URL;
`repo: none` means no repo); `keywords:` is comma-separated; every other key appears once. An unknown key is a warning.
A line with no colon, a duplicate single key, a missing required key, a file that is not a regular UTF-8 file, or one
over MAX_BYTES is a ScopeError.

`score` ranks an effort against a query (the table is in the plan and in `orch-notify`'s usage text):

    4  the word equals a repo entry, its `name` part, or a remote URL's last path segment
    2  the word equals a keyword
    1  the word is 4+ characters and equals a whole token of `now` or `wants`, or is a substring of a repo entry
    0  otherwise
"""
import os
import re
import stat

SCOPE_FILE = "SCOPE.md"
KEYS = ("repo", "now", "wants", "keywords", "updated")
REQUIRED = ("repo", "now", "wants")
MAX_BYTES = 16384
MIN_WORD = 3  # a query word shorter than this is dropped
MIN_TEXT_WORD = 4  # the shortest word that matches free text or a repo substring
NO_REPO = "none"


class ScopeError(Exception):
    pass


class Scope(object):
    def __init__(self):
        self.repos = []
        self.now = ""
        self.wants = ""
        self.keywords = []
        self.updated = None
        self.warnings = []
        self.mtime = None


def _path(records):
    return os.path.join(records, SCOPE_FILE)


def _load(path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        raise ScopeError("%s is unreadable: %s" % (SCOPE_FILE, exc.strerror or exc))
    if not stat.S_ISREG(st.st_mode):
        raise ScopeError("%s is not a regular file" % SCOPE_FILE)  # a FIFO would block the read
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except OSError as exc:
        raise ScopeError("%s is unreadable: %s" % (SCOPE_FILE, exc.strerror or exc))
    if len(raw) > MAX_BYTES:
        raise ScopeError("%s is larger than %d bytes" % (SCOPE_FILE, MAX_BYTES))
    try:
        return raw.decode("utf-8"), st.st_mtime
    except UnicodeDecodeError:
        raise ScopeError("%s is not UTF-8" % SCOPE_FILE)


def read(records):
    """The parsed Scope, or None when there is no file. Raises ScopeError."""
    text, mtime = _load(_path(records))
    if text is None:
        return None
    s = Scope()
    s.mtime = mtime
    seen = set()
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.partition(":")
        if not sep:
            raise ScopeError("%s line %d has no `key: value`: %r" % (SCOPE_FILE, n, stripped[:40]))
        key, value = key.strip().lower(), value.strip()
        if key not in KEYS:
            s.warnings.append("%s line %d: unknown key %r (kept out of the match)" % (SCOPE_FILE, n, key))
            continue
        if key != "repo" and key in seen:
            raise ScopeError("%s line %d: `%s` appears twice" % (SCOPE_FILE, n, key))
        seen.add(key)
        if value.startswith("<") and value.endswith(">"):  # the template's placeholder, never filled in
            s.warnings.append("%s line %d: `%s` is still the template's placeholder and counts for nothing" % (
                SCOPE_FILE, n, key))
            continue
        if key == "repo":
            if value.casefold() != NO_REPO and value:
                s.repos.append(value)
        elif key == "keywords":
            s.keywords = [k.strip() for k in value.split(",") if k.strip()]
        else:
            setattr(s, key, value)
    missing = [k for k in REQUIRED if k not in seen]
    if missing:
        raise ScopeError("%s is missing: %s" % (SCOPE_FILE, ", ".join(missing)))
    return s


def template(domain):
    return (
        "# Scope of the effort %s. Public to every orchestrator on this machine: generic text only,\n"
        "# no secrets, nothing your partner marked private. Update it when the slice in progress changes.\n"
        "repo: <owner/name or a remote URL; repeat the line per repo; `none` when there is no repo>\n"
        "now: <what this effort is working on now, one line>\n"
        "wants: <what findings from peers it wants, one line>\n"
        "keywords: <comma-separated words a peer might search for>\n"
        "updated: <YYYY-MM-DD, fill it when you edit this file>\n" % domain
    )


def write_template(records):
    """Create `<records>/SCOPE.md` from the template and return its path. Raises ScopeError when the file (or anything
    at that path) already exists: the exclusive create means a filled-in scope is never overwritten, even in a race."""
    path = _path(records)
    created = False
    try:
        with open(path, "x", encoding="utf-8") as fh:
            created = True
            fh.write(template(os.path.basename(os.path.abspath(records))))
    except FileExistsError:
        raise ScopeError("%s already exists; not overwritten: %s" % (SCOPE_FILE, path))
    except OSError as exc:
        if created:  # only a file this call made: a half-written one would make every later --write refuse
            try:
                os.unlink(path)
            except OSError:
                pass
        raise ScopeError("%s cannot be written: %s" % (SCOPE_FILE, exc.strerror or exc))
    return path


def _repo_names(repo):
    full = repo.casefold().strip()
    names = {full}
    tail = full.rstrip("/")
    if tail.endswith(".git"):
        tail = tail[:-4]
    names.add(tail)
    names.add(re.split(r"[/:]", tail)[-1])
    return names


def _tokens(text):
    return set(t for t in re.split(r"[^0-9a-z]+", text.casefold()) if t)


def query_words(text):
    words, seen = [], set()
    for w in re.split(r"[\s,]+", text.casefold()):
        w = w.strip(".;:!?()[]{}\"'`")  # punctuation attached to a word is not part of it
        if len(w) >= MIN_WORD and w not in seen:
            seen.add(w)
            words.append(w)
    return words


def score(s, text):
    """(total, matched words) of query `text` against Scope `s`."""
    repo_names = set()
    for r in s.repos:
        repo_names |= _repo_names(r)
    keywords = set(k.casefold() for k in s.keywords)
    free = _tokens(s.now) | _tokens(s.wants)
    repos_folded = [r.casefold() for r in s.repos]
    total, matched = 0, []
    for w in query_words(text):
        if w in repo_names:
            value = 4
        elif w in keywords:
            value = 2
        elif len(w) >= MIN_TEXT_WORD and (w in free or any(w in r for r in repos_folded)):
            value = 1
        else:
            value = 0
        if value:
            total += value
            matched.append(w)
    return total, matched
