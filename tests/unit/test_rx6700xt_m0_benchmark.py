# SPDX-License-Identifier: GPL-3.0-only
import importlib.util
import sys
import unittest
from pathlib import Path


def _load_harness():
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "bench" / "rx6700xt_m0_benchmark.py"
    spec = importlib.util.spec_from_file_location("rx6700xt_m0_benchmark", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


harness = _load_harness()


class Rx6700xtM0HarnessUnitTests(unittest.TestCase):
    def test_interleaved_schedule_alternates_direction(self) -> None:
        sched = harness.build_interleaved_schedule(["A", "B", "C"], rounds=5)
        self.assertEqual(
            sched,
            [
                (0, "A"), (0, "B"), (0, "C"),
                (1, "C"), (1, "B"), (1, "A"),
                (2, "A"), (2, "B"), (2, "C"),
                (3, "C"), (3, "B"), (3, "A"),
                (4, "A"), (4, "B"), (4, "C"),
            ],
        )

    def test_aggregate_separates_real_generated_gpu_vram_latency(self) -> None:
        def make_run(real_fps: float, gen_fps: float, gpu_ms: float, vram_peak: float, lat_ms: float) -> dict:
            return {
                "passed": True,
                "source": {"path": "clip.mp4", "hdrPath": True, "width": 1920, "height": 1080},
                "config": {"srMode": "fsr31", "fgMode": "vfg-med", "fgMultiplier": 3},
                "throughput": {
                    "realFrames": 60,
                    "generatedFrames": 120,
                    "holdFrames": 0,
                    "realFps": real_fps,
                    "generatedFps": gen_fps,
                    "totalCompletedOutputFps": real_fps + gen_fps,
                },
                "gpuTimeMs": {
                    "graphSpan": {"median": gpu_ms, "p95": gpu_ms + 0.5},
                    "amortizedPerOutputFrameMedianMs": gpu_ms / 3.0,
                    "colorIngest": {"median": 0.3},
                    "sr": {"median": 2.1},
                    "opticalFlow": {"median": 1.1},
                    "fgBatch": {"median": gpu_ms - 3.5},
                    "hud": {"median": 0.2},
                },
                "vram": {
                    "localBaselineMiB": 120.0,
                    "localPostInitMiB": 640.0,
                    "localSteadyMedianMiB": vram_peak - 10.0,
                    "localPeakMiB": vram_peak,
                    "localDeltaPeakMiB": vram_peak - 120.0,
                    "processPrivatePeakMiB": 900.0,
                },
                "latencyMs": {
                    "decodeCpu": {"median": 1.2},
                    "submitCpu": {"median": 0.5},
                    "gpuFenceWait": {"median": lat_ms - 1.7},
                    "frameTurnaround": {"median": lat_ms, "p95": lat_ms + 1.0, "p99": lat_ms + 1.4},
                    "fits30RealBudget33_3ms": True,
                    "fits60RealBudget16_7ms": False,
                    "fits30To90PairBudget33_3ms": True,
                },
                "limiter": {
                    "primary": "gpu-fg",
                    "decodeSharePct": 6.0,
                    "submitSharePct": 2.5,
                    "gpuWaitSharePct": 91.5,
                },
                "verification": {
                    "outputWidth": 3840,
                    "outputHeight": 2160,
                    "outputFormat": "R10G10B10A2_UNORM",
                    "processErrors": 0,
                    "fgInvalidFrames": 0,
                    "realFrameSha256": "DEADBEEF",
                    "generatedFrameSha256": "CAFEBABE",
                    "genVsRealMadNorm": 0.0185,
                },
            }

        runs = [
            make_run(50.0, 100.0, 18.0, 1024.0, 19.5),
            make_run(52.0, 104.0, 17.5, 1026.0, 19.0),
            make_run(51.0, 102.0, 17.8, 1025.0, 19.2),
            make_run(49.5, 99.0, 18.2, 1024.5, 19.8),
            make_run(51.5, 103.0, 17.7, 1025.5, 19.1),
        ]
        agg = harness.aggregate_case_runs(
            {"caseId": "hdr10_combo", "clipId": "synth_hdr10", "description": "test"},
            runs,
        )
        self.assertTrue(agg["passedAllRuns"])
        self.assertEqual(agg["runCount"], 5)
        self.assertAlmostEqual(agg["throughput"]["realFps"]["median"], 51.0, places=3)
        self.assertAlmostEqual(agg["throughput"]["generatedFps"]["median"], 102.0, places=3)
        self.assertAlmostEqual(agg["gpuTimeMs"]["graphSpanMedianMs"]["median"], 17.8, places=3)
        self.assertAlmostEqual(agg["vramMiB"]["localPeakMiB"]["median"], 1025.0, places=3)
        self.assertAlmostEqual(agg["latencyMs"]["frameTurnaroundMedianMs"]["median"], 19.2, places=3)
        self.assertTrue(agg["verification"]["realFrameDeterministicExact"])
        self.assertEqual(agg["limiter"]["primary"], "gpu-fg")


if __name__ == "__main__":
    unittest.main()
