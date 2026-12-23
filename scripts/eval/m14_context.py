#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""M14 research arms: context-aware coarse-to-fine motion in AMD VFG Medium, on the real GPU.

One bench built with -DVEYRA_ENABLE_VFG_MOTION_RESEARCH=ON; VEYRA_VFG_MOTION_RESEARCH picks the arm. Modes
with bit 512 run VfgAmdMedContextMotion.hlsl. Nothing here changes a product default.

    build  --scratch D --donor BENCH_DIR --exe NEW_BENCH_EXE
    synth  --scratch D [--per-scene N]   30->90 known motion: output error, chosen vectors, guard, controls
    real   --scratch D --input V --name N [--clip]   withheld-picture scoring and 30->90 change statistics
"""
import argparse
import json
import shutil
from pathlib import Path

import numpy as np

import m12_quality as m12
import m13_motion as m13

CONTEXT_SHADER = "VfgAmdMedContextMotion.dxil"
W, H = m12.W, m12.H
# coarse = large-window anchors + propagation; c2f = the same plus +-4 px refinement
# noprop = control without propagation; wrong-anchor = control with anchors shifted 16 px
# two-sided = c2f, but nothing is replaced where only one real picture supports the estimate
ARMS = {"coarse": 512, "c2f": 513, "noprop": 515, "wrong-anchor": 517, "two-sided": 769}
for _name, _mode in list(ARMS.items()):
    ARMS[f"used-{_name}"] = _mode + 32   # vector each output pixel uses
    ARMS[f"raw-{_name}"] = _mode + 64    # estimate before the guard, with anchor support
m13.ARMS.update(ARMS)
SYNTH_ARMS = ("off", "coarse", "c2f", "two-sided", "noprop", "wrong-anchor")
FG = m13.FG


def build(scratch: Path, donor: Path, exe: Path):
    m13.build(scratch, donor, exe)
    target = scratch / "bench" / "research" / "shaders" / CONTEXT_SHADER
    shutil.copy2(exe.parent / "shaders" / CONTEXT_SHADER, target)
    manifest = json.loads((scratch / "build.json").read_text(encoding="utf-8"))
    manifest["shaders"][CONTEXT_SHADER] = m12.sha(target)
    (scratch / "build.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print("context shader", manifest["shaders"][CONTEXT_SHADER])


# ---------------------------------------------------------------------------- synthetic scenes, known reference

def cover(left: float, top: float, width: float, height: float) -> np.ndarray:
    """Anti-aliased coverage of a rectangle."""
    x = np.arange(W) - left
    y = np.arange(H) - top
    return (np.clip(np.minimum(x + 0.5, width + 0.5 - x), 0, 1)[None, :] *
            np.clip(np.minimum(y + 0.5, height + 0.5 - y), 0, 1)[:, None]).astype(np.float32)


def inside(left: float, top: float, width: float, height: float, margin: float = 0) -> np.ndarray:
    mask = np.zeros((H, W), bool)
    mask[max(int(top + margin), 0):int(top + height - margin), max(int(left + margin), 0):int(left + width - margin)] = True
    return mask


def paste(base: np.ndarray, layer: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    return base * (1 - alpha) + layer * alpha


BAND = 64  # frame thickness


def framed(base: np.ndarray, t: float, speed: float, left: float, top: float, width: float, height: float):
    """A textured (distinctive) rectangular frame with a 16 px weave inside, both moving `speed` px per picture."""
    x = left + speed * t
    weave = m12.netting(speed * t, 16, 1.6, np.full((H, W), 520, np.float32))
    wood = m12.shift(m12.noise(41, 24, 140, 860), speed * t, 0)
    out = paste(base, wood, cover(x, top, width, height))
    return paste(out, weave, cover(x + BAND, top + BAND, width - 2 * BAND, height - 2 * BAND))


def background() -> np.ndarray:
    return m12.noise(43, 120, 400, 520)


def framed_scene(speed: float, left: float = 240):
    def picture(t):
        return framed(background(), t, speed, left, 180, 1200, 720)

    def regions(t, n):
        x = left + speed * t
        frame = inside(x, 180, 1200, 720) & ~inside(x, 180, 1200, 720, BAND)
        return {"interior": (inside(x, 180, 1200, 720, BAND + 24), (speed, 0.0)), "frame": (frame, (speed, 0.0))}

    return picture, regions


FRONT = (1080, 360, 240, 320, -24.0)  # left, top, width, height, speed of the independent object


def independent_picture(t):
    out = framed(background(), t, 11.0, 240, 180, 1200, 720)
    left, top, width, height, speed = FRONT
    front = m12.shift(m12.noise(37, 8, 150, 800), speed * t, 0)
    return paste(out, front, cover(left + speed * t, top, width, height))


def independent_regions(t, n):
    left, top, width, height, speed = FRONT
    x = left + speed * t
    front = inside(x, top, width, height, 8)
    near = inside(x, top, width, height, -48) & ~inside(x, top, width, height, -4)
    weave = inside(240 + 11 * t, 180, 1200, 720, BAND + 24) & ~inside(x, top, width, height, -48)
    return {"interior": (weave, (11.0, 0.0)), "front": (front, (speed, 0.0)),
            "near-front": (near & inside(240 + 11 * t, 180, 1200, 720, BAND), (11.0, 0.0))}


def parallax_picture(t):
    out = framed(background(), t, 11.0, 120, 180, 960, 720)
    other = m12.shift(m12.noise(47, 16, 180, 760), -10.0 * t, 0)
    return paste(out, other, cover(1220 - 10.0 * t, 120, 620, 840))


def parallax_regions(t, n):
    return {"interior": (inside(120 + 11 * t, 180, 960, 720, BAND + 24), (11.0, 0.0)),
            "other": (inside(1220 - 10 * t, 120, 620, 840, 8), (-10.0, 0.0))}


def m13_regions(name: str):
    true = m13.SCENES[name][1]

    def regions(t, n):
        whole = np.ones((H, W), bool)
        if name == "layers":
            front = inside(1300 - 30 * t, 300, 261, 421)
            return {"back": (~front, (5.0, 0.0)), "front": (inside(1300 - 30 * t, 300, 261, 421, 8), (-30.0, 0.0))}
        if name == "occlusion":
            bar = inside(600 + 30 * t, -10, 141, H + 20)
            return {"back": (~inside(600 + 30 * t - 24, -10, 189, H + 20), (-6.0, 0.0)), "front": (bar, (30.0, 0.0))}
        if name == "hud-text":
            glyphs = m12.scene_frame("hud-text", 0) == 700
            return {"back": (~glyphs, (18.0, 0.0)), "text": (glyphs, (0.0, 0.0))}
        return {"all": (whole, true(n))}

    return regions


SCENES = {name: (m13.SCENES[name][0], m13_regions(name)) for name in m13.SCENES}
SCENES["framed"] = framed_scene(11.0)
SCENES["framed-large"] = framed_scene(27.0, 160)     # beyond one weave period per picture
SCENES["framed-independent"] = (independent_picture, independent_regions)
SCENES["parallax"] = (parallax_picture, parallax_regions)


def textured_of(gt: np.ndarray) -> np.ndarray:
    textured = (np.abs(gt - np.roll(gt, 3, 1)) + np.abs(gt - np.roll(gt, 3, 0))) > 30
    textured[:64] = textured[-64:] = False
    textured[:, :64] = textured[:, -64:] = False
    return textured


def synth_inputs(scratch: Path, per_scene: int, names: list) -> tuple:
    root = scratch / "synth"
    root.mkdir(parents=True, exist_ok=True)
    source, truth = root / f"m14_30_{per_scene}x{len(names)}.mkv", root / f"m14_90_{per_scene}x{len(names)}.mkv"
    if not (source.is_file() and truth.is_file()):
        total = len(names) * per_scene
        m12.write_video(source, (SCENES[names[n // per_scene]][0](n % per_scene) for n in range(total)), W, H, 30)
        m12.write_video(truth, (SCENES[names[n // 3 // per_scene]][0](n / 3 % per_scene) for n in range(total * 3)),
                        W, H, 90)
    return source, truth


def vectors(codes: np.ndarray, kind: str):
    codes = codes.astype(np.float32)
    if kind == "model":
        d0, d1, vy = (m13.decode_signed(codes[..., c]) for c in range(3))
        return d1 - d0, vy, None
    vx, vy, flag = (m13.decode_signed(codes[..., c]) for c in range(3))
    return vx, vy, flag > 25


def synth(scratch: Path, per_scene: int, arms: list, dumps: list, output: str, names: list):
    source, truth = synth_inputs(scratch, per_scene, names)
    total = len(names) * per_scene
    work = scratch / "runs" / "synth"
    ref = m12.Frames(work / "reference",
                     m13.run(scratch, "donor", truth, work / "reference", [], 0, total * 3 - 2))
    out = {}
    for arm in ["donor", *arms]:
        entries = m13.run(scratch, arm, source, work / arm, FG, 1, total - 1, holds_expected=True)
        out[arm] = (m12.Frames(work / arm, entries), entries)
    base, entries = out["off"]
    timeline = [(e["pts100ns"], e["kind"], e["subframe"]) for e in entries]
    for arm, (_, other) in out.items():
        assert [(e["pts100ns"], e["kind"], e["subframe"]) for e in other] == timeline, f"{arm}: other timeline"
    digests = {a: m13.digest(v[1]) for a, v in out.items()}
    summary = {"units": "10-bit luma code; bad = share off by more than 40; within2px on textured pixels",
               "outputs": {"real": sum(e["kind"] == "real" for e in entries),
                           "generated": sum(e["kind"] == "generated" for e in entries)},
               "offEqualsDonor": digests["off"] == digests["donor"], "digests": digests,
               "realPicturesIdentical": {a: all(x["sha256"] == y["sha256"] for x, y in zip(out[a][1], entries)
                                                if y["kind"] == "real") for a in arms},
               "scenes": {s: {} for s in names}}
    scored = {}  # output index -> (scene, t, local pair, reference index)
    for i, e in enumerate(entries):
        if e["kind"] != "generated":
            continue
        n = m12.pair_end(e)
        scene, local = names[n // per_scene], n % per_scene
        index = round(e["pts100ns"] * 90 / 1e7)
        if local and index < total * 3 - 2:
            scored[i] = (scene, local - 1 + e["subframe"] / 3, local, index)
    crops = scratch / "crops" / Path(output).stem
    crops.mkdir(parents=True, exist_ok=True)
    acc: dict = {}
    for i, (scene, t, local, index) in scored.items():
        gt = m12.luma(ref[index])
        textured = textured_of(gt)
        regions = SCENES[scene][1](t, local - 1)
        for arm in arms:
            error = np.abs(m12.luma(out[arm][0][i]) - gt)
            for region, (mask, _) in {**regions, "whole": (np.ones((H, W), bool), None)}.items():
                if mask.any():
                    row = acc.setdefault((scene, region, arm), {"mae": [], "bad": []})
                    row["mae"].append(float(error[mask].mean()))
                    row["bad"].append(float((error[mask] > 40).mean()))
        if local == per_scene - 2 and i - 1 not in scored or local == per_scene - 2 and entries[i]["subframe"] == 1:
            cx, cy = {"occlusion": (700, 400), "layers": (900, 380), "hud-text": (480, 400), "framed": (240, 380),
                      "framed-large": (500, 380), "framed-independent": (840, 420),
                      "parallax": (900, 380)}.get(scene, (900, 400))
            m12.sheet(crops / f"synth_{scene}.png",
                      [p[cy:cy + 240, cx:cx + 320] for p in [ref[index], *(out[a][0][i] for a in arms)]], 2)
    for (scene, region, arm), row in acc.items():
        summary["scenes"][scene].setdefault(region, {})[arm] = {k: round(float(np.mean(v)), 4) for k, v in row.items()}
    for frames, _ in out.values():
        frames.close()
    for arm in out:
        m12.drop_raw(work / arm)

    vec: dict = {}
    for arm in dumps:
        kind = "model" if arm == "dump-model" else "chosen"
        dumped = m13.run(scratch, arm, source, work / arm, FG, 1, total - 1, holds_expected=True)
        frames = m12.Frames(work / arm, dumped)
        for i, (scene, t, local, index) in scored.items():
            textured = textured_of(m12.luma(ref[index]))
            vx, vy, flag = vectors(frames[i], kind)
            for region, (mask, true) in SCENES[scene][1](t, local - 1).items():
                use = textured & mask
                if use.sum() < 200:
                    continue
                error = np.hypot(vx[use] - true[0], vy[use] - true[1])
                row = vec.setdefault((scene, region, arm), {"within2px": [], "flag": [], "medianVx": []})
                row["within2px"].append(float((error <= 2).mean()))
                row["medianVx"].append(float(np.median(vx[use])))
                row["flag"].append(float(flag[use].mean()) if flag is not None else 0.0)
        frames.close()
        m12.drop_raw(work / arm)
    summary["vectors"] = {s: {} for s in names}
    for (scene, region, arm), row in vec.items():
        summary["vectors"][scene].setdefault(region, {})[arm] = {k: round(float(np.mean(v)), 3)
                                                                for k, v in row.items()}
    ref.close()
    m12.drop_raw(work / "reference")
    (scratch / output).write_text(json.dumps(summary, indent=1), encoding="utf-8")
    table(summary)


def table(summary: dict):
    print("outputs", summary["outputs"], "off==donor", summary["offEqualsDonor"],
          "real identical", summary["realPicturesIdentical"])
    for scene, regions in summary["scenes"].items():
        for region, arms in regions.items():
            line = " ".join(f"{a}={v['mae']:.2f}/{v['bad']:.3f}" for a, v in arms.items())
            vec = summary.get("vectors", {}).get(scene, {}).get(region, {})
            line2 = " ".join(f"{a}={v['within2px']:.2f}({v['flag']:.2f},{v['medianVx']:.0f})" for a, v in vec.items())
            print(f"{scene}/{region}: {line}" + (f"\n    vec {line2}" if line2 else ""))


# ---------------------------------------------------------------------------- real excerpts

def withheld(scratch: Path, source: Path, name: str, work: Path, arms: list) -> dict:
    """Every 4th picture in, 2x, compared with the picture left out (motion per pair is twice the live case)."""
    content = m12.decimated(scratch, source, name, 4)
    truth = m13.run(scratch, "donor", source, work / "truth", [], m12.LEAD, 60)
    ref = m12.Frames(work / "truth", truth)
    by_time = {round(e["pts100ns"] / 1e5): i for i, e in enumerate(truth)}
    result, baseline, kept_pictures = {}, {}, {}
    for arm in ["off", *arms]:
        entries = m13.run(scratch, arm, content, work / arm, ["--fg", "vfg-med", "--fg-mult", "2"], 30, 15,
                          holds_expected=True)
        frames = m12.Frames(work / arm, entries)
        rows = {"mae": [], "bad": [], "edgeMae": []}
        moved, better, worse, pixels = [0.0, 0.0, 0], 0, 0, []
        for i, e in enumerate(entries):
            if e["kind"] != "generated":
                continue
            slot = round(e["pts100ns"] / 1e5)
            j = next((by_time[s] for s in (slot, slot - 1, slot + 1) if s in by_time), None)
            if j is None:
                continue
            gt, picture = m12.luma(ref[j]), m12.luma(frames[i])
            error = np.abs(picture - gt)
            edge = (np.abs(gt - np.roll(gt, 2, 1)) + np.abs(gt - np.roll(gt, 2, 0))) > 60
            rows["mae"].append(float(error.mean()))
            rows["bad"].append(float((error > 40).mean()))
            rows["edgeMae"].append(float(error[edge].mean()) if edge.any() else 0.0)
            if arm == "off":
                baseline[e["pts100ns"]] = (picture, error, j, i)
            else:
                b_picture, b_error = baseline[e["pts100ns"]][:2]
                mask = np.abs(picture - b_picture) > 24
                moved[0] += float(b_error[mask].sum())
                moved[1] += float(error[mask].sum())
                moved[2] += int(mask.sum())
                pixels.append(float(mask.mean()))
                delta = float(error.mean() - b_error.mean())
                better, worse = better + (delta < -0.01), worse + (delta > 0.01)
            kept_pictures.setdefault(arm, {})[e["pts100ns"]] = frames[i]
        result[arm] = {k: round(float(np.mean(v)), 5) for k, v in rows.items()}
        result[arm]["scored"] = len(rows["mae"])
        if arm != "off":
            result[arm].update({"changedShare": round(float(np.mean(pixels)), 5),
                                "picturesBetterWorse": [better, worse],
                                "whereItDiffers": None if not moved[2] else
                                {"pixels": moved[2], "offMae": round(moved[0] / moved[2], 2),
                                 "armMae": round(moved[1] / moved[2], 2)}})
        frames.close()
        m12.drop_raw(work / arm)
    # crop where the first candidate departs most: reference | off | arms
    main = arms[0]
    pts = max(baseline, key=lambda p: np.abs(m12.luma(kept_pictures[main][p]) - baseline[p][0]).mean())
    diff = np.abs(m12.luma(kept_pictures[main][pts]) - baseline[pts][0])
    at = m12.window(diff, 320, 240)
    result["cropAt"], result["cropPts"] = list(at), pts
    m12.sheet(work.parent / f"real_{name}.png",
              [m12.crop(p, at, 320, 240) for p in [ref[baseline[pts][2]], *(kept_pictures[a][pts]
                                                                           for a in ["off", *arms])]], 2)
    ref.close()
    m12.drop_raw(work / "truth")
    return result


def live(scratch: Path, source: Path, name: str, work: Path, arms: list, clip: bool) -> dict:
    """30 -> 90 at Medium 3x with the M11 spatial config: cadence and what each arm changes (no reference)."""
    content = m12.decimated(scratch, source, name, 2)
    args = [*m12.nis_args(25), *m12.SPATIAL, *FG]
    out = {}
    for arm in ["off", *arms]:
        entries = m13.run(scratch, arm, content, work / arm, args, 45, 45, holds_expected=True)
        out[arm] = (m12.Frames(work / arm, entries), entries)
    base, entries = out["off"]
    result = {"outputs": len(entries), "generated": sum(e["kind"] == "generated" for e in entries), "arms": {}}
    for arm, (frames, arm_entries) in out.items():
        assert [(e["pts100ns"], e["kind"]) for e in arm_entries] == [(e["pts100ns"], e["kind"]) for e in entries]
        steps, changes, real_equal, previous = [], [], True, m12.luma(frames[0])
        for i in range(1, len(entries)):
            picture = m12.luma(frames[i])
            steps.append(float(np.abs(picture - previous).mean()))
            previous = picture
            if entries[i]["kind"] == "generated":
                changes.append(float((np.abs(picture - m12.luma(base[i])) > 24).mean()))
            else:
                real_equal = real_equal and arm_entries[i]["sha256"] == entries[i]["sha256"]
        result["arms"][arm] = {"meanStep": round(float(np.mean(steps)), 3),
                               "stalled": int(sum(s < 0.25 for s in steps)),
                               "generatedPixelsChanged": round(float(np.mean(changes)), 5),
                               "realPicturesIdentical": real_equal}
    if clip:
        m12.clip(work.parent / f"clip_{name}_off_vs_{arms[0]}", out["off"], out[arms[0]], "90000/1001")
    for arm, (frames, _) in out.items():
        frames.close()
        m12.drop_raw(work / arm)
    return result


def real(scratch: Path, source: Path, name: str, arms: list, clip: bool, skip_live: bool):
    out_dir = scratch / "real" / name
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"input": str(source), "inputSha256": m12.sha(source),
               "withheld": withheld(scratch, source, name, out_dir / "withheld", arms)}
    if not skip_live:
        summary["live"] = live(scratch, source, name, out_dir / "live", arms[:1], clip)
    (scratch / f"real_{name}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("build", "synth", "real"))
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--donor", type=Path)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--name")
    parser.add_argument("--per-scene", type=int, default=7)
    parser.add_argument("--scenes", nargs="+", default=list(SCENES))
    parser.add_argument("--arms", nargs="+")
    parser.add_argument("--dumps", nargs="*")
    parser.add_argument("--output", default="synth.json")
    parser.add_argument("--clip", action="store_true")
    parser.add_argument("--skip-live", action="store_true")
    options = parser.parse_args()
    scratch = options.scratch.resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    if options.command == "build":
        build(scratch, options.donor.resolve(), options.exe.resolve())
    elif options.command == "synth":
        dumps = ["dump-model", "used-c2f", "raw-coarse", "raw-c2f", "raw-noprop", "raw-wrong-anchor"]
        synth(scratch, options.per_scene, options.arms or list(SYNTH_ARMS),
              dumps if options.dumps is None else options.dumps, options.output, options.scenes)
    else:
        real(scratch, options.input.resolve(), options.name, options.arms or ["c2f", "coarse"], options.clip,
             options.skip_live)


if __name__ == "__main__":
    main()
