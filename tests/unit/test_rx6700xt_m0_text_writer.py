# SPDX-License-Identifier: GPL-3.0-only
import tempfile
import unittest
from pathlib import Path

from rx6700xt_m0_support import load_harness

harness = load_harness()


class TextWriterTests(unittest.TestCase):
    def test_writes_explicit_lf_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.md"
            harness.write_text_artifact(out, "line1\r\nline2\n\n")
            self.assertEqual(out.read_bytes(), b"line1\nline2\n")

    def test_creates_missing_parent_directories(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "a" / "b" / "x.md"
            harness.write_text_artifact(out, "ok")
            self.assertEqual(out.read_bytes(), b"ok\n")

    def test_overwrites_existing_crlf_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.md"
            out.write_bytes(b"old\r\ncontent\r\n\r\n")
            harness.write_text_artifact(out, "new")
            self.assertEqual(out.read_bytes(), b"new\n")

    def test_utf8_non_ascii_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.md"
            harness.write_text_artifact(out, "median (1.0–2.0)")
            self.assertEqual(out.read_bytes(), "median (1.0–2.0)\n".encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
