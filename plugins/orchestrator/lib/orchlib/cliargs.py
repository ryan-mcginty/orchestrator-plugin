"""The argument helpers the bin scripts share: `nonneg_int` is an argparse `type=` callable, `records_dir` is called
from a handler. This is the one module in `lib/` that may use argparse: a bin script's argument checks live here once
instead of in each script."""
import argparse
import os

from orchlib import address, questioncount


def nonneg_int(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    return value


def scan_root(text, flag="--root"):
    """The records root a finder scans: `text` (the flag's value) as an absolute directory, else the policy's
    `records-root`. None when there is no such directory and none was given; address.BadInput when one was given and
    is not a directory."""
    if text is None:
        return questioncount.records_root(os.environ)
    path = os.path.abspath(text)
    if not os.path.isdir(path):
        raise address.BadInput("%s is not a directory: %s" % (flag, text))
    return path


def records_dir(text):
    """The absolute path of the `--dir` the user gave; address.BadInput (exit 2 in the scripts) when it is not a directory."""
    path = os.path.abspath(text)
    if not os.path.isdir(path):
        raise address.BadInput("--dir is not a directory: %s" % text)
    return path
