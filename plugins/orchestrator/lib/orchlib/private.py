"""Owner-only writes: the one way the plugin creates a file or a folder.

Every mode here is explicit at the call, never taken from the process umask: a umask is inherited by every child a bin
starts (`git`, `superset`) and applies to every later write in the process, so it would change files the plugin does
not own. A new file is 0600 and a new folder 0700.

What changes on a path that already exists: a file written by `write_replace` becomes 0600 at that write (the temp
sibling is 0600 and replaces it); append-only files (`open_append`), lock files (`open_lock`) and existing folders keep
the mode they have. `test_private_writes` keeps new writers on these functions.
"""
import errno
import os
import stat
import tempfile

NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def make_dirs(path):
    """`os.makedirs(path, exist_ok=True)` with every folder it creates 0700 (`makedirs(mode=)` sets only the leaf).
    A folder that already exists is left as it is."""
    missing = []
    current = os.path.abspath(path)
    while not os.path.lexists(current):
        missing.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    for folder in reversed(missing):
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass  # another process made it first
    if not os.path.isdir(path):
        raise FileExistsError(17, "not a directory", path)


def safe_dir(directory):
    """Create a state dir 0700, or accept ours (tightening it to 0700); False for a symlink or another user's folder."""
    try:
        make_dirs(directory)
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return False
        os.chmod(directory, 0o700)
    except OSError:
        return False
    return True


def _write_all(fd, data):
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def open_new(path):
    """An fd on a new file `path`, 0600; `FileExistsError` when the name exists, and a symlink is never followed."""
    return os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | NOFOLLOW, 0o600)


def write_new(path, data):
    """Create `path` 0600 holding `data`; `FileExistsError` when the name exists, and a symlink is never followed."""
    _write_all(open_new(path), data)


def write_replace(path, data, stage_dir=None):
    """Replace `path` with `data`, landing as 0600: a 0600 temp file (a `mkstemp` sibling named
    `<basename>.tmp.<random>`, in `stage_dir` when given) is synced and renamed over it. A failure removes the temp file."""
    folder = stage_dir or os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".tmp.", dir=folder)
    try:
        _write_all(fd, data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _link_refused(path, flags, mode):
    """`os.open` with `NOFOLLOW`; a symlink at `path` is one `OSError(ELOOP, "a symlink is refused", path)`, so a caller's
    one-line `OSError` report names the path and the reason on every platform."""
    try:
        return os.open(path, flags | NOFOLLOW, mode)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise OSError(errno.ELOOP, "a symlink is refused", path) from None
        raise


def open_append(path):
    """An fd for appending to `path`, created 0600 when absent; an existing file keeps its mode. A symlink is refused."""
    return _link_refused(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)


def open_lock(path):
    """An fd on the lock file `path`, created 0600 when absent; an existing file keeps its mode. A symlink is refused."""
    return _link_refused(path, os.O_RDWR | os.O_CREAT, 0o600)
