#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""AMD SR backend feasibility study driver (roadmap step m2-s), RX 6700 XT, headless offline.

Method (all outputs are 8-bit display-referred RGBA read back after the engine's own colour path):
  1. Ground truth: one native 4K frame, repeated into a lossless 4K clip. Its decoded, colour-converted
     frame is the bench `--sr off` dump of that clip, so truth and every SR result share one decode path.
  2. Low-resolution input: the same lossless 4K clip downscaled to 1080p (bicubic) into a lossless clip.
  3. Existing backends (NIS, AMF HQ scaler, FSR 3.1 temporal) run through `veyra_amd_offline_bench`
     (production MediaFileSource + describeStages + EnhanceGraph); their final frame is dumped post-run.
  4. The isolated prototype (FSR 1 EASU + RCAS compute, `veyra_amd_sr_feasibility`) consumes the bench's
     1080p bypass dump, so it sees byte-identical input.
  5. CPU controls (ffmpeg bilinear/bicubic/lanczos on the same dump) anchor the scores.
  6. Quality = PSNR, luma SSIM, edge-region PSNR, gradient-energy ratio, overshoot fraction against truth.
     Cost = GPU timestamps: bench `gpuTimeMs.sr` (per frame, in graph, preloaded decode) and the
     prototype's back-to-back dispatch loop.

Limits: still content (temporal methods see a static scene, which flatters them); two real and one
synthetic frame; offline compute only; no physical display, no PS5 or live session.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sr_quality_metrics as metrics  # noqa: E402

STUDIO_CLIP = r"D:\Videos\Suno Videos\December\Ad1_FourNotes\Stock_Visuals\33703348_creative-nighttime-music-production-setup.mp4"
REPO_ROOT = Path(__file__).resolve().parents[2]
TRUTH_W, TRUTH_H, LOW_W, LOW_H = 3840, 2160, 1920, 1080
STILL_FRAMES = 96
COLOR_TAGS = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]


def write_text_lf(path: Path, text: str) -> None:
    """Explicit LF, exactly one trailing newline (signed QA rejects CRLF and blank EOF)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((text.rstrip("\n") + "\n").encode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: Sequence[str], env: Dict[str, str], cwd: Optional[Path] = None, timeout: int = 280) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), env=env, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout)


def isolated_env(work: Path, build_dir: Path) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("VEYRA_", "QT_", "QSG_", "QML_"))}
    for sub in ("AppData/Roaming", "AppData/Local", "Temp"):
        (work / "env" / sub).mkdir(parents=True, exist_ok=True)
    env["TEMP"] = env["TMP"] = str(work / "env" / "Temp")
    env["APPDATA"] = str(work / "env" / "AppData" / "Roaming")
    env["LOCALAPPDATA"] = str(work / "env" / "AppData" / "Local")
    env["PATH"] = str(build_dir.resolve()) + os.pathsep + env.get("PATH", "")
    return env


def prepare_clips(ffmpeg: str, work: Path, env: Dict[str, str], synth_source: Optional[Path]) -> List[Dict[str, Any]]:
    """Builds lossless still-frame truth (4K) and low-res (1080p) clips. Returns clip descriptors."""
    sources = [
        ("studio_t1", "Real 4K studio footage (Pexels, local project asset), t=1.0 s", STUDIO_CLIP, ["-ss", "1.0"]),
        ("studio_t5", "Real 4K studio footage (Pexels, local project asset), t=5.0 s", STUDIO_CLIP, ["-ss", "5.0"]),
    ]
    if synth_source is not None:
        sources.append(("synth_native_4k", "Synthetic native composite (foliage, gradients, crisp HUD), frame 0", str(synth_source), ["-ss", "0"]))
    clips = []
    for cid, desc, src, seek in sources:
        if not Path(src).is_file():
            print(f"[m2] skip {cid}: source missing")
            continue
        truth = work / "clips" / f"{cid}_truth_4k.mkv"
        low = work / "clips" / f"{cid}_low_1080p.mkv"
        truth.parent.mkdir(parents=True, exist_ok=True)
        if not truth.is_file():
            p = run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *seek, "-i", src, "-frames:v", "1",
                     "-vf", f"scale={TRUTH_W}:{TRUTH_H}:flags=bicubic,format=yuv420p,loop=loop={STILL_FRAMES - 1}:size=1:start=0,setpts=N/(30*TB)",
                     "-frames:v", str(STILL_FRAMES), "-r", "30", *COLOR_TAGS, "-c:v", "ffv1", str(truth)], env)
            if p.returncode != 0:
                raise RuntimeError(f"truth clip {cid}: {p.stderr[-400:]}")
        if not low.is_file():
            p = run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(truth),
                     "-vf", f"scale={LOW_W}:{LOW_H}:flags=bicubic,format=yuv420p", *COLOR_TAGS, "-c:v", "ffv1", str(low)], env)
            if p.returncode != 0:
                raise RuntimeError(f"low clip {cid}: {p.stderr[-400:]}")
        clips.append({"id": cid, "description": desc, "truth": truth, "low": low,
                      "truthSha256": sha256_file(truth), "lowSha256": sha256_file(low)})
    return clips


def bench(bench_exe: Path, build_dir: Path, env: Dict[str, str], clip: Path, out_dir: Path, tag: str,
          sr_args: Sequence[str], warmup: int, measure: int, dump: bool, preload: bool = False) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jpath = out_dir / f"{tag}.json"
    cmd = [str(bench_exe), "--bench", "--input", str(clip), "--json-out", str(jpath), "--warmup-frames", str(warmup),
           "--measure-frames", str(measure), "--label", tag, *sr_args]
    if dump:
        cmd += ["--dump-real", str(out_dir / f"{tag}.raw")]
    if preload:
        cmd.append("--preload")
    p = run(cmd, env, cwd=build_dir)
    result: Dict[str, Any] = {"tag": tag, "command": " ".join(cmd).replace(str(REPO_ROOT), "<repo>"), "exitCode": p.returncode}
    if jpath.is_file():
        result["json"] = json.loads(jpath.read_text(encoding="utf-8"))
    else:
        result["stderrTail"] = (p.stderr or "")[-600:]
    if dump and (out_dir / f"{tag}.raw.meta.json").is_file():
        result["meta"] = json.loads((out_dir / f"{tag}.raw.meta.json").read_text(encoding="utf-8"))
        result["rawPath"] = str(out_dir / f"{tag}.raw")
    return result


def load_raw(path: str, meta: Dict[str, Any]) -> np.ndarray:
    if meta["format"] != "R8G8B8A8_UNORM":
        raise ValueError(f"unexpected dump format {meta['format']}")
    return np.fromfile(path, dtype=np.uint8).reshape(meta["height"], meta["width"], 4)


def ffmpeg_cpu_upscale(ffmpeg: str, env: Dict[str, str], low_raw: Path, out_raw: Path, flt: str) -> None:
    p = run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{LOW_W}x{LOW_H}",
             "-i", str(low_raw), "-vf", f"scale={TRUTH_W}:{TRUTH_H}:flags={flt}", "-f", "rawvideo", "-pix_fmt", "rgba", str(out_raw)], env)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg {flt}: {p.stderr[-300:]}")


def gpu_stage_median(result: Dict[str, Any], stage: str) -> Optional[float]:
    """Median of the per-frame GPU timestamp stage (bench stats objects expose `median`)."""
    j = result.get("json")
    if not j:
        return None
    st = j.get("gpuTimeMs", {}).get(stage, {})
    return st.get("median") if isinstance(st, dict) else None


def fmt(v: Any, nd: int = 2) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float) and np.isinf(v):
        return "inf"
    return f"{v:.{nd}f}"


def render_markdown(summary: Dict[str, Any]) -> str:
    L: List[str] = []
    L.append("# AMD SR backend feasibility measurements (m2-s, RX 6700 XT)")
    L.append("")
    L.append(f"- Generated UTC: `{summary['generatedUtc']}`; base commit `{summary['gitHead']}`")
    L.append(f"- Adapter: `{summary['adapter']}`; headless offline D3D12, `physicalDisplayValidated = false`; no live session, no PS5")
    L.append("- Ground truth: native 4K frame; input: the same frame bicubic-downscaled to 1080p; all scores 1080p -> 4K (2x per axis)")
    L.append("- Metrics are full-reference on 8-bit display-referred RGB: PSNR dB, luma SSIM (7x7 uniform), edge PSNR (strongest 10% reference gradients), gradient-energy ratio (1.0 = same sharpness as truth), overshoot fraction (luma beyond the truth's local 3x3 range by more than 6/255)")
    L.append("- Cost: for graph backends `SR GPU ms` is the production graph's SR-stage timestamp (median over 60 frames, preloaded decode, interleaved rounds, median of per-round medians) and `Flow GPU ms` the optical-flow stage; for the isolated prototype `SR GPU ms` is its total EASU(+RCAS) time, p50 of 200 back-to-back dispatches (clocks boosted, so not directly comparable with the in-graph numbers). `n/a` = not timed (quality-only row)")
    L.append("")
    for clip in summary["clips"]:
        L.append(f"## {clip['id']}: {clip['description']}")
        L.append("")
        L.append("| Method | Kind | PSNR dB | SSIM | Edge PSNR dB | Grad ratio | Overshoot % | SR GPU ms | Flow GPU ms |")
        L.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for m in clip["methods"]:
            q = m.get("quality")
            if not q:
                L.append(f"| `{m['id']}` | {m['kind']} | refused / failed: {m.get('note', 'no output')} | | | | | | |")
                continue
            L.append(f"| `{m['id']}` | {m['kind']} | {fmt(q['psnrDb'])} | {fmt(q['ssimLuma'], 4)} | {fmt(q['edgePsnrDb'])} | "
                     f"{fmt(q['gradientEnergyRatio'], 3)} | {fmt(q['overshootFraction'] * 100, 3)} | {fmt(m.get('gpuMsP50'), 3)} | {fmt(m.get('gpuFlowMs'), 3)} |")
        L.append("")
    L.append("## Backend gates observed on this machine")
    L.append("")
    for g in summary["gates"]:
        L.append(f"- `{g['id']}`: {g['result']}")
    L.append("")
    L.append("## Limits")
    L.append("")
    for s in summary["limits"]:
        L.append(f"- {s}")
    return "\n".join(L)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    root = Path(__file__).resolve().parents[2]
    ap.add_argument("--build-dir", type=Path, default=root / "out" / "build" / "m0-rx6700xt")
    ap.add_argument("--work-dir", type=Path, default=root / "out" / "m2-sr-feasibility")
    ap.add_argument("--report-dir", type=Path, default=root / "docs" / "benchmarks")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--cost-rounds", type=int, default=3)
    ap.add_argument("--synth-source", type=Path, default=None, help="optional 4K synthetic composite mp4 from --generate-corpus --width 3840 --height 2160")
    ap.add_argument("--xess-dll", type=Path, default=None,
                    help="user-supplied Intel XeSS runtime (libxess.dll); copied only into the isolated build directory, never the source tree")
    ap.add_argument("--clips", default="", help="comma list of clip ids to run (default all)")
    args = ap.parse_args(argv)

    build = args.build_dir.resolve()
    work = args.work_dir.resolve()
    ffmpeg = shutil.which(args.ffmpeg) or args.ffmpeg
    bench_exe = build / "veyra_amd_offline_bench.exe"
    proto_exe = build / "veyra_amd_sr_feasibility.exe"
    shader_dir = build / "shaders" / "fsr1proto"
    for need in (bench_exe, proto_exe, shader_dir / "easu_rcas.dxil", shader_dir / "easu_only.dxil", shader_dir / "rcas.dxil"):
        if not need.is_file():
            print(f"[m2] missing build output: {need}", file=sys.stderr)
            return 3
    env = isolated_env(work, build)
    xess_staged = False
    xess_dst = build / "runtime_local" / "intel" / "experimental" / "libxess.dll"
    if args.xess_dll and args.xess_dll.is_file():
        xess_dst.parent.mkdir(parents=True, exist_ok=True)
        if not xess_dst.is_file():
            shutil.copyfile(args.xess_dll, xess_dst)  # plain copy into the gitignored build dir; the donor is never modified
        xess_staged = True
    elif xess_dst.is_file():
        xess_staged = True
    git_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

    clips = prepare_clips(ffmpeg, work, env, args.synth_source)
    if args.clips:
        wanted = set(args.clips.split(","))
        clips = [c for c in clips if c["id"] in wanted]

    adapter = "unknown"
    gates: List[Dict[str, str]] = []
    out_clips: List[Dict[str, Any]] = []
    cost_by_method: Dict[str, Dict[str, List[float]]] = {}

    sr_cases = [
        ("nis_sharp25_default", "existing spatial (NIS)", ["--sr", "nis", "--nis-sharpness", "25"], 12, 60),
        ("nis_sharp0", "existing spatial (NIS)", ["--sr", "nis", "--nis-sharpness", "0"], 12, 60),
        ("amf_hq_scaler", "AMF HQ scaler", ["--sr", "amf10"], 12, 60),
        ("fsr31_zeromotion_1frame", "FSR 3.1 temporal (no history)", ["--sr", "fsr31", "--sr-motion", "zero"], 0, 1),
        ("fsr31_zeromotion_72frames", "FSR 3.1 temporal (static history)", ["--sr", "fsr31", "--sr-motion", "zero"], 12, 60),
        ("fsr31_flow_72frames", "FSR 3.1 temporal + AMD flow (static history)", ["--sr", "fsr31", "--sr-motion", "flow"], 12, 60),
    ]
    if xess_staged:
        sr_cases += [
            ("xess_zeromotion_1frame", "XeSS SR temporal (no history)", ["--sr", "xess", "--sr-motion", "zero"], 0, 1),
            ("xess_zeromotion_72frames", "XeSS SR temporal (static history)", ["--sr", "xess", "--sr-motion", "zero"], 12, 60),
            ("xess_flow_72frames", "XeSS SR temporal + AMD flow (static history)", ["--sr", "xess", "--sr-motion", "flow"], 12, 60),
        ]
    proto_cases = [
        ("fsr1_easu_only", ["--sharpness-stops", "off"], "easu_only.dxil"),
        ("fsr1_easu_rcas_default", ["--sharpness-stops", "1.6"], "easu_rcas.dxil"),
        ("fsr1_easu_rcas_strong", ["--sharpness-stops", "0.5"], "easu_rcas.dxil"),
    ]

    for clip in clips:
        cdir = work / "runs" / clip["id"]
        methods: List[Dict[str, Any]] = []
        truth_run = bench(bench_exe, build, env, clip["truth"], cdir, "truth_bypass_4k", ["--sr", "off"], 0, 1, True)
        low_run = bench(bench_exe, build, env, clip["low"], cdir, "low_bypass_1080p", ["--sr", "off"], 0, 1, True)
        if "meta" not in truth_run or "meta" not in low_run:
            raise RuntimeError(f"bypass dump failed for {clip['id']}: {truth_run.get('stderrTail')} {low_run.get('stderrTail')}")
        adapter = truth_run["json"]["adapter"]["name"]
        truth = load_raw(truth_run["rawPath"], truth_run["meta"])
        low_path = Path(low_run["rawPath"])

        def add(mid: str, kind: str, arr: Optional[np.ndarray], note: str = "", **extra: Any) -> None:
            entry: Dict[str, Any] = {"id": mid, "kind": kind, **extra}
            if arr is not None and arr.shape == truth.shape:
                entry["quality"] = metrics.score(truth, arr)
            else:
                entry["note"] = note or ("shape mismatch " + (str(arr.shape) if arr is not None else "none"))
            methods.append(entry)

        for flt in ("bilinear", "bicubic", "lanczos"):
            out_raw = cdir / f"cpu_{flt}.raw"
            ffmpeg_cpu_upscale(ffmpeg, env, low_path, out_raw, flt)
            add(f"cpu_{flt}", "CPU control (ffmpeg swscale)", np.fromfile(out_raw, dtype=np.uint8).reshape(TRUTH_H, TRUTH_W, 4))

        for mid, kind, sr_args, warm, meas in sr_cases:
            r = bench(bench_exe, build, env, clip["low"], cdir, mid, sr_args, warm, meas, True)
            if "meta" in r and "json" in r:
                add(mid, kind, load_raw(r["rawPath"], r["meta"]), command=r["command"], exitCode=r["exitCode"],
                    benchPassed=r["json"].get("passed"), outputSha256=r["meta"]["sha256"])
            else:
                add(mid, kind, None, note=f"exit={r['exitCode']} {r.get('stderrTail', '')[-160:]}")
            if mid == "fsr31_zeromotion_72frames" and r.get("json"):
                prov = f"provider `{r['json'].get('config', {}).get('fsrSrProvider', '')}`"
                if not any(g["id"] == "fsr31 provider" for g in gates):
                    gates.append({"id": "fsr31 provider", "result": prov})

        for mid, extra, dxil in proto_cases:
            pj = cdir / f"{mid}.json"
            out_raw = cdir / f"{mid}.raw"
            p = run([str(proto_exe), "--easu", str(shader_dir / dxil), "--rcas", str(shader_dir / "rcas.dxil"), "--in", str(low_path),
                     "--in-width", str(LOW_W), "--in-height", str(LOW_H), "--out-width", str(TRUTH_W), "--out-height", str(TRUTH_H),
                     "--out", str(out_raw), "--json", str(pj), "--iterations", "200", *extra], env, cwd=build)
            if p.returncode == 0 and out_raw.is_file():
                pr = json.loads(pj.read_text(encoding="utf-8"))
                add(mid, "isolated prototype (FSR 1 compute)", np.fromfile(out_raw, dtype=np.uint8).reshape(TRUTH_H, TRUTH_W, 4),
                    gpuMsP50=pr["totalMs"]["p50"], protoJson=pr)
            else:
                add(mid, "isolated prototype (FSR 1 compute)", None, note=f"exit={p.returncode} {p.stderr[-160:]}")

        out_clips.append({"id": clip["id"], "description": clip["description"], "truthSha256": clip["truthSha256"],
                          "lowSha256": clip["lowSha256"], "methods": methods})

    # In-graph SR cost: interleaved preloaded rounds on the first clip, median of per-run p50.
    cost_clip = clips[0]
    cost_cases = [c for c in sr_cases if c[0] in ("nis_sharp25_default", "amf_hq_scaler", "fsr31_zeromotion_72frames",
                                                  "fsr31_flow_72frames", "xess_zeromotion_72frames", "xess_flow_72frames")]
    for rnd in range(args.cost_rounds):
        order = cost_cases if rnd % 2 == 0 else list(reversed(cost_cases))
        for mid, _kind, sr_args, _w, _m in order:
            r = bench(bench_exe, build, env, cost_clip["low"], work / "runs" / "cost", f"{mid}_r{rnd}", sr_args, 30, 60, False, preload=True)
            for stage, key in (("sr", "srMedianMs"), ("opticalFlow", "flowMedianMs")):
                v = gpu_stage_median(r, stage)
                if v is not None:
                    cost_by_method.setdefault(mid, {}).setdefault(key, []).append(float(v))
    for clip in out_clips:
        for m in clip["methods"]:
            if m["id"] in cost_by_method and m.get("gpuMsP50") is None:
                m["gpuMsP50"] = statistics.median(cost_by_method[m["id"]]["srMedianMs"])
                if cost_by_method[m["id"]].get("flowMedianMs"):
                    m["gpuFlowMs"] = statistics.median(cost_by_method[m["id"]]["flowMedianMs"])

    fsr4 = run([str(bench_exe), "--bench", "--input", str(clips[0]["low"]), "--sr", "fsr4", "--warmup-frames", "0", "--measure-frames", "1"], env, cwd=build)
    gates.append({"id": "fsr4 (FSR 4 ML) explicit request", "result": f"exit {fsr4.returncode} (nonzero = fail-closed, no silent fallback)"})
    gates.append({"id": "xess sr (Intel libxess.dll, user-supplied)",
                  "result": ("staged in the isolated build dir only, sha256 " + sha256_file(xess_dst) + "; see xess_* rows")
                  if xess_staged else "runtime not staged: libxess.dll absent, no xess_* rows"})
    gates.append({"id": "dlss / rtx video sr / ngx", "result": "NVIDIA-only by construction (`videoSrRunsOn`, `ngxVideoSr` vendor gates); not runnable on 0x1002"})

    summary = {
        "schemaVersion": "AmdSrFeasibility/1",
        "generatedUtc": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "gitHead": git_head, "adapter": adapter,
        "costRounds": args.cost_rounds, "xessRuntimeSha256": sha256_file(xess_dst) if xess_staged else None, "costSamplesMsP50": cost_by_method,
        "clips": out_clips, "gates": gates,
        "limits": [
            "Still content: temporal backends (FSR 3.1) see a perfectly static scene with ideal history, which flatters them; the 1-frame row has no history.",
            "Two real 4K frames and (when supplied) one synthetic frame; one 2x ratio (1080p to 4K); SDR 8-bit only; no HDR10 result.",
            "Scores are full-reference against the downscale's own source, a best case for any spatial method; they are not a perceptual study.",
            "Offline D3D12 compute on RX 6700 XT only. No physical display, no live PS5/capture session, no scanout or latency claim.",
        ],
    }
    write_text_lf(args.report_dir / "rx6700xt_m2_sr_feasibility.json", json.dumps(summary, indent=2, default=str))
    write_text_lf(args.report_dir / "rx6700xt_m2_sr_feasibility.md", render_markdown(summary))
    print(f"[m2] wrote report under {args.report_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
