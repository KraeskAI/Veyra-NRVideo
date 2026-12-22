#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""M12 research arms: confidence-aware VFG Medium and structure-adaptive NIS, on the real GPU.

Arms are shader-only copies of a verified offline bench. Nothing here changes a product default.

    build  --scratch D --donor BENCH_DIR     compile the arm shaders and lay out one bench per arm
    fg     --scratch D                       synthetic 30->90 content rate interpolation with known reference
    nis    --scratch D                       synthetic compressed-source scaling with known reference
    real   --scratch D --input V --name N    fg, withheld-frame and nis parts on a real 180-picture excerpt;
                                             side-by-side clips for names listed in D/clips-for
    pan    --scratch D --input V [--frame I] one real picture moved by known amounts: error against the truth
    combo  --scratch D --input V --name N    adaptive NIS together with baseline VFG: does the route run
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np

import eval_media as media
import veyra_eval

ROOT = Path(__file__).resolve().parents[2]
DXC = Path(r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\dxc.exe")
BENCH = "veyra_amd_offline_bench.exe"
WARP = "VfgAmdMedFinalWarp"
NIS_HOOK_AFTER = "                        p[i][j] = shPixelsY[startTileIdx + i * kTilePitch + j];\n" \
                 "                    }\n" \
                 "                }\n" \
                 "            }\n"
NIS_HOOK = "#ifdef VEYRA_NIS_ADAPTIVE\n            gNisGain = NisAdaptiveGain(p);\n#endif\n"

# arm -> shader files it replaces: {file name: (kind, defines)}
ARMS = {
    "base": {},
    "warp-side": {f"{WARP}.dxil": ("warp", ["VEYRA_VFG_CONFIDENCE=1"])},
    "warp-near": {f"{WARP}.dxil": ("warp", ["VEYRA_VFG_CONFIDENCE=2"])},
    "warp-side-dbg": {f"{WARP}.dxil": ("warp", ["VEYRA_VFG_CONFIDENCE=1", "VEYRA_VFG_CONFIDENCE_DEBUG"])},
    "nis-adaptive": {"NisHdr.dxil": ("nis", ["VEYRA_NIS_ADAPTIVE"]),
                     "NisHdrFp16.dxil": ("nis16", ["VEYRA_NIS_ADAPTIVE"])},
    "nis-unit": {"NisHdr.dxil": ("nis", ["VEYRA_NIS_ADAPTIVE", "VEYRA_NIS_GAIN_FLOOR=1.0"]),
                 "NisHdrFp16.dxil": ("nis16", ["VEYRA_NIS_ADAPTIVE", "VEYRA_NIS_GAIN_FLOOR=1.0"])},
}


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def patched_nis_kernel(scratch: Path) -> Path:
    """The vendored kernel with one per-pixel hook line, written to scratch. third_party is not edited."""
    text = (ROOT / "third_party/nis/NIS_Scaler.h").read_text(encoding="utf-8").replace("\r\n", "\n")
    if text.count(NIS_HOOK_AFTER) != 1:
        raise SystemExit("NIS kernel hook point not found exactly once")
    out = scratch / "nis-hooked" / "NIS_Scaler.h"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text.replace(NIS_HOOK_AFTER, NIS_HOOK_AFTER + NIS_HOOK), encoding="utf-8", newline="\n")
    return out


def compile_shader(kind: str, defines: list, target: Path, scratch: Path):
    profile = ["-T", "cs_6_0"]
    extra = list(defines)
    if kind == "warp":
        source = ROOT / f"shaders/{WARP}.hlsl"
    else:
        source = ROOT / "shaders/Nis.hlsl"
        extra.append("NIS_HDR_MODE=1")
        if kind == "nis16":
            profile = ["-T", "cs_6_2", "-enable-16bit-types"]
            extra += ["NIS_USE_HALF_PRECISION=1", "NIS_HLSL_6_2=1"]
        if "VEYRA_NIS_ADAPTIVE" in defines:
            patched_nis_kernel(scratch)
            extra.append(f'VEYRA_NIS_KERNEL="{(scratch / "nis-hooked/NIS_Scaler.h").as_posix()}"')
    cmd = [str(DXC), *profile, "-E", "main", "-O3", "-Qstrip_debug", "-Qstrip_reflect",
           *[f"-D{d}" for d in extra], "-Fo", str(target), str(source)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"dxc failed: {result.stderr[:2000]}")


def build(scratch: Path, donor: Path):
    manifest = {"donor": str(donor), "benchSha256": sha(donor / BENCH), "arms": {}, "disabled": {}}
    # With no research define the workspace sources must reproduce the donor's shaders byte for byte.
    check = scratch / "shaders"
    check.mkdir(parents=True, exist_ok=True)
    for name, kind in ((f"{WARP}.dxil", "warp"), ("NisHdr.dxil", "nis"), ("NisHdrFp16.dxil", "nis16")):
        compile_shader(kind, [], check / name, scratch)
        manifest["disabled"][name] = {"compiled": sha(check / name), "donor": sha(donor / "shaders" / name)}
        if manifest["disabled"][name]["compiled"] != manifest["disabled"][name]["donor"]:
            raise SystemExit(f"{name}: disabled source does not reproduce the donor shader")
    for arm, replaced in ARMS.items():
        bench = scratch / "bench" / arm
        if bench.exists():
            shutil.rmtree(bench)
        shutil.copytree(donor, bench, copy_function=os.link)
        manifest["arms"][arm] = {}
        for name, (kind, defines) in replaced.items():
            target = bench / "shaders" / name
            target.unlink()  # hard link: never write through to the donor
            compile_shader(kind, defines, target, scratch)
            manifest["arms"][arm][name] = {"defines": defines, "sha256": sha(target)}
    (scratch / "build.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(json.dumps(manifest, indent=1))


# ---------------------------------------------------------------------------- bench runner

def run_arm(scratch: Path, arm: str, source: Path, work: Path, args: list, warmup: int, frames: int,
            holds_expected: bool = False) -> list:
    bench = scratch / "bench" / arm / BENCH
    result = veyra_eval.run_bench(bench, source, work, args, 0.0, warmup, frames, 6 << 30, arm)
    report = result["report"]
    if not report or not holds_expected and (result["exitCode"] or not report.get("passed")):
        raise SystemExit(f"{arm}: bench failed with {result['exitCode']}, see {work}")
    if "--fg" in args and not report["config"]["vfgDirectMl"]:
        raise SystemExit(f"{arm}: the AMD DirectML VFG route did not run")
    if "--sr" in args and not report["config"]["srEnabled"]:
        raise SystemExit(f"{arm}: SR did not run")
    entries = [json.loads(line) for line in (work / "frames.jsonl").read_text(encoding="utf-8").splitlines()]
    (work / "command.json").write_text(json.dumps(result["command"]), encoding="utf-8")
    return [e for e in entries if e["data"]]


class Frames:
    """Random access to one bench dump as HxWx3 code values."""

    def __init__(self, work: Path, entries: list):
        self.raw = open(work / "frames.raw", "rb")
        self.entries = entries

    def __getitem__(self, index: int) -> np.ndarray:
        entry = self.entries[index]
        self.raw.seek(entry["offset"])
        return media.decode_dumped(self.raw.read(entry["bytes"]), entry).astype(np.float32)

    def close(self):
        self.raw.close()


def drop_raw(work: Path):
    (work / "frames.raw").unlink(missing_ok=True)


def write_video(path: Path, planes, width: int, height: int, fps: int):
    """10-bit planes to lossless PQ/BT.2020 4:2:0: a luma array (neutral chroma) or a (y, cb, cr) tuple."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "yuv420p10le",
           "-s", f"{width}x{height}", "-r", str(fps), "-color_range", "tv", "-colorspace", "bt2020nc",
           "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-i", "-", "-c:v", "ffv1", "-level", "3",
           "-g", "1", "-color_range", "tv", "-colorspace", "bt2020nc", "-color_primaries", "bt2020",
           "-color_trc", "smpte2084", str(path)]
    process = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    chroma = np.full((height // 2) * (width // 2) * 2, 512, np.uint16).tobytes()
    for plane in planes:
        y, *colour = plane if isinstance(plane, tuple) else (plane,)
        process.stdin.write(np.clip(y + 0.5, 64, 940).astype(np.uint16).tobytes())
        process.stdin.write(b"".join(np.clip(c + 0.5, 64, 960).astype(np.uint16).tobytes() for c in colour)
                            if colour else chroma)
    process.stdin.close()
    if process.wait():
        raise SystemExit("ffmpeg failed")


# ---------------------------------------------------------------------------- frame generation, known reference

W, H = 1920, 1080
SCENES = ("mesh-alias", "mesh-coarse", "occlusion", "hud-text", "translate")
PER_SCENE = 6  # source pictures per scene, hard cut between scenes


def noise(seed: int, cell: int, lo: float, hi: float) -> np.ndarray:
    """Periodic smooth random texture, sampled with wrap-around."""
    rng = np.random.default_rng(seed)
    small = rng.uniform(lo, hi, (H // cell, W // cell)).astype(np.float32)
    y = np.arange(H) / cell
    x = np.arange(W) / cell
    y0, x0 = y.astype(int), x.astype(int)
    fy, fx = (y - y0)[:, None], (x - x0)[None, :]
    y1, x1 = (y0 + 1) % small.shape[0], (x0 + 1) % small.shape[1]
    y0, x0 = y0 % small.shape[0], x0 % small.shape[1]
    top = small[y0][:, x0] * (1 - fx) + small[y0][:, x1] * fx
    bottom = small[y1][:, x0] * (1 - fx) + small[y1][:, x1] * fx
    return (top * (1 - fy) + bottom * fy).astype(np.float32)


def shift(texture: np.ndarray, dx: float, dy: float) -> np.ndarray:
    ix, iy = int(np.floor(dx)), int(np.floor(dy))
    fx, fy = dx - ix, dy - iy
    a = np.roll(texture, (iy, ix), (0, 1))
    if fx == 0 and fy == 0:
        return a
    b = np.roll(texture, (iy, ix + 1), (0, 1))
    c = np.roll(texture, (iy + 1, ix), (0, 1))
    d = np.roll(texture, (iy + 1, ix + 1), (0, 1))
    return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy


def netting(phase_x: float, period: int, width: float, background: np.ndarray) -> np.ndarray:
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    out = background.copy()
    for u in (x - phase_x + y, x - phase_x - y):
        d = np.abs(np.mod(u, period) - period / 2)
        cover = np.clip(width - d + 0.5, 0, 1)
        out = out * (1 - cover) + 90.0 * cover
    return out


def scene_frame(scene: str, t: float) -> np.ndarray:
    """Picture at time t in source-frame units. All motion is analytic, so any t has an exact reference."""
    if scene == "mesh-alias":  # 11 px per frame on a 16 px weave: the shorter match is the wrong one
        return netting(11.0 * t, 16, 1.6, np.full((H, W), 520, np.float32))
    if scene == "mesh-coarse":  # negative control: same motion, unambiguous period
        return netting(11.0 * t, 64, 3.0, noise(7, 96, 420, 560))
    if scene == "occlusion":
        out = shift(noise(11, 12, 220, 560), -6.0 * t, 0)
        x = np.arange(W) - (600 + 30.0 * t)
        cover = np.clip(np.minimum(x + 0.5, 140.5 - x), 0, 1)[None, :]
        return out * (1 - cover) + 110.0 * cover
    if scene == "hud-text":  # static glyph-like strokes over a moving background
        out = shift(noise(13, 24, 200, 520), 18.0 * t, 0)
        for row in range(3):
            for col in range(24):
                left, top = 360 + col * 48, 420 + row * 90
                out[top:top + 48, left:left + 6] = 700
                out[top + (col % 3) * 20:top + (col % 3) * 20 + 6, left:left + 30] = 700
        return out
    if scene == "translate":  # negative control: plain translation
        return shift(noise(17, 16, 200, 640), 12.0 * t, 6.0 * t)
    raise ValueError(scene)


def fg_inputs(scratch: Path) -> tuple:
    root = scratch / "synth"
    root.mkdir(parents=True, exist_ok=True)
    source, truth = root / "fg30.mkv", root / "fg90.mkv"
    if not (source.is_file() and truth.is_file()):
        total = len(SCENES) * PER_SCENE
        write_video(source, (scene_frame(SCENES[n // PER_SCENE], n % PER_SCENE) for n in range(total)), W, H, 30)
        write_video(truth, (scene_frame(SCENES[n // 3 // PER_SCENE], n / 3 % PER_SCENE) for n in range(total * 3)),
                    W, H, 90)
    return source, truth


def luma(frame: np.ndarray) -> np.ndarray:
    return frame @ np.array([0.2627, 0.6780, 0.0593], np.float32)


def pair_end(entry: dict) -> int:
    """Index of the 30 fps picture that ends the pair a generated output lies in (3x: its time is n - 1 + k/3)."""
    return round(entry["pts100ns"] * 30 / 1e7 + 1 - entry["subframe"] / 3)


def cut_probe(scratch: Path, fg_args: list) -> dict:
    """A dark-to-bright cut the graph detects: it must emit no blend of the two shots, identically in every arm.
    The bench rejects any hold frame, so its verdict is expected to be negative here."""
    source = scratch / "synth" / "cut30.mkv"
    if not source.is_file():
        write_video(source, (noise(21, 16, 80, 200) if n < 4 else noise(22, 48, 500, 800) for n in range(8)), W, H, 30)
    out = {}
    for arm in ("base", "warp-side", "warp-near"):
        work = scratch / "runs" / "cut" / arm
        entries = run_arm(scratch, arm, source, work, fg_args, 1, 7, holds_expected=True)
        # source picture 4 is the first one of the new shot; measured picture i is source picture i + 1
        out[arm] = {"generatedAcrossCut": sum(e["kind"] == "generated" and pair_end(e) == 4 for e in entries),
                    "generatedElsewhere": sum(e["kind"] == "generated" and pair_end(e) != 4 for e in entries),
                    "digest": hashlib.sha256("".join(e["sha256"] for e in entries).encode()).hexdigest()}
        drop_raw(work)
    return out


def fg(scratch: Path):
    source, truth = fg_inputs(scratch)
    total = len(SCENES) * PER_SCENE
    work = scratch / "runs" / "fg"
    ref_entries = run_arm(scratch, "base", truth, work / "reference", [], 0, total * 3 - 2)
    ref = Frames(work / "reference", ref_entries)
    fg_args = ["--fg", "vfg-med", "--fg-mult", "3"]
    out = {}
    for arm in ("base", "warp-side", "warp-near", "warp-side-dbg"):
        entries = run_arm(scratch, arm, source, work / arm, fg_args, 1, total - 1)
        out[arm] = (Frames(work / arm, entries), entries)
    base_frames, base_entries = out["base"]
    for e in base_entries:  # the mapping above is only valid if every output sits on a 90 fps tick
        assert abs(e["pts100ns"] * 90 / 1e7 - round(e["pts100ns"] * 90 / 1e7)) < 0.1, e  # the container keeps milliseconds
        if e["kind"] == "generated":
            assert round(e["pts100ns"] * 90 / 1e7) == 3 * pair_end(e) - 3 + e["subframe"], e
    results = {arm: {s: [] for s in SCENES} for arm in out if arm != "warp-side-dbg"}
    flags = {s: [] for s in SCENES}
    cuts = []
    for i, entry in enumerate(base_entries):
        if entry["kind"] != "generated":
            continue
        n = pair_end(entry)
        n_gt = round(entry["pts100ns"] * 90 / 1e7)
        scene, local = SCENES[n // PER_SCENE], n % PER_SCENE
        if local == 0:  # pair spans a hard cut: every arm must pass a real picture through
            nxt = next(j for j in range(i + 1, len(base_entries)) if base_entries[j]["kind"] == "real")
            for arm in results:
                frames = out[arm][0]
                cuts.append({"arm": arm, "scene": scene, "equalsCurrent": bool(np.array_equal(frames[i], frames[nxt]))})
            continue
        if n_gt >= len(ref_entries):
            continue
        gt = luma(ref[n_gt])
        previous_gt = luma(ref[n_gt - 1])
        errors = {}
        for arm in results:
            frames = out[arm][0]
            picture = luma(frames[i])
            previous = luma(frames[i - 1]) if i else picture
            error = np.abs(picture - gt)
            errors[arm] = error
            results[arm][scene].append({
                "mae": float(error.mean()),
                "bad": float((error > 40).mean()),
                # how far the step from the previous output differs from the true step (judder)
                "stepError": float(np.abs((picture - previous) - (gt - previous_gt)).mean()),
                "stepRatio": float(np.abs(picture - previous).mean() / max(np.abs(gt - previous_gt).mean(), 1e-3)),
            })
        dbg = out["warp-side-dbg"][0][i]
        side = out["warp-side"][0][i]
        flagged = np.abs(dbg - side).max(axis=-1) > 24
        wrong = errors["base"] > 40
        flags[scene].append({
            "coverage": float(flagged.mean()),
            "wrongFlagged": float(flagged[wrong].mean()) if wrong.any() else None,
            "rightFlagged": float(flagged[~wrong].mean()),
        })

    def mean(rows, key):
        values = [r[key] for r in rows if r[key] is not None]
        return round(float(np.mean(values)), 4) if values else None

    summary = {
        "units": "10-bit output code values; bad = share of pixels off by more than 40; reference = the same "
                 "bench without FG on the analytic 90 fps picture",
        "scenes": {s: {arm: {k: mean(results[arm][s], k) for k in ("mae", "bad", "stepError", "stepRatio")}
                       for arm in results} for s in SCENES},
        "confidenceFlags": {s: {k: mean(flags[s], k) for k in ("coverage", "wrongFlagged", "rightFlagged")}
                            for s in SCENES},
        "detectedCutPassThrough": cut_probe(scratch, fg_args),
        "similarBrightnessCutEqualsCurrent": {arm: f"{sum(c['equalsCurrent'] for c in cuts if c['arm'] == arm)}/"
                                f"{sum(1 for c in cuts if c['arm'] == arm)}" for arm in results},
        "outputs": {arm: {"real": sum(e["kind"] == "real" for e in out[arm][1]),
                          "generated": sum(e["kind"] == "generated" for e in out[arm][1])} for arm in out},
        "digests": {arm: hashlib.sha256("".join(e["sha256"] for e in out[arm][1]).encode()).hexdigest()
                    for arm in out},
    }
    # one picture per scene: reference | base | side | near | flags, 1:1 crop, plain PQ code values
    crops = scratch / "crops"
    crops.mkdir(exist_ok=True)
    for k, scene in enumerate(SCENES):
        i = next(i for i, e in enumerate(base_entries) if e["kind"] == "generated" and e["subframe"] == 1
                 and pair_end(e) == k * PER_SCENE + 3)
        cx = {"occlusion": 660, "hud-text": 480}.get(scene, 900)
        row = [ref[round(base_entries[i]["pts100ns"] * 90 / 1e7)]] + \
              [out[a][0][i] for a in ("base", "warp-side", "warp-near", "warp-side-dbg")]
        sheet(crops / f"fg_{scene}.png", [p[400:640, cx:cx + 320] for p in row], 2)
    for arm, (frames, _) in out.items():
        frames.close()
        drop_raw(work / arm)
    ref.close()
    drop_raw(work / "reference")
    (scratch / "fg.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


def sheet(path: Path, pictures: list, zoom: int = 1):
    gap = np.full((pictures[0].shape[0], 6, 3), 1023, np.float32)
    parts = []
    for p in pictures:
        parts += [p, gap]
    image = np.concatenate(parts[:-1], axis=1)
    image = np.repeat(np.repeat(image, zoom, 0), zoom, 1)
    eight = np.clip(image / 1023 * 255 * 1.3, 0, 255).astype(np.uint8)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                    f"{eight.shape[1]}x{eight.shape[0]}", "-i", "-", "-frames:v", "1", "-update", "1", str(path)],
                   input=eight.tobytes(), check=True)


# ---------------------------------------------------------------------------- real texture, known motion

PAN_SPEEDS = (6, 12, 24, 48)  # px per 30 fps picture, both axes moving; multiples of 6 need no resampling
PAN_MARGIN = 160  # the picture wraps around; only the interior is scored


def panned(planes: tuple, speed: int, thirds: int) -> tuple:
    """A still picture moved right by speed px and down by half that per source picture, at thirds / 3 pictures."""
    dx, dy = speed * thirds // 3, speed // 2 * thirds // 3
    y, cb, cr = planes
    return (np.roll(y, (dy, dx), (0, 1)),
            *(np.roll(c, (dy // 2, dx // 2), (0, 1)) for c in (cb, cr)))


def still(source: Path, index: int) -> tuple:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-vf", f"select=eq(n\\,{index})",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "yuv420p10le", "-"],
                         capture_output=True, check=True).stdout
    data = np.frombuffer(raw, np.uint16).astype(np.float32)
    luma_end, cb_end = W * H, W * H * 5 // 4
    return (data[:luma_end].reshape(H, W), data[luma_end:cb_end].reshape(H // 2, W // 2),
            data[cb_end:].reshape(H // 2, W // 2))


def pan(scratch: Path, source: Path, index: int):
    """Error of the arms on real footage texture whose true in-between pictures are known. Motion is global, so
    this says nothing about occlusion; it asks whether a crisper moving texture is also in the right place."""
    planes = still(source, index)
    out_dir = scratch / "runs" / "pan"
    summary = {"input": str(source), "inputSha256": sha(source), "frame": index, "speeds": {}}
    inner = (slice(PAN_MARGIN, H - PAN_MARGIN), slice(PAN_MARGIN, W - PAN_MARGIN))
    for speed in PAN_SPEEDS:
        low, high = scratch / "synth" / f"pan{speed}_30.mkv", scratch / "synth" / f"pan{speed}_90.mkv"
        low.parent.mkdir(parents=True, exist_ok=True)
        write_video(low, (panned(planes, speed, 3 * n) for n in range(PER_SCENE)), W, H, 30)
        write_video(high, (panned(planes, speed, n) for n in range(PER_SCENE * 3)), W, H, 90)
        ref = Frames(out_dir / "reference", run_arm(scratch, "base", high, out_dir / "reference", [], 0,
                                                    PER_SCENE * 3 - 2))
        out = {}
        for arm in ("base", "warp-side", "warp-side-dbg"):
            entries = run_arm(scratch, arm, low, out_dir / arm, ["--fg", "vfg-med", "--fg-mult", "3"], 1,
                              PER_SCENE - 1)
            out[arm] = (Frames(out_dir / arm, entries), entries)
        rows = {"base": [], "warp-side": []}
        changed = [0.0, 0.0, 0]  # baseline error, arm error, pixels
        for i, e in enumerate(out["base"][1]):
            if e["kind"] != "generated":
                continue
            truth = luma(ref[round(e["pts100ns"] * 90 / 1e7)])[inner]
            pictures = {a: luma(out[a][0][i])[inner] for a in rows}
            errors = {a: np.abs(p - truth) for a, p in pictures.items()}
            for a in rows:
                rows[a].append((float(errors[a].mean()), float((errors[a] > 40).mean())))
            mask = np.abs(pictures["warp-side"] - pictures["base"]) > 24
            changed[0] += float(errors["base"][mask].sum())
            changed[1] += float(errors["warp-side"][mask].sum())
            changed[2] += int(mask.sum())
        level = {a: {"mae": round(float(np.mean([v[0] for v in r])), 3),
                     "bad": round(float(np.mean([v[1] for v in r])), 5)} for a, r in rows.items()}
        level["generated"] = len(rows["base"])
        if changed[2]:
            level["whereItDiffers"] = {"pixels": changed[2], "baselineMae": round(changed[0] / changed[2], 2),
                                       "armMae": round(changed[1] / changed[2], 2)}
        summary["speeds"][str(speed)] = level
        for arm, (frames, _) in out.items():
            frames.close()
            drop_raw(out_dir / arm)
        ref.close()
        drop_raw(out_dir / "reference")
        low.unlink()
        high.unlink()
    (scratch / "pan.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


# ---------------------------------------------------------------------------- scaling, known reference

OW, OH = 2560, 1440


def spatial_reference(t: int) -> np.ndarray:
    """2560x1440 picture with named regions: flat ramps, hard edges and strokes, fine texture, near black."""
    out = np.empty((OH, OW), np.float32)
    out[:] = np.linspace(380, 460, OW, dtype=np.float32)[None, :]  # flat sky ramp
    y, x = np.mgrid[0:OH, 0:OW].astype(np.float32)
    x = x - 3.0 * t
    faint = 12 * np.sin((x + 2 * y) * 2 * np.pi / 11)  # weak but real detail
    out[180:360] += faint[180:360]
    # strokes and hard edges
    region = (y >= 360) & (y < 720)
    stroke = (np.mod(x, 40) < 4) | ((np.mod(y, 56) < 4) & (np.mod(x, 40) < 26))
    out[region] = np.where(stroke, 700, 260)[region]
    # fine texture: diagonal weave and random grain
    region = (y >= 720) & (y < 1080)
    weave = 430 + 110 * np.sin((x + y) * 2 * np.pi / 7) * np.sin((x - y) * 2 * np.pi / 9)
    out[region] = weave[region]
    grain = np.roll(np.random.default_rng(3).uniform(260, 600, (360 // 2, OW // 2)), 0, 1)
    grain = np.roll(np.repeat(np.repeat(grain, 2, 0), 2, 1), 3 * t, 1)
    out[720:1080, OW // 2:] = grain[:, OW // 2:]
    # near black with a few dim edges
    out[1080:] = 68
    out[1140:1220][:, np.mod(np.arange(OW) - 3 * t, 120) < 40] = 100
    out[1260:] = 450  # flat in the reference; the compressed source alone gets noise here
    return out


def degraded(t: int) -> np.ndarray:
    """What goes into the encoder: the reference plus per-picture grain in the flat band."""
    out = spatial_reference(t)
    grain = np.random.default_rng(100 + t).normal(0, 9, (90, OW // 2)).astype(np.float32)
    out[1260:] += np.repeat(np.repeat(grain, 2, 0), 2, 1)
    return out


REGIONS = {"flat": (20, 160), "faint-detail": (200, 340), "edges": (400, 680), "texture": (760, 1040),
           "near-black": (1100, 1240), "noisy-flat": (1280, 1420)}


def nis_inputs(scratch: Path, crf: int, frames: int) -> tuple:
    root = scratch / "synth"
    root.mkdir(parents=True, exist_ok=True)
    reference, source = root / "sp2_ref.mkv", root / f"sp2_crf{crf}.mkv"
    dirty = root / "sp2_degraded.mkv"
    if not dirty.is_file():
        write_video(dirty, (degraded(t) for t in range(frames)), OW, OH, 30)
    if not reference.is_file():
        write_video(reference, (spatial_reference(t) for t in range(frames)), OW, OH, 30)
    if not source.is_file():
        encode_source(dirty, source, crf)
    return reference, source


# (y, cb, cr) codes of eight saturated and neutral bars
COLOUR_BARS = ((300, 400, 700), (400, 600, 400), (500, 300, 600), (350, 700, 450),
               (250, 512, 512), (450, 450, 650), (300, 650, 600), (520, 380, 420))


def colour_reference() -> tuple:
    """2560x1440 saturated bars with faint and hard luma strokes, so sharpening acts on coloured edges."""
    bar = np.arange(OW) // (OW // len(COLOUR_BARS))
    y_bar, cb_bar, cr_bar = (np.array(c, np.float32)[bar] for c in zip(*COLOUR_BARS))
    x = np.arange(OW)[None, :]
    rows = np.arange(OH)[:, None]
    y = y_bar[None, :] + np.where(rows < OH // 2, 14 * np.sin((x + 2 * rows) * 2 * np.pi / 11),
                                  np.where(np.mod(x, 40) < 4, 120, 0))
    return (y.astype(np.float32), np.tile(cb_bar[::2], (OH // 2, 1)), np.tile(cr_bar[::2], (OH // 2, 1)))


def nis_colour(scratch: Path) -> dict:
    """Chroma error (R-Y and B-Y of the output against the reference) with each sharpening choice, crf 24."""
    root = scratch / "synth"
    root.mkdir(parents=True, exist_ok=True)
    reference, source = root / "colour_ref.mkv", root / "colour_crf24.mkv"
    if not reference.is_file():
        write_video(reference, (colour_reference() for _ in range(4)), OW, OH, 30)
    if not source.is_file():
        encode_source(reference, source, 24)
    work = scratch / "runs" / "nis-colour"
    ref = Frames(work / "reference", run_arm(scratch, "base", reference, work / "reference", [], 0, 4))
    out = {}
    for name, arm, sharpness in (("s0", "base", 0), ("s25", "base", 25), ("adaptive", "nis-adaptive", 25)):
        frames = Frames(work / name, run_arm(scratch, arm, source, work / name, nis_args(sharpness), 0, 4))
        errors = []
        for i in range(4):
            picture, gt = frames[i], ref[i]
            chroma = (picture - luma(picture)[..., None]) - (gt - luma(gt)[..., None])
            errors.append(float(np.abs(chroma[..., [0, 2]]).mean()))
        out[name] = round(float(np.mean(errors)), 4)
        frames.close()
        drop_raw(work / name)
    ref.close()
    drop_raw(work / "reference")
    return out


def encode_source(picture: Path, source: Path, crf: int):
    """The compressed 1080p input of a 1440p picture."""
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(picture), "-vf",
                    "scale=1920:1080:flags=lanczos", "-c:v", "libx265", "-preset", "medium", "-crf", str(crf),
                    "-pix_fmt", "yuv420p10le", "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                    "-colorspace", "bt2020nc", "-color_range", "tv", "-x265-params", "log-level=error",
                    str(source)], check=True)


def overshoot(picture: np.ndarray, reference: np.ndarray) -> float:
    """Halo measure: mean distance by which pixels leave the range of the reference's 7x7 neighbourhood."""
    low, high = reference.copy(), reference.copy()
    for axis in (0, 1):
        lows = [np.roll(low, k, axis) for k in range(-3, 4)]
        highs = [np.roll(high, k, axis) for k in range(-3, 4)]
        low, high = np.minimum.reduce(lows), np.maximum.reduce(highs)
    return float((np.maximum(picture - high, 0) + np.maximum(low - picture, 0)).mean())


def nis_args(sharpness: int) -> list:
    return ["--sr", "nis", "--sr-target", "1440p", "--nis-sharpness", str(sharpness)]


def nis(scratch: Path):
    count = 8
    summary = {"units": "10-bit output code values against the uncompressed 1440p reference through the same bench",
               "levels": {}}
    crops = scratch / "crops"
    crops.mkdir(exist_ok=True)
    for crf in (24, 34):
        reference, source = nis_inputs(scratch, crf, count)
        work = scratch / "runs" / f"nis-crf{crf}"
        ref_entries = run_arm(scratch, "base", reference, work / "reference", [], 0, count)
        ref = Frames(work / "reference", ref_entries)
        arms = {"s0": ("base", 0), "s25": ("base", 25), "adaptive": ("nis-adaptive", 25), "unit": ("nis-unit", 25)}
        out, level = {}, {}
        for name, (arm, sharpness) in arms.items():
            entries = run_arm(scratch, arm, source, work / name, nis_args(sharpness), 0, count)
            out[name] = (Frames(work / name, entries), entries)
        for name, (frames, entries) in out.items():
            rows = {r: [] for r in REGIONS}
            flicker = {r: [] for r in REGIONS}
            for i in range(len(entries)):
                picture, gt = luma(frames[i]), luma(ref[i])
                previous = (luma(frames[i - 1]), luma(ref[i - 1])) if i else None
                for region, (top, bottom) in REGIONS.items():
                    error = picture[top:bottom] - gt[top:bottom]
                    rows[region].append((float(np.abs(error).mean()), float((error ** 2).mean()),
                                         float(np.abs(error).max())))
                    if previous is not None:
                        old = previous[0][top:bottom] - previous[1][top:bottom]
                        # the reference pans 3 px per picture; compare error magnitudes, not pixel positions
                        flicker[region].append(float(abs(np.abs(error).mean() - np.abs(old).mean())))
            level[name] = {r: {"mae": round(float(np.mean([v[0] for v in rows[r]])), 3),
                               "psnr": round(float(10 * np.log10(1023 ** 2 / np.mean([v[1] for v in rows[r]]))), 3),
                               "maxAbs": max(v[2] for v in rows[r]),
                               "errorPulse": round(float(np.mean(flicker[r])), 4)} for r in REGIONS}
        top, bottom = REGIONS["edges"]
        for name, (frames, entries) in out.items():
            level[name]["edges"]["overshoot"] = round(float(np.mean(
                [overshoot(luma(frames[i])[top:bottom], luma(ref[i])[top:bottom]) for i in range(len(entries))])), 4)
        level["digests"] = {n: hashlib.sha256("".join(e["sha256"] for e in v[1]).encode()).hexdigest()
                            for n, v in out.items()}
        level["unitEqualsS25"] = level["digests"]["unit"] == level["digests"]["s25"]
        summary["levels"][f"crf{crf}"] = level
        for region, (top, _) in REGIONS.items():
            picks = [ref[3]] + [out[n][0][3] for n in ("s0", "s25", "adaptive")]
            left = 1500 if region == "texture" else 600
            sheet(crops / f"nis_crf{crf}_{region}.png", [p[top + 10:top + 130, left:left + 200] for p in picks], 3)
        for name, (frames, _) in out.items():
            frames.close()
            drop_raw(work / name)
        ref.close()
        drop_raw(work / "reference")
    summary["colourChromaMae"] = nis_colour(scratch)
    (scratch / "nis.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


# ---------------------------------------------------------------------------- real excerpts

SPATIAL = ["--compression-restore-strength", "0.5", "--hdr-detail-restore-strength", "0.3"]  # M11 exp-fixed
LEAD = 120  # pictures before the first measured one in an excerpt


def decimated(scratch: Path, source: Path, name: str, step: int) -> Path:
    """Every step-th picture of a 180-picture excerpt, lossless, with the source colour tags."""
    target = scratch / "excerpts" / f"{name}_step{step}.mkv"
    if not target.is_file():
        target.parent.mkdir(exist_ok=True)
        entry = {"fps": (60000, 1001), "pixFmt": "yuv420p10le", "colorPrimaries": "bt2020",
                 "colorTransfer": "smpte2084", "colorMatrix": "bt2020nc", "colorRange": "tv",
                 "chromaLocation": "unknown"}
        veyra_eval.decimate(source, entry, 0, 180, step, target)
    return target


def window(diff: np.ndarray, w: int, h: int, pick=np.argmax) -> tuple:
    """Top-left of the w x h block with the largest (or, with argmin, smallest) mean of diff."""
    rows, cols = diff.shape[0] // h, diff.shape[1] // w
    blocks = diff[:rows * h, :cols * w].reshape(rows, h, cols, w).mean(axis=(1, 3))
    y, x = np.unravel_index(pick(blocks), blocks.shape)
    return int(x) * w, int(y) * h


def crop(picture: np.ndarray, at: tuple, w: int, h: int) -> np.ndarray:
    return picture[at[1]:at[1] + h, at[0]:at[0] + w]


def wants_clip(scratch: Path, name: str) -> bool:
    listed = scratch / "clips-for"
    return listed.is_file() and name in listed.read_text(encoding="utf-8").split()


def real_fg(scratch: Path, source: Path, name: str, out_dir: Path) -> dict:
    """30 fps content to 90 fps at Medium 3x with the M11 spatial config: what changes, and where."""
    content = decimated(scratch, source, name, 2)
    args = [*nis_args(25), *SPATIAL, "--fg", "vfg-med", "--fg-mult", "3"]
    out = {}
    for arm in ("base", "warp-side", "warp-near", "warp-side-dbg"):
        entries = run_arm(scratch, arm, content, out_dir / arm, args, 45, 45)
        out[arm] = (Frames(out_dir / arm, entries), entries)
    base, entries = out["base"]
    generated = [i for i, e in enumerate(entries) if e["kind"] == "generated" and i > 0]
    stats = {arm: {"changed": [], "step": [], "stalled": 0} for arm in ("base", "warp-side", "warp-near")}
    coverage, worst = [], {"warp-side": (0.0, None), "warp-near": (0.0, None)}
    for i in generated:
        reference = luma(base[i])
        coverage.append(float((np.abs(out["warp-side-dbg"][0][i] - out["warp-side"][0][i]).max(axis=-1) > 24).mean()))
        for arm in stats:
            picture, previous = luma(out[arm][0][i]), luma(out[arm][0][i - 1])
            step = float(np.abs(picture - previous).mean())
            stats[arm]["step"].append(step)
            stats[arm]["stalled"] += step < 0.25
            difference = np.abs(picture - reference)
            stats[arm]["changed"].append(float((difference > 40).mean()))
            if arm != "base":
                x, y = window(difference, 320, 240)
                score = float(difference[y:y + 240, x:x + 320].mean())
                if score > worst[arm][0]:
                    worst[arm] = (score, i, (x, y))
    positions = {}
    for arm in stats:
        steps = {0: [], 1: [], 2: []}  # into the first generated, between them, into the real picture
        for i in range(1, len(entries)):
            position = (entries[i]["subframe"] - 1) if entries[i]["kind"] == "generated" else 2
            steps[position].append(float(np.abs(luma(out[arm][0][i]) - luma(out[arm][0][i - 1])).mean()))
        positions[arm] = [round(float(np.mean(steps[k])), 2) for k in (0, 1, 2)]
    for arm, (score, i, *at) in worst.items():
        if i is None:
            continue
        at = at[0]
        # the pair around the most changed output: real, generated, generated, real; one row per arm
        first = i - entries[i]["subframe"]
        rows = [np.concatenate([crop(out[a][0][j], at, 320, 240) for j in range(max(first, 0), first + 4)], axis=1)
                for a in ("base", arm, "warp-side-dbg")]
        gap = np.full((6, rows[0].shape[1], 3), 1023, np.float32)
        sheet(out_dir.parent / f"fg_{name}_{arm}.png", [np.concatenate([rows[0], gap, rows[1], gap, rows[2]])])
    result = {"generatedScored": len(generated), "flaggedCoverage": round(float(np.mean(coverage)), 4),
              "arms": {arm: {"pixelsChangedFromBase": round(float(np.mean(v["changed"])), 5),
                             "meanStep": round(float(np.mean(v["step"])), 3), "stalledOutputs": int(v["stalled"])}
                       for arm, v in stats.items()},
              "digests": {a: hashlib.sha256("".join(e["sha256"] for e in v[1]).encode()).hexdigest()
                          for a, v in out.items()}}
    result["stepByPosition"] = positions
    result["m11Parity"] = m11_parity(scratch, name, entries)
    if wants_clip(scratch, name):
        clip(out_dir.parent / f"clip_fg_{name}", out["base"], out["warp-side"], "90000/1001")
    for arm, (frames, _) in out.items():
        frames.close()
        drop_raw(out_dir / arm)
    return result


def m11_parity(scratch: Path, name: str, entries: list) -> str:
    """Base outputs that M11 also produced (same source picture, subframe and config) must be byte identical."""
    m11 = scratch.parent / "hydra2-m11-quality" / "fg" / name
    old = list(m11.glob("in00*/cr-exp-fixed-fg-med/frames.jsonl"))
    if not old:
        return "no matching M11 arm"
    then = {(e["pts100ns"], e["kind"], e["subframe"]): e["sha256"]
            for e in map(json.loads, old[0].read_text(encoding="utf-8").splitlines()) if e["data"]}
    same = [then[k] == e["sha256"] for e in entries if (k := (e["pts100ns"], e["kind"], e["subframe"])) in then]
    return f"{sum(same)}/{len(same)} outputs identical to M11"


def real_withheld(scratch: Path, source: Path, name: str, out_dir: Path) -> dict:
    """Real reference: feed every 4th picture (every other distinct one), interpolate 2x, compare with the one left out.
    Motion per pair is twice the live case and the source is compressed; differences between arms are what matter."""
    content = decimated(scratch, source, name, 4)
    truth = run_arm(scratch, "base", source, out_dir / "truth", [], LEAD, 60)
    ref = Frames(out_dir / "truth", truth)
    by_time = {round(e["pts100ns"] / 1e5): i for i, e in enumerate(truth)}  # 10 ms slots, pictures are 16.7 ms apart
    result, baseline = {}, None
    for arm in ("base", "warp-side", "warp-near"):
        entries = run_arm(scratch, arm, content, out_dir / arm, ["--fg", "vfg-med", "--fg-mult", "2"], 30, 15)
        frames = Frames(out_dir / arm, entries)
        errors, bad, moved = [], [], [0.0, 0.0, 0]  # baseline error, arm error, pixels
        for i, e in enumerate(entries):
            if e["kind"] != "generated":
                continue
            want = e["pts100ns"]
            j = min(range(len(truth)), key=lambda k: abs(truth[k]["pts100ns"] - want))
            if abs(truth[j]["pts100ns"] - want) > 80000:
                continue
            difference = np.abs(luma(frames[i]) - luma(ref[j]))
            errors.append(float(difference.mean()))
            bad.append(float((difference > 40).mean()))
            if baseline is not None:
                old = luma(baseline[i])
                mask = np.abs(luma(frames[i]) - old) > 24
                moved[0] += float(np.abs(old - luma(ref[j]))[mask].sum())
                moved[1] += float(difference[mask].sum())
                moved[2] += int(mask.sum())
        if arm == "base":
            baseline = frames
        else:
            frames.close()
            drop_raw(out_dir / arm)
        result[arm] = {"scored": len(errors), "mae": round(float(np.mean(errors)), 4),
                       "bad": round(float(np.mean(bad)), 5)}
        if moved[2]:
            result[arm]["whereItDiffers"] = {"pixels": moved[2], "baselineMae": round(moved[0] / moved[2], 2),
                                             "armMae": round(moved[1] / moved[2], 2)}
    baseline.close()
    drop_raw(out_dir / "base")
    ref.close()
    drop_raw(out_dir / "truth")
    return result


def local_range(y: np.ndarray) -> np.ndarray:
    """Mean absolute gradient over 8 x 8 blocks, expanded back to pixels."""
    g = np.abs(np.diff(y, axis=0, prepend=y[:1])) + np.abs(np.diff(y, axis=1, prepend=y[:, :1]))
    h, w = y.shape
    blocks = g.reshape(h // 8, 8, w // 8, 8).mean(axis=(1, 3))
    return np.repeat(np.repeat(blocks, 8, 0), 8, 1)


def real_nis(scratch: Path, source: Path, name: str, out_dir: Path) -> dict:
    """FG off. No reference exists, so this reports where the sharpening goes, not which picture is better."""
    out = {}
    for label, arm, sharpness in (("s0", "base", 0), ("s25", "base", 25), ("adaptive", "nis-adaptive", 25)):
        entries = run_arm(scratch, arm, source, out_dir / label, [*nis_args(sharpness), *SPATIAL], LEAD, 30)
        out[label] = (Frames(out_dir / label, entries), entries)
    bins = {"flat": (0, 6), "weak": (6, 20), "detail": (20, 1e9)}
    added = {b: {"s25": 0.0, "adaptive": 0.0, "pixels": 0} for b in bins}
    pulse = {"s25": [], "adaptive": []}
    previous = None
    for i in range(30):
        y = {n: luma(out[n][0][i]) for n in out}
        activity = local_range(y["s0"])
        delta = {n: y[n] - y["s0"] for n in ("s25", "adaptive")}
        for b, (lo, hi) in bins.items():
            mask = (activity >= lo) & (activity < hi)
            added[b]["pixels"] += int(mask.sum())
            for n in delta:
                added[b][n] += float(np.abs(delta[n][mask]).sum())
        if previous is not None:
            static = np.abs(y["s0"] - previous[0]) < 2  # where the unsharpened picture did not move
            for n in delta:
                pulse[n].append(float(np.abs(delta[n] - previous[1][n])[static].mean()) if static.any() else 0.0)
        previous = (y["s0"], delta)
    first = {n: luma(out[n][0][5]) for n in out}
    spots = {"changed": window(np.abs(first["adaptive"] - first["s25"]), 200, 120),
             "flat": window(local_range(first["s0"]) + 1000 * (first["s0"] < 200), 200, 120, np.argmin),
             "detail": window(local_range(first["s0"]), 200, 120)}
    rows = [np.concatenate([np.concatenate([crop(out[n][0][5], at, 200, 120), np.full((120, 4, 3), 1023.0)], axis=1)
                            for n in ("s0", "s25", "adaptive")], axis=1) for at in spots.values()]
    gap = np.full((6, rows[0].shape[1], 3), 1023, np.float32)
    sheet(out_dir.parent / f"nis_{name}.png", [np.concatenate([rows[0], gap, rows[1], gap, rows[2]])], 3)
    total = sum(v["pixels"] for v in added.values())
    result = {"bins": {b: {"pixelShare": round(v["pixels"] / total, 4),
                           "addedByS25": round(v["s25"] / max(v["pixels"], 1), 3),
                           "addedByAdaptive": round(v["adaptive"] / max(v["pixels"], 1), 3),
                           "kept": round(v["adaptive"] / max(v["s25"], 1e-9), 3)} for b, v in added.items()},
              "staticPulse": {n: round(float(np.mean(v)), 4) for n, v in pulse.items()},
              "digests": {n: hashlib.sha256("".join(e["sha256"] for e in v[1]).encode()).hexdigest()
                          for n, v in out.items()}}
    if wants_clip(scratch, name):
        clip(out_dir.parent / f"clip_nis_{name}", out["s25"], out["adaptive"], "60000/1001")
    for label, (frames, _) in out.items():
        frames.close()
        drop_raw(out_dir / label)
    return result


def clip(stem: Path, left: tuple, right: tuple, fps: str):
    """Side by side (baseline | candidate), every output in order: HDR10 and a fixed-tone-map SDR copy."""
    frames, entries = left
    other = right[0]
    h, w = entries[0]["height"], entries[0]["width"]
    size = f"{w}x{h}"
    hdr = ["-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc"]
    target = f"{stem}_hdr10.mp4"
    process = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gbrp10le", "-s", size, "-r", fps,
         "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-i", "-", "-vf",
         "scale=out_color_matrix=bt2020nc:out_range=tv,format=yuv420p10le", "-c:v", "libx265", "-preset", "fast",
         "-crf", "14", *hdr, "-x265-params",
         "log-level=error:hdr10=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc", "-tag:v", "hvc1",
         target], stdin=subprocess.PIPE)
    for i in range(len(entries)):
        a, b = frames[i].astype(np.uint16), other[i].astype(np.uint16)
        picture = np.concatenate([a[:, w // 4:w * 3 // 4], b[:, w // 4:w * 3 // 4]], axis=1)  # centre halves
        process.stdin.write(media.planar(picture, 1023))
    process.stdin.close()
    if process.wait():
        raise SystemExit("clip encode failed")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", target, "-vf",
                    "zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
                    "zscale=t=bt709:m=bt709:r=tv,format=yuv420p", "-c:v", "libx264", "-crf", "16",
                    f"{stem}_sdr.mp4"], check=True)


def real(scratch: Path, source: Path, name: str, parts: list):
    work = scratch / "runs" / "real" / name
    made = scratch / "real" / name  # crops and clips that are kept
    made.mkdir(parents=True, exist_ok=True)
    summary = {"input": str(source), "inputSha256": sha(source)}
    for part, run in (("fg", real_fg), ("withheld", real_withheld), ("nis", real_nis)):
        if part in parts:
            summary[part] = run(scratch, source, name, work / part)
            shutil.rmtree(work / part, ignore_errors=True)
    for kept in work.glob("*.*"):
        shutil.move(str(kept), made / kept.name)
    (scratch / f"real_{name}_{'_'.join(parts)}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary))


def combo(scratch: Path, source: Path, name: str):
    """Both research shader families in one graph: adaptive NIS feeding unchanged VFG Medium."""
    content = decimated(scratch, source, name, 2)
    args = [*nis_args(25), *SPATIAL, "--fg", "vfg-med", "--fg-mult", "3"]
    result = {}
    for arm in ("base", "nis-adaptive"):
        work = scratch / "runs" / "combo" / arm
        entries = run_arm(scratch, arm, content, work, args, 45, 15)
        result[arm] = {"real": sum(e["kind"] == "real" for e in entries),
                       "generated": sum(e["kind"] == "generated" for e in entries),
                       "digest": hashlib.sha256("".join(e["sha256"] for e in entries).encode()).hexdigest()}
        drop_raw(work)
    (scratch / f"combo_{name}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result))


# ---------------------------------------------------------------------------- arguments

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build", "fg", "nis", "real", "pan", "combo"])
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--donor", type=Path)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--name")
    parser.add_argument("--parts", default="fg,withheld,nis")
    parser.add_argument("--frame", type=int, default=150)
    options = parser.parse_args()
    if options.command == "build":
        build(options.scratch.resolve(), options.donor.resolve())
    elif options.command == "fg":
        fg(options.scratch.resolve())
    elif options.command == "real":
        real(options.scratch.resolve(), options.input.resolve(), options.name, options.parts.split(","))
    elif options.command == "pan":
        pan(options.scratch.resolve(), options.input.resolve(), options.frame)
    elif options.command == "combo":
        combo(options.scratch.resolve(), options.input.resolve(), options.name)
    else:
        nis(options.scratch.resolve())


if __name__ == "__main__":
    main()
