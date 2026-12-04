"""The argparse `type=` helpers the bin scripts share. This is the one module in `lib/` that may use argparse: a bin
script's argument checks live here once instead of in each script."""
import argparse
import os

from orchlib import address


def nonneg_int(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    return value


def records_dir(text):
    """The absolute path of the `--dir` the user gave; address.BadInput (exit 2 in the scripts) when it is not a directory."""
    path = os.path.abspath(text)
    if not os.path.isdir(path):
        raise address.BadInput("--dir is not a directory: %s" % text)
    return path
