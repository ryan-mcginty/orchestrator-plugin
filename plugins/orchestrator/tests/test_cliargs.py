"""orchlib.cliargs: the argparse `type=` helpers the bin scripts share (the one place lib/ may use argparse)."""
import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev", "lib"))

from orchlib import address, cliargs
import paradev_cliargs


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


def run_parser(module, build, argv):
    """Run `build(module.Parser)` on `argv`; the (exit status, stdout, stderr) of the parse. 0 when it returns."""
    out, err = io.StringIO(), io.StringIO()
    status = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            build(module.Parser).parse_args(argv)
        except SystemExit as exc:
            status = exc.code
    return status, out.getvalue(), err.getvalue()


def tool(parser_class):
    p = parser_class(prog="tool")
    p.add_argument("--n", type=cliargs.nonneg_int)
    p.add_argument("--dir", required=False)
    return p


def tool_with_subcommands(parser_class):
    p = parser_class(prog="tool")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("alpha")
    a.add_argument("--epoch", required=True)
    a.add_argument("--n", type=cliargs.nonneg_int)
    nested = sub.add_parser("beta-two").add_subparsers(dest="sub", required=True)
    nested.add_parser("inner").add_argument("--need", required=True)
    return p


class ParserCases:
    """The `Parser` of one args module: bad input is one stderr line `<prog>: <message>` and exit 2, as the CLI rule says."""

    module = None

    def one_line(self, build, argv, line):
        status, out, err = run_parser(self.module, build, argv)
        self.assertEqual((status, out, err), (2, "", line + "\n"))

    def test_an_unknown_flag(self):
        self.one_line(tool, ["--zz"], "tool: unrecognized arguments: --zz")

    def test_a_missing_required_option(self):
        def build(parser_class):
            p = parser_class(prog="tool")
            p.add_argument("--dir", required=True)
            return p
        self.one_line(build, [], "tool: the following arguments are required: --dir")

    def test_a_bad_type_value(self):
        self.one_line(tool, ["--n", "-1"], "tool: argument --n: must be zero or more")
        self.one_line(tool, ["--n", "x"], "tool: argument --n: invalid nonneg_int value: 'x'")

    def test_a_subcommands_own_error_names_the_subcommand(self):
        # A subparser that is not a Parser prints argparse's own two-line block for these; the root reports an unknown
        # flag itself, so only an error the subparser raises can tell the two apart.
        self.one_line(tool_with_subcommands, ["alpha"], "tool alpha: the following arguments are required: --epoch")
        self.one_line(tool_with_subcommands, ["alpha", "--epoch", "1", "--n", "-2"],
                      "tool alpha: argument --n: must be zero or more")

    def test_a_nested_subcommands_own_error(self):
        self.one_line(tool_with_subcommands, ["beta-two", "inner"],
                      "tool beta-two inner: the following arguments are required: --need")

    def test_a_missing_subcommand_names_its_choices(self):
        self.one_line(tool_with_subcommands, [],
                      "tool: the following arguments are required: {alpha,beta-two}")

    def test_a_subcommand_added_later_is_listed_with_no_edit(self):
        status, _, err = run_parser(self.module, tool_with_subcommands, [])
        self.assertEqual(status, 2)
        self.assertIn("{alpha,beta-two}", err)

        def three(parser_class):
            p = parser_class(prog="tool")
            sub = p.add_subparsers(dest="cmd", required=True)
            for name in ("x", "y", "z"):
                sub.add_parser(name)
            return p
        self.one_line(three, [], "tool: the following arguments are required: {x,y,z}")

    def test_a_parser_reused_after_a_parse_lists_a_subcommand_added_since(self):
        p = self.module.Parser(prog="tool")
        sub = p.add_subparsers(dest="cmd", required=True)
        sub.add_parser("x")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args([])
        sub.add_parser("y")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            p.parse_args([])
        self.assertEqual(err.getvalue(), "tool: the following arguments are required: {x,y}\n")

    def test_an_unknown_subcommand_is_one_line_naming_the_choices(self):
        # argparse's own "(choose from ...)" tail changes between Python versions, so only the stable head is pinned.
        status, out, err = run_parser(self.module, tool_with_subcommands, ["zz"])
        self.assertEqual((status, out), (2, ""))
        self.assertEqual(err.count("\n"), 1)
        self.assertTrue(err.startswith("tool: argument {alpha,beta-two}: invalid choice: 'zz'"), err)

    def test_a_given_metavar_is_kept(self):
        def build(parser_class):
            p = parser_class(prog="tool")
            p.add_subparsers(dest="cmd", required=True, metavar="WHAT").add_parser("x")
            return p
        self.one_line(build, [], "tool: the following arguments are required: WHAT")

    def test_a_multi_line_message_is_one_line(self):
        def build(parser_class):
            p = parser_class(prog="tool")
            p.error("first\n  second\nthird")
            return p
        self.one_line(build, [], "tool: first second third")

    def test_help_still_prints_the_usage_block_on_stdout(self):
        status, out, err = run_parser(self.module, tool, ["--help"])
        self.assertEqual((status, err), (0, ""))
        self.assertIn("usage: tool", out)
        self.assertIn("--n", out)

    def test_a_good_parse_returns_the_namespace(self):
        p = tool(self.module.Parser)
        self.assertEqual(p.parse_args(["--n", "3"]).n, 3)


class CoreParserTests(ParserCases, unittest.TestCase):
    module = cliargs


class ParadevParserTests(ParserCases, unittest.TestCase):
    module = paradev_cliargs


class NonnegFloatTests(unittest.TestCase):
    def test_zero_and_positive_pass(self):
        self.assertEqual(paradev_cliargs.nonneg_float("0"), 0.0)
        self.assertEqual(paradev_cliargs.nonneg_float("1.5"), 1.5)

    def test_a_negative_keeps_the_message_users_see(self):
        with self.assertRaises(argparse.ArgumentTypeError) as ctx:
            paradev_cliargs.nonneg_float("-1")
        self.assertEqual(str(ctx.exception), "must be zero or more")

    def test_a_non_number_is_a_value_error_which_argparse_reports_as_an_invalid_value(self):
        with self.assertRaises(ValueError):
            paradev_cliargs.nonneg_float("x")


class NonnegFloatBoundTests(unittest.TestCase):
    def test_a_value_time_sleep_cannot_take_is_refused(self):
        for text in ("nan", "inf", "-inf", "1e300", "86401"):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                paradev_cliargs.nonneg_float(text)

    def test_the_cap_itself_passes(self):
        self.assertEqual(paradev_cliargs.nonneg_float("86400"), 86400.0)


class SharedHelperTests(unittest.TestCase):
    def test_positive_int(self):
        self.assertEqual(cliargs.positive_int("3"), 3)
        with self.assertRaises(argparse.ArgumentTypeError):
            cliargs.positive_int("0")

    def test_the_module_loads_neither_address_nor_questioncount_until_a_helper_needs_one(self):
        # ten light bins and the prerequisites checker import this module; it must cost argparse and os only.
        import subprocess
        code = ("import sys; sys.path.insert(0, %r); from orchlib import cliargs; "
                "print(sorted(m for m in ('orchlib.address', 'orchlib.questioncount') if m in sys.modules))"
                % os.path.join(os.path.dirname(HERE), "lib"))
        out = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, universal_newlines=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
