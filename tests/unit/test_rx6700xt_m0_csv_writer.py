# SPDX-License-Identifier: GPL-3.0-only
import csv
import io
import tempfile
import unittest
from pathlib import Path

from rx6700xt_m0_support import assert_lf_single_trailing_newline, clone_baseline, load_harness

harness = load_harness()


def _stat(v: float) -> dict:
    return {"median": v, "min": v - 1.0, "max": v + 1.0}


def _case(case_id: str, hdr: bool, passed: bool) -> dict:
    return {
        "caseId": case_id,
        "clipId": "clip",
        "passedAllRuns": passed,
        "runCount": 5,
        "source": {"hdrPath": hdr},
        "throughput": {"realFps": _stat(50.0), "generatedFps": _stat(100.0)},
        "gpuTimeMs": {
            "graphSpanMedianMs": _stat(18.0),
            "colorIngestMedianMs": _stat(0.3),
            "opticalFlowMedianMs": _stat(1.1),
            "srMedianMs": _stat(2.1),
            "fgBatchMedianMs": _stat(14.0),
        },
        "vramMiB": {"localPeakMiB": _stat(1024.0), "localDeltaPeakMiB": _stat(900.0)},
        "latencyMs": {
            "frameTurnaroundMedianMs": _stat(19.0),
            "frameTurnaroundP95Ms": _stat(20.0),
            "decodeCpuMedianMs": _stat(1.2),
            "submitCpuMedianMs": _stat(0.5),
            "gpuFenceWaitMedianMs": _stat(17.0),
        },
        "limiter": {"primary": "gpu-fg"},
        "verification": {"outputWidth": 3840, "outputHeight": 2160, "outputFormat": "R10G10B10A2_UNORM"},
    }


class CsvWriterTests(unittest.TestCase):
    def _write(self, cases) -> bytes:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sub" / "b.csv"
            harness.write_csv_artifact(out, cases)
            return out.read_bytes()

    def test_synthetic_rows_use_lf_terminators_and_expected_fields(self) -> None:
        data = self._write([_case("c1", True, True), _case("c2", False, False)])
        assert_lf_single_trailing_newline(self, data, "csv")
        rows = list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0], "case_id")
        self.assertEqual(len(rows[0]), 28)
        self.assertEqual(rows[1][:6], ["c1", "clip", "HDR10", "3840x2160", "R10G10B10A2_UNORM", "5"])
        self.assertEqual(rows[2][2], "SDR")
        self.assertEqual(rows[1][-1], "True")
        self.assertEqual(rows[2][-1], "False")
        self.assertTrue(all(len(r) == len(rows[0]) for r in rows))

    def test_csv_regenerated_from_baseline_has_one_row_per_case(self) -> None:
        baseline = clone_baseline()
        data = self._write(baseline["cases"])
        assert_lf_single_trailing_newline(self, data, "csv")
        rows = list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))
        self.assertEqual([r[0] for r in rows[1:]], [c["caseId"] for c in baseline["cases"]])
        self.assertEqual(sum(int(r[5]) for r in rows[1:]), 155)


if __name__ == "__main__":
    unittest.main()
