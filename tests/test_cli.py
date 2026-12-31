import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from quickjs_ng_decompiler import __version__
from quickjs_ng_decompiler.cli import main
from quickjs_ng_decompiler.parser import ParseError, parse
from tests.test_parser import SAMPLE


class TestCli(unittest.TestCase):
    def run_cli(self, argv, stdin=b""):
        out, err = io.StringIO(), io.StringIO()
        fake_stdin = io.TextIOWrapper(io.BytesIO(stdin))
        with mock.patch.object(sys, "stdin", fake_stdin):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_version(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"qngdec {__version__}")

    def test_stdin(self):
        code, out, err = self.run_cli(["-d", "-"], stdin=SAMPLE)
        self.assertEqual(code, 0, err)
        self.assertIn("function add(a, b) {", out)

    def test_output_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.qbc"; src.write_bytes(SAMPLE)
            dst = Path(tmp) / "out.js"
            code, out, err = self.run_cli(["-d", "-o", str(dst), str(src)])
            self.assertEqual(code, 0, err)
            self.assertEqual(out, "")
            self.assertIn("function add(a, b) {", dst.read_text())

    def test_empty_and_bad_and_missing(self):
        with self.assertRaises(ParseError):
            parse(b"")
        for argv, stdin in [(["-"], b""), (["-"], b"not bytecode at all"),
                            (["/nonexistent/nope.qbc"], b"")]:
            code, out, err = self.run_cli(argv, stdin=stdin)
            self.assertEqual(code, 1)
            self.assertTrue(err.startswith("error:"), err)
            self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
