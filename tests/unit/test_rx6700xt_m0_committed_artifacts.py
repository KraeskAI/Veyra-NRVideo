# SPDX-License-Identifier: GPL-3.0-only
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from rx6700xt_m0_support import (
    CSV_PATH,
    JSON_PATH,
    MD_PATH,
    RECOVERED_BASELINE_CANONICAL_SHA256,
    assert_lf_single_trailing_newline,
    load_baseline,
    load_harness,
)

harness = load_harness()


class CommittedArtifactTests(unittest.TestCase):
    def test_all_three_artifacts_are_lf_with_single_trailing_newline(self) -> None:
        for path in (JSON_PATH, CSV_PATH, MD_PATH):
            assert_lf_single_trailing_newline(self, path.read_bytes(), path.name)

    def test_measurements_match_recovered_candidate(self) -> None:
        canonical = json.dumps(load_baseline(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        self.assertEqual(hashlib.sha256(canonical.encode("utf-8")).hexdigest(), RECOVERED_BASELINE_CANONICAL_SHA256)

    def test_all_155_runs_present_and_passed(self) -> None:
        baseline = load_baseline()
        self.assertEqual(len(baseline["cases"]), 31)
        self.assertTrue(all(c["runCount"] == 5 for c in baseline["cases"]))
        self.assertEqual(sum(c["runCount"] for c in baseline["cases"]), 155)
        self.assertTrue(baseline["allCasesPassed"])
        self.assertTrue(all(c["passedAllRuns"] for c in baseline["cases"]))

    def test_markdown_and_csv_are_reproduced_byte_for_byte_from_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            md = tmp / "r.md"
            csv_out = tmp / "r.csv"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = harness.main(["--render-only", "--json-out", str(JSON_PATH), "--md-out", str(md), "--csv-out", str(csv_out)])
            self.assertEqual(rc, 0)
            self.assertEqual(md.read_bytes(), MD_PATH.read_bytes())
            self.assertEqual(csv_out.read_bytes(), CSV_PATH.read_bytes())


if __name__ == "__main__":
    unittest.main()
