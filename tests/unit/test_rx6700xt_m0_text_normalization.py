# SPDX-License-Identifier: GPL-3.0-only
import unittest

from rx6700xt_m0_support import load_harness

harness = load_harness()


class TextNormalizationTests(unittest.TestCase):
    def test_crlf_becomes_lf_and_blank_eof_is_dropped(self) -> None:
        self.assertEqual(harness.normalize_text_artifact("a\r\nb\r\n\r\n"), "a\nb\n")

    def test_bare_cr_becomes_lf(self) -> None:
        self.assertEqual(harness.normalize_text_artifact("a\rb\r"), "a\nb\n")

    def test_missing_trailing_newline_is_added(self) -> None:
        self.assertEqual(harness.normalize_text_artifact("a\nb"), "a\nb\n")

    def test_many_trailing_newlines_collapse_to_one(self) -> None:
        self.assertEqual(harness.normalize_text_artifact("a\n\n\n\n"), "a\n")

    def test_interior_blank_lines_are_preserved(self) -> None:
        self.assertEqual(harness.normalize_text_artifact("a\r\n\r\nb\r\n"), "a\n\nb\n")

    def test_idempotent(self) -> None:
        once = harness.normalize_text_artifact("x\r\n\r\ny\r\n\r\n")
        self.assertEqual(harness.normalize_text_artifact(once), once)


if __name__ == "__main__":
    unittest.main()
