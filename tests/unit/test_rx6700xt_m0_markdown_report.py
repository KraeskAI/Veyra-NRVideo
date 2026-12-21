# SPDX-License-Identifier: GPL-3.0-only
import unittest

from rx6700xt_m0_support import assert_lf_single_trailing_newline, clone_baseline, load_harness

harness = load_harness()


class MarkdownReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.summary = clone_baseline()
        self.text = harness.render_markdown_report(self.summary)

    def test_report_is_lf_with_single_trailing_newline(self) -> None:
        assert_lf_single_trailing_newline(self, self.text.encode("utf-8"), "markdown")

    def test_report_lists_every_case(self) -> None:
        for case in self.summary["cases"]:
            self.assertIn(case["caseId"], self.text)

    def test_report_keeps_offline_only_limitation_and_no_display_claim(self) -> None:
        self.assertIn("headless offline D3D12", self.text)
        self.assertIn("are **not** claimed by this harness", self.text)

    def test_report_states_155_verified_runs(self) -> None:
        self.assertEqual(sum(c["runCount"] for c in self.summary["cases"]), 155)
        self.assertIn("`155` verified GPU runs", self.text)

    def test_rendering_does_not_mutate_summary(self) -> None:
        self.assertEqual(self.summary, clone_baseline())


if __name__ == "__main__":
    unittest.main()
