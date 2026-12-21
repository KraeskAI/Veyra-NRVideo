# SPDX-License-Identifier: GPL-3.0-only
import json
import tempfile
import unittest
from pathlib import Path

from rx6700xt_m0_support import assert_lf_single_trailing_newline, clone_baseline, load_harness

harness = load_harness()


class JsonArtifactTests(unittest.TestCase):
    def test_writer_emits_lf_indent2_single_trailing_newline(self) -> None:
        summary = {"a": 1, "b": [1.5, {"c": "d"}]}
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "s.json"
            harness.write_text_artifact(out, harness.render_json_artifact(summary))
            data = out.read_bytes()
        assert_lf_single_trailing_newline(self, data, "json")
        self.assertEqual(data.decode("utf-8"), json.dumps(summary, indent=2) + "\n")
        self.assertEqual(json.loads(data.decode("utf-8")), summary)

    def test_float_values_round_trip_exactly(self) -> None:
        summary = {"v": [0.1, 1e-07, 123456.789012345, 5.864700000000001]}
        text = harness.render_json_artifact(summary)
        self.assertEqual(json.loads(text), summary)

    def test_rewriting_baseline_through_writer_is_value_identical(self) -> None:
        baseline = clone_baseline()
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "s.json"
            harness.write_text_artifact(out, harness.render_json_artifact(baseline))
            reread = json.loads(out.read_bytes().decode("utf-8"))
        self.assertEqual(reread, baseline)


if __name__ == "__main__":
    unittest.main()
