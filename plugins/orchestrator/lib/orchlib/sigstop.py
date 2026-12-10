"""SIGTERM, SIGINT and SIGHUP as a request to stop a loop: recorded in a flag, never raised.

A handler that raises runs at whatever bytecode is current, including a lock's `finally` before the `os.close` that
releases it: the fd stays open and locked, and the next take of that lock in the same process waits forever. So the
handler only records the exit code, and the loop checks it at points it chooses.

A sleep watches the wakeup fd (`signal.set_wakeup_fd`) instead of calling `time.sleep`. CPython's C-level handler
writes a byte there even when the signal lands after the interpreter's last check and before the sleep blocks;
`time.sleep` would not wake for that signal until its full length had passed."""
import os
import select
import signal
import time

CODES = ((signal.SIGTERM, 143), (signal.SIGINT, 130), (signal.SIGHUP, 129))


class Stopped(Exception):
    """Raised by `StopFlag.check_sleep` from its own call site (never from a handler), once a stop is recorded."""


class StopFlag:
    """`code` is None until the first stop signal, then that signal's exit code (128 + its number). Install it in the
    main thread: Python runs signal handlers and owns the wakeup fd there. One flag serves one stop: make a new one to
    run again, since `code` and the pipe are not reset."""

    def __init__(self):
        self.code = None
        self._saved = None
        self._read = self._write = None

    def install(self):
        self._read, self._write = os.pipe()
        for fd in (self._read, self._write):
            os.set_blocking(fd, False)
        self._saved = (signal.set_wakeup_fd(self._write, warn_on_full_buffer=False),
                       [(sig, signal.getsignal(sig)) for sig, _ in CODES])
        for sig, code in CODES:
            signal.signal(sig, self._handler(code))

    def _handler(self, code):
        def handler(signum, frame):
            if self.code is None:
                self.code = code
        return handler

    def sleep(self, seconds):
        """Sleep up to `seconds`; return as soon as a stop is recorded. A signal that lands before the wait blocks has
        already put its byte in the pipe, so the wait returns at once and its handler runs at the next bytecode."""
        deadline = time.monotonic() + seconds
        while self.code is None:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            select.select([self._read], [], [], left)
            self._drain()

    def check_sleep(self, seconds):
        """`sleep`, then raise `Stopped` if a stop is recorded: for a wait inside a read, which has no flag check of its
        own. The raise comes from this call, so it unwinds only through code that called a sleep."""
        self.sleep(seconds)
        if self.code is not None:
            raise Stopped()

    def _drain(self):
        try:
            while os.read(self._read, 512):
                pass
        except BlockingIOError:
            pass

    def restore(self):
        """Put back the previous handlers and wakeup fd and close the pipe (the watcher exits instead; tests call it)."""
        if self._saved is None:
            return
        wakeup, handlers = self._saved
        signal.set_wakeup_fd(wakeup)
        for sig, previous in handlers:
            signal.signal(sig, previous)
        os.close(self._read)
        os.close(self._write)
        self._saved = None
