"""The argument helpers the paradev bin scripts share: `Parser` and the `nonneg_float` `type=` callable. The one module
in this plugin's `lib/` that may use argparse. The plugins install separately, so this holds its own copy of the core's
`Parser` (`orchlib/cliargs.py`) rather than importing it; the name is plugin-unique because the unit suite puts every
plugin's flat `lib/` on one `sys.path`."""
import argparse
import math

MAX_SECONDS = 86400  # a day, the cap the core's `poll_seconds` has: a larger or non-finite value makes time.sleep raise


class Parser(argparse.ArgumentParser):
    """Bad input is one line on stderr and exit 2, as the CLI rule says; argparse's own usage block is dropped (--help
    still prints it). Subparsers inherit the class (`add_subparsers` defaults `parser_class` to it), and a subcommand
    parser reports its own errors under its own prog, so `tool sub: ...`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._subcommand_actions = []

    def add_subparsers(self, **kwargs):
        action = super().add_subparsers(**kwargs)
        if action.metavar is None:
            self._subcommand_actions.append(action)
        return action

    def parse_known_args(self, args=None, namespace=None):
        # A missing subcommand is reported by the action's name, so a name that lists the choices tells the caller what
        # to type. It is rebuilt on every parse, after the add_parser calls, from the choices as they stand; a metavar
        # the caller passed is never touched.
        for action in self._subcommand_actions:
            action.metavar = "{%s}" % ",".join(action.choices)
        return super().parse_known_args(args, namespace)

    def error(self, message):
        self.exit(2, "%s: %s\n" % (self.prog, " ".join(str(message).split())))


def nonneg_float(text):
    """A number of seconds, zero to a day. nan, inf and anything above the cap are refused here, since time.sleep would
    raise on them later."""
    value = float(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    if not math.isfinite(value) or value > MAX_SECONDS:
        raise argparse.ArgumentTypeError("must be a number of seconds at most %d" % MAX_SECONDS)
    return value
