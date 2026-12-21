# SPDX-License-Identifier: GPL-3.0-only
"""Formal M5 RX 6700 XT GPU scheduling, memory & synchronization benchmark runner.

Runs interleaved 5-round A/B tests and multi-workload sweeps using veyra_amd_offline_bench
with isolated TEMP/AppData paths and records median + min..max distributions plus
D3D12 debug validation in docs/benchmarks/rx6700xt_m5_perf.json.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BENCH = ROOT / "out" / "build" / "m5-rx6700xt" / "veyra_amd_offline_bench.exe"
DEFAULT_CORPUS = ROOT / "out" / "bench" / "m5-rx6700xt" / "corpus"
DEFAULT_OUT_DIR = ROOT / "out" / "bench" / "m5-rx6700xt" / "final"
DEFAULT_TMP_DIR = ROOT / "out" / "tmp" / "m5-bench"
DEFAULT_RUNTIME = r"E:\Tools\Veyra\2.2.6\portable\Veyra-2.2.6-AMD-win64-portable\versions\2.2.6\runtime\amd-vfg"
DEFAULT_REPORT_JSON = ROOT / "docs" / "benchmarks" / "rx6700xt_m5_perf.json"


def make_env(tmp_dir: Path, runtime_dir: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    appdata = tmp_dir / "appdata"
    local = tmp_dir / "local"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    appdata.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    env["VEYRA_AMD_VFG_RUNTIME"] = runtime_dir
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(local)
    env.pop("VEYRA_VFG_DML_ASYNC_COARSE", None)
    env.pop("VEYRA_VFG_DML_PROFILE", None)
    env.pop("VEYRA_VFG_DML_FORCE_ORT", None)
    if extra:
        env.update(extra)
    return env


def run_once(
    bench_exe: Path,
    args: list[str],
    json_out: Path,
    env: dict[str, str],
) -> dict[str, Any]:
    cmd = [str(bench_exe), "--bench", *args, "--json-out", str(json_out)]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Benchmark failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    data = json.loads(json_out.read_text(encoding="utf-8"))
    if not data.get("passed", False):
        raise RuntimeError(f"Benchmark validation failed: {json_out} -> {data.get('verification')}")
    return data


def summarize_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    def agg(vals: list[float]) -> dict[str, float]:
        return {
            "median": round(statistics.median(vals), 4),
            "min": round(min(vals), 4),
            "max": round(max(vals), 4),
        }

    first = runs[0]
    real_fps = [float(r["throughput"]["realFps"]) for r in runs]
    gen_fps = [float(r["throughput"]["generatedFps"]) for r in runs]
    sub_fps = [
        float(r["throughput"].get("submittedFps", r["throughput"]["realFps"] + r["throughput"]["generatedFps"]))
        for r in runs
    ]
    gpu_span = [float(r["gpuTimeMs"]["graphSpan"]["median"]) for r in runs]
    fg_batch = [float(r["gpuTimeMs"]["fgBatch"]["median"]) for r in runs]
    fg_sub1 = [float(r["gpuTimeMs"]["fgSubframe1"]["median"]) for r in runs]
    fg_sub2 = [float(r["gpuTimeMs"]["fgSubframe2"]["median"]) for r in runs] if runs[0]["gpuTimeMs"]["fgSubframe2"]["samples"] > 0 else []
    sr_ms = [float(r["gpuTimeMs"]["sr"]["median"]) for r in runs] if runs[0]["gpuTimeMs"]["sr"]["samples"] > 0 else []
    flow_ms = [float(r["gpuTimeMs"]["opticalFlow"]["median"]) for r in runs] if runs[0]["gpuTimeMs"]["opticalFlow"]["samples"] > 0 else []
    submit_p50 = [float(r["latencyMs"]["submitCpu"]["median"]) for r in runs]
    submit_p95 = [float(r["latencyMs"]["submitCpu"]["p95"]) for r in runs]
    lat_p50 = [float(r["latencyMs"]["frameTurnaround"]["median"]) for r in runs]
    lat_p95 = [float(r["latencyMs"]["frameTurnaround"]["p95"]) for r in runs]
    vram_peak = [float(r["vram"]["localPeakMiB"]) for r in runs]
    vram_post_init = [float(r["vram"]["localPostInitMiB"]) for r in runs]
    vram_delta = [float(r["vram"]["localDeltaPeakMiB"]) for r in runs]

    return {
        "rounds": len(runs),
        "label": first["label"],
        "config": first["config"],
        "source": {
            "width": first["source"]["width"],
            "height": first["source"]["height"],
            "hdrPath": first["source"]["hdrPath"],
            "bitDepth": first["source"]["bitDepth"],
            "preloadDecode": first["source"]["preloadDecode"],
            "sha256": first["source"]["sha256"],
        },
        "throughput": {
            "realFps": agg(real_fps),
            "generatedFps": agg(gen_fps),
            "submittedFps": agg(sub_fps),
        },
        "gpuMs": {
            "graphSpanP50": agg(gpu_span),
            "fgBatchP50": agg(fg_batch),
            "fgSubframe1P50": agg(fg_sub1),
            "fgSubframe2P50": agg(fg_sub2) if fg_sub2 else None,
            "srP50": agg(sr_ms) if sr_ms else None,
            "flowP50": agg(flow_ms) if flow_ms else None,
        },
        "latencyMs": {
            "submitCpuP50": agg(submit_p50),
            "submitCpuP95": agg(submit_p95),
            "turnaroundP50": agg(lat_p50),
            "turnaroundP95": agg(lat_p95),
            "fits30To90PairBudget33_3ms": all(r["latencyMs"]["fits30To90PairBudget33_3ms"] for r in runs),
        },
        "vramMiB": {
            "postInit": agg(vram_post_init),
            "peak": agg(vram_peak),
            "deltaPeak": agg(vram_delta),
        },
        "verification": {
            "allPassed": all(bool(r["passed"]) for r in runs),
            "d3d12DebugErrors": sum(int(r["verification"]["d3d12DebugErrors"]) for r in runs),
            "realFrameSha256": first["verification"]["realFrameSha256"],
            "generatedFrameSha256": first["verification"]["generatedFrameSha256"],
            "shaDeterministic": len({r["verification"]["generatedFrameSha256"] for r in runs}) == 1,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", type=Path, default=DEFAULT_BENCH)
    ap.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--tmp-dir", type=Path, default=DEFAULT_TMP_DIR)
    ap.add_argument("--runtime", type=str, default=DEFAULT_RUNTIME)
    ap.add_argument("--report-json", type=Path, default=DEFAULT_REPORT_JSON)
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.report_json.parent.mkdir(parents=True, exist_ok=True)

    sdr_clip = args.corpus / "synth_native_1080p30_sdr.mp4"
    hdr_clip = args.corpus / "synth_native_1080p30_hdr10.mp4"

    # 1. Interleaved 5-round A/B comparison: M5 RDNA2 Coalesced Default vs Async Coarse Queue ON
    ab_variants = {
        "m5_4k_combo_sdr_default": {
            "args": ["--input", str(sdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "3", "--hud-lock", "--warmup-frames", "12", "--measure-frames", "60", "--preload", "--label", "m5-4k-combo-sdr-default"],
            "env": None,
        },
        "m5_4k_combo_sdr_async1": {
            "args": ["--input", str(sdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "3", "--hud-lock", "--warmup-frames", "12", "--measure-frames", "60", "--preload", "--label", "m5-4k-combo-sdr-async1"],
            "env": {"VEYRA_VFG_DML_ASYNC_COARSE": "1"},
        },
    }
    ab_runs: dict[str, list[dict[str, Any]]] = {k: [] for k in ab_variants}
    for r in range(5):
        order = ["m5_4k_combo_sdr_default", "m5_4k_combo_sdr_async1"] if (r % 2 == 0) else ["m5_4k_combo_sdr_async1", "m5_4k_combo_sdr_default"]
        for key in order:
            spec = ab_variants[key]
            out_json = args.out_dir / f"{key}_r{r}.json"
            print(f"[AB round {r+1}/5] {key} ...", flush=True)
            data = run_once(args.bench, spec["args"], out_json, make_env(args.tmp_dir, args.runtime, spec["env"]))
            ab_runs[key].append(data)

    # 2. Multi-workload RX 6700 XT suite (3 rounds each)
    matrix_specs = {
        "m5_1080p_vfg_med_3x": {
            "rounds": 3,
            "args": ["--input", str(sdr_clip), "--sr", "off", "--fg", "vfg-med", "--fg-mult", "3", "--warmup-frames", "12", "--measure-frames", "60", "--preload", "--label", "m5-1080p-med-3x"],
            "env": None,
        },
        "m5_4k_combo_sdr_nohud": {
            "rounds": 3,
            "args": ["--input", str(sdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "3", "--warmup-frames", "12", "--measure-frames", "60", "--preload", "--label", "m5-4k-combo-sdr-nohud"],
            "env": None,
        },
        "m5_4k_combo_hdr10_hud": {
            "rounds": 3,
            "args": ["--input", str(hdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "3", "--hud-lock", "--warmup-frames", "12", "--measure-frames", "60", "--preload", "--label", "m5-4k-combo-hdr10-hud"],
            "env": None,
        },
        "m5_4k_combo_sdr_decode": {
            "rounds": 3,
            "args": ["--input", str(sdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "3", "--hud-lock", "--warmup-frames", "12", "--measure-frames", "60", "--label", "m5-4k-combo-sdr-decode"],
            "env": None,
        },
        "m5_4k_vfg_med_4x_hud": {
            "rounds": 3,
            "args": ["--input", str(sdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "4", "--hud-lock", "--warmup-frames", "10", "--measure-frames", "40", "--preload", "--label", "m5-4k-med-4x-hud"],
            "env": None,
        },
        "m5_1080p_vfg_high_3x": {
            "rounds": 3,
            "args": ["--input", str(sdr_clip), "--sr", "off", "--fg", "vfg-high", "--fg-mult", "3", "--warmup-frames", "6", "--measure-frames", "24", "--preload", "--label", "m5-1080p-high-3x"],
            "env": None,
        },
    }
    matrix_runs: dict[str, list[dict[str, Any]]] = {k: [] for k in matrix_specs}
    max_rounds = max(v["rounds"] for v in matrix_specs.values())
    for r in range(max_rounds):
        for key, spec in matrix_specs.items():
            if r >= spec["rounds"]:
                continue
            out_json = args.out_dir / f"{key}_r{r}.json"
            print(f"[Suite round {r+1}/{spec['rounds']}] {key} ...", flush=True)
            data = run_once(args.bench, spec["args"], out_json, make_env(args.tmp_dir, args.runtime, spec["env"]))
            matrix_runs[key].append(data)

    # 3. D3D12 debug layer validation runs
    debug_specs = {
        "dbg_4k_combo_sdr_default": {
            "args": ["--input", str(sdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "3", "--hud-lock", "--d3d12-debug", "--warmup-frames", "4", "--measure-frames", "8", "--preload", "--label", "dbg-4k-combo-sdr-default"],
            "env": None,
        },
        "dbg_4k_combo_hdr10_async1": {
            "args": ["--input", str(hdr_clip), "--sr", "fsr31", "--sr-target", "4k", "--fg", "vfg-med", "--fg-mult", "3", "--hud-lock", "--d3d12-debug", "--warmup-frames", "4", "--measure-frames", "8", "--preload", "--label", "dbg-4k-combo-hdr10-async1"],
            "env": {"VEYRA_VFG_DML_ASYNC_COARSE": "1"},
        },
        "dbg_1080p_vfg_high_3x": {
            "args": ["--input", str(sdr_clip), "--sr", "off", "--fg", "vfg-high", "--fg-mult", "3", "--d3d12-debug", "--warmup-frames", "4", "--measure-frames", "6", "--preload", "--label", "dbg-1080p-high-3x"],
            "env": None,
        },
    }
    debug_results: dict[str, Any] = {}
    for key, spec in debug_specs.items():
        out_json = args.out_dir / f"{key}.json"
        print(f"[D3D12 Debug] {key} ...", flush=True)
        d = run_once(args.bench, spec["args"], out_json, make_env(args.tmp_dir, args.runtime, spec["env"]))
        debug_results[key] = {
            "passed": d["passed"],
            "d3d12DebugErrors": d["verification"]["d3d12DebugErrors"],
            "deviceRemovedReason": d["verification"]["deviceRemovedReason"],
            "realFrameSha256": d["verification"]["realFrameSha256"],
            "generatedFrameSha256": d["verification"]["generatedFrameSha256"],
        }

    first_run = ab_runs["m5_4k_combo_sdr_default"][0]
    report = {
        "schemaVersion": "M5Rx6700XtPerfReport/1",
        "measurementMode": "headless_offline_d3d12_no_swapchain",
        "physicalDisplayValidated": False,
        "adapter": first_run["adapter"],
        "abComparison5x": {k: summarize_runs(v) for k, v in ab_runs.items()},
        "workloads": {k: summarize_runs(v) for k, v in matrix_runs.items()},
        "d3d12DebugChecks": debug_results,
    }
    args.report_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Wrote {args.report_json}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
