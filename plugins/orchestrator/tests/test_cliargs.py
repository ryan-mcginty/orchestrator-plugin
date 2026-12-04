"""orchlib.cliargs: the argparse `type=` helpers the bin scripts share (the one place lib/ may use argparse)."""
import argparse
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import address, cliargs


class NonnegIntTests(unittest.TestCase):
    def test_zero_and_positive_pass(self):
        self.assertEqual(cliargs.nonneg_int("0"), 0)
        self.assertEqual(cliargs.nonneg_int("7"), 7)

    def test_a_negative_keeps_the_message_users_see(self):
        with self.assertRaises(argparse.ArgumentTypeError) as ctx:
            cliargs.nonneg_int("-1")
        self.assertEqual(str(ctx.exception), "must be zero or more")

    def test_a_non_number_is_a_value_error_which_argparse_reports_as_an_invalid_value(self):
        with self.assertRaises(ValueError):
            cliargs.nonneg_int("x")

    def test_argparse_prints_one_line_for_a_negative(self):
        p = argparse.ArgumentParser(prog="t")
        p.add_argument("--n", type=cliargs.nonneg_int)
        err = tempfile.TemporaryFile("w+")
        real, sys.stderr = sys.stderr, err
        try:
            with self.assertRaises(SystemExit):
                p.parse_args(["--n", "-1"])
        finally:
            sys.stderr = real
        err.seek(0)
        self.assertIn("argument --n: must be zero or more", err.read())


class RecordsDirTests(unittest.TestCase):
    def test_a_directory_comes_back_absolute(self):
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            os.chdir(d)
            try:
                os.mkdir("rec")
                self.assertEqual(cliargs.records_dir("rec"), os.path.abspath("rec"))
            finally:
                os.chdir(cwd)

    def test_a_missing_directory_is_bad_input_naming_the_text_given(self):
        with self.assertRaises(address.BadInput) as ctx:
            cliargs.records_dir("no/such/dir")
        self.assertEqual(str(ctx.exception), "--dir is not a directory: no/such/dir")


if __name__ == "__main__":
    unittest.main()
