"""Tests for `orchlib.sigstop`: a stop signal is recorded, never raised into the code it lands in, and it ends a sleep
even when it lands just before the sleep blocks. Both run in-process with real signals, deterministically."""
import fcntl
import os
import signal
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import prwatchstate, sigstop


def lock_is_free(path):
    """True when a new open file description can take the lock: an fd leaked while holding it makes this False."""
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


class StopFlagTests(unittest.TestCase):
    def setUp(self):
        self.flag = sigstop.StopFlag()
        self.flag.install()
        self.addCleanup(self.flag.restore)

    def test_a_signal_at_the_lock_release_still_releases_the_lock(self):
        # The signal is delivered as the state lock's `finally` is about to close its fd: a handler that raised there
        # would skip the close, and the watcher's exit record would then wait on its own lock forever.
        home = tempfile.mkdtemp(prefix="sigstop-")
        self.addCleanup(__import__("shutil").rmtree, home, True)
        store = prwatchstate.Store(home, None, "o/r", 1)
        store.watch_started(os.getpid(), "a" * 40, 0, 1)
        real_close, sent, locked = os.close, [], set()
        real_flock = fcntl.flock

        def flock(fd, op):  # the lock fd is the one taken with LOCK_EX
            if op & fcntl.LOCK_EX:
                locked.add(fd)
            return real_flock(fd, op)

        prwatchstate.fcntl.flock = flock

        def close(fd):
            if not sent and fd in locked:
                sent.append(fd)
                os.kill(os.getpid(), signal.SIGTERM)  # its handler runs at the next bytecode: before the real close
            return real_close(fd)

        prwatchstate.os.close = close
        raised = None
        try:
            store.heartbeat(os.getpid(), 1, 2)
        except Exception as exc:  # what an old-style handler raises; asserted below, after the lock
            raised = exc
        finally:
            prwatchstate.os.close = real_close
            prwatchstate.fcntl.flock = real_flock
        self.assertTrue(sent, "the signal was never sent: the lock fd was not closed through os.close")
        self.assertTrue(lock_is_free(os.path.join(home, "pr-watch.lock")), "the lock fd leaked while held")
        self.assertIsNone(raised)
        self.assertEqual(self.flag.code, 143)

    def test_a_signal_handled_off_the_sleeping_thread_ends_the_sleep(self):
        # The C-level handler runs on a helper thread (the main thread blocks the signal), so the main thread's sleep
        # gets no EINTR: the same state as a signal landing just before the sleep blocks. Only a sleep that watches
        # the wakeup fd sees it.
        go = threading.Event()

        def kill_soon():
            go.wait(5)
            time.sleep(0.2)  # a signal cannot be waited for: the main thread must be inside its sleep before it lands
            os.kill(os.getpid(), signal.SIGTERM)

        helper = threading.Thread(target=kill_soon, daemon=True)
        helper.start()  # before the mask, so the helper does not inherit it
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
        self.addCleanup(signal.pthread_sigmask, signal.SIG_UNBLOCK, {signal.SIGTERM})
        go.set()
        start = time.monotonic()
        raised = None
        try:
            self.flag.sleep(5)
        except Exception as exc:  # what an old-style handler raises once the sleep ends
            raised = exc
        elapsed = time.monotonic() - start
        helper.join(5)
        self.assertLess(elapsed, 2, "the sleep ran its full length after the stop signal")
        self.assertIsNone(raised)
        self.assertEqual(self.flag.code, 143)

    def test_codes_per_signal(self):
        for sig, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130), (signal.SIGHUP, 129)):
            self.flag.code = None
            os.kill(os.getpid(), sig)
            self.assertEqual(self.flag.code, code, sig)


if __name__ == "__main__":
    unittest.main()
