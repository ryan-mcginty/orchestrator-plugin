"""`seatreseat.show` after a `panes new-tab` that reports no pane layout: it opens nothing and tries nothing again, and
says what to tell the human. Every superset call is replaced."""
import os
import sys
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True
import paradevws
import seatreseat

WS = "ws-1"
SUCC = "term-succ"
NO_LAYOUT = "superset panes new-tab failed: This workspace has no pane layout in the desktop app yet."
EMPTY = {"tabs": [], "sidebar": {"tabs": []}}


class FakeCtx:
    """Just what `show` reads: the workspace, the successor and `call` (the focus)."""

    def __init__(self):
        self.workspace, self.successor, self.calls = WS, SUCC, []

    def call(self, cmd, timeout=None, failed=None):
        self.calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stderr="", stdout="")


def new_tab_results(*results):
    """A json_of stand-in for new-tab: each call returns the next result, or raises it when it is an exception."""
    queue = list(results)

    def json_of(cmd, what, **kwargs):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    json_of.left = queue
    return json_of


def stop(message):
    return seatreseat.Stop(1, message)


class ShowAfterNoLayout(unittest.TestCase):
    def run_show(self, ctx, json_of):
        with mock.patch.object(seatreseat.paradevws, "json_of", json_of):
            return seatreseat.show(ctx, EMPTY)

    def test_no_layout_opens_nothing_and_tells_the_human(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT))
        hand, pane = self.run_show(ctx, json_of)
        self.assertIsNone(pane)
        self.assertEqual(ctx.calls, [])
        self.assertEqual(json_of.left, [])
        self.assertIn("the successor runs and is not shown", hand)
        self.assertIn(paradevws.no_layout_text(WS, SUCC), hand)

    def test_another_new_tab_failure_does_not_open(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop("superset panes new-tab failed: No terminal session x on this host"))
        hand, pane = self.run_show(ctx, json_of)
        self.assertIsNone(pane)
        self.assertIn("showing it failed", hand)
        self.assertNotIn("workspaces open", hand)
        self.assertEqual(ctx.calls, [])

    def test_an_error_reported_on_stdout_reaches_the_check(self):
        run = types.SimpleNamespace(returncode=1, stderr="", stdout='{"error": "This workspace has no pane layout"}')
        with mock.patch.object(paradevws, "run", lambda cmd, timeout=60: run):
            with self.assertRaises(paradevws.Stop) as raised:
                paradevws.json_of(["superset", "panes", "new-tab"], "superset panes new-tab")
        self.assertIn(seatreseat.NO_LAYOUT, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
