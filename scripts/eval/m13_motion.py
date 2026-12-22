#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""M13 research arms: causal motion prior and independent motion hypotheses in AMD VFG Medium, on the real GPU.

The arms are one bench built with -DVEYRA_ENABLE_VFG_MOTION_RESEARCH=ON; VEYRA_VFG_MOTION_RESEARCH picks the arm
at run time. Nothing here changes a product default.

    build  --scratch D --donor BENCH_DIR --exe NEW_BENCH_EXE   lay out the research bench, record hashes
    synth  --scratch D        30->90 known-motion scenes: output error, chosen vectors, model offsets, controls
    real   --scratch D --input V --name N   withheld-frame scoring and 30->90 change statistics on an excerpt
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

import numpy as np

import m12_quality as m12

SHADER = "VfgAmdMedMotionResearch.dxil"
ENV = "VEYRA_VFG_MOTION_RESEARCH"
# arm -> research mode; None = variable unset (the product final warp)
ARMS = {"donor": None, "off": None, "pass": 0, "multi": 1, "prior": 2, "both": 3, "wrong-prior": 10,
        "multi-strict": 257, "both-strict": 259,
        "dump-model": 16, "dump-multi": 33, "dump-prior": 34, "dump-both": 35,
        "dump-multi-strict": 289, "dump-both-strict": 291}
CANDIDATES = ("multi", "prior", "both", "multi-strict", "both-strict")
LIVE = ("off", "multi", "prior", "multi-strict", "both-strict")
SYNTH_ARMS = ("donor", "off", "pass", "multi", "prior", "both", "wrong-prior", "multi-strict", "both-strict")
SYNTH_DUMPS = ("dump-model", "dump-multi", "dump-prior", "dump-both", "dump-multi-strict", "dump-both-strict")
FG = ["--fg", "vfg-med", "--fg-mult", "3"]
W, H = m12.W, m12.H


def sha(path) -> str:
    return m12.sha(path)


def build(scratch: Path, donor: Path, exe: Path):
    bench = scratch / "bench" / "research"
    if bench.exists():
        shutil.rmtree(bench)
    shutil.copytree(donor, bench, copy_function=os.link)
    target = bench / m12.BENCH
    target.unlink()  # hard link: never write through to the donor
    shutil.copy2(exe, target)
    built = exe.parent / "shaders"
    manifest = {"donor": str(donor), "donorBenchSha256": sha(donor / m12.BENCH), "benchSha256": sha(target),
                "shaders": {}, "shadersDifferingFromDonor": []}
    for name in sorted(p.name for p in (bench / "shaders").glob("*.dxil")):
        if (built / name).is_file() and sha(built / name) != sha(donor / "shaders" / name):
            manifest["shadersDifferingFromDonor"].append(name)
            (bench / "shaders" / name).unlink()
            shutil.copy2(built / name, bench / "shaders" / name)
    shutil.copy2(built / SHADER, bench / "shaders" / SHADER)
    for name in ("VfgAmdMedFinalWarp.dxil", SHADER):
        manifest["shaders"][name] = sha(bench / "shaders" / name)
    donor_link = scratch / "bench" / "donor"
    if donor_link.exists():
        shutil.rmtree(donor_link)
    shutil.copytree(donor, donor_link, copy_function=os.link)
    (scratch / "build.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(json.dumps(manifest, indent=1))


@contextmanager
def mode(arm: str):
    old = os.environ.pop(ENV, None)
    if ARMS[arm] is not None:
        os.environ[ENV] = str(ARMS[arm])
    try:
        yield
    finally:
        os.environ.pop(ENV, None)
        if old is not None:
            os.environ[ENV] = old


def run(scratch: Path, arm: str, source: Path, work: Path, args: list, warmup: int, frames: int,
        holds_expected: bool = False) -> list:
    """One bench run of one arm; proves from the bench log which final pass ran."""
    bench = scratch / "bench" / ("donor" if arm == "donor" else "research") / m12.BENCH
    with mode(arm):
        result = m12.veyra_eval.run_bench(bench, source, work, args, 0.0, warmup, frames, 6 << 30, arm)
    report = result["report"]
    if not report or not holds_expected and (result["exitCode"] or not report.get("passed")):
        raise SystemExit(f"{arm}: bench failed with {result['exitCode']}, see {work}")
    if "--fg" in args:
        if not report["config"]["vfgDirectMl"]:
            raise SystemExit(f"{arm}: the AMD DirectML VFG route did not run")
        log = (work / "bench.log").read_text(encoding="utf-8", errors="replace")
        marker = f"MOTION RESEARCH merge pass active, mode={ARMS[arm]} "
        if (ARMS[arm] is None) == ("MOTION RESEARCH" in log) or ARMS[arm] is not None and marker not in log:
            raise SystemExit(f"{arm}: the wrong final pass ran, see {work / 'bench.log'}")
    (work / "command.json").write_text(json.dumps({"env": ARMS[arm], "command": result["command"]}), encoding="utf-8")
    entries = [json.loads(line) for line in (work / "frames.jsonl").read_text(encoding="utf-8").splitlines()]
    return [e for e in entries if e["data"]]


def digest(entries: list) -> str:
    return hashlib.sha256("".join(e["sha256"] for e in entries).encode()).hexdigest()


def decode_signed(codes: np.ndarray) -> np.ndarray:
    return (codes - 512.0) / 4.0


# ---------------------------------------------------------------------------- synthetic scenes, known reference

PER_SCENE = 10


def ramp(t: float, start: float, stop: float, rate: float = 1.0) -> float:
    """Position of something whose speed grows from start by rate per source picture until it reaches stop."""
    knee = (stop - start) / rate
    if t <= knee:
        return start * t + 0.5 * rate * t * t
    return start * knee + 0.5 * rate * knee * knee + stop * (t - knee)


def reverse(t: float, speed: float, turn: float) -> float:
    return speed * t if t <= turn else speed * turn - speed * (t - turn)


def flat():
    return np.full((H, W), 520, np.float32)


def layers(t: float) -> np.ndarray:
    """Repetitive background moving 5 px, an independent textured object moving -30 px in front of it."""
    out = m12.netting(5.0 * t, 24, 2.0, m12.noise(31, 96, 430, 560))
    front = m12.shift(m12.noise(37, 8, 150, 800), -30.0 * t, 0)
    x = np.arange(W) - (1300 - 30.0 * t)
    y = np.arange(H) - 300
    cover = (np.clip(np.minimum(x + 0.5, 260.5 - x), 0, 1)[None, :] *
             np.clip(np.minimum(y + 0.5, 420.5 - y), 0, 1)[:, None])
    return out * (1 - cover) + front * cover


# name -> (picture at time t, true background displacement between source pictures n and n+1)
SCENES = {
    "translate": (lambda t: m12.shift(m12.noise(17, 16, 200, 640), 12.0 * t, 6.0 * t), lambda n: (12.0, 6.0)),
    "mesh-ramp": (lambda t: m12.netting(ramp(t, 3, 11), 16, 1.6, flat()),
                  lambda n: (ramp(n + 1, 3, 11) - ramp(n, 3, 11), 0.0)),
    "mesh-alias": (lambda t: m12.netting(11.0 * t, 16, 1.6, flat()), lambda n: (11.0, 0.0)),
    "mesh-reverse": (lambda t: m12.netting(reverse(t, 6, 5), 16, 1.6, flat()),
                     lambda n: (reverse(n + 1, 6, 5) - reverse(n, 6, 5), 0.0)),
    "mesh-coarse": (lambda t: m12.netting(11.0 * t, 64, 3.0, m12.noise(7, 96, 420, 560)), lambda n: (11.0, 0.0)),
    "layers": (layers, lambda n: (5.0, 0.0)),
    "occlusion": (lambda t: m12.scene_frame("occlusion", t), lambda n: (-6.0, 0.0)),
    "hud-text": (lambda t: m12.scene_frame("hud-text", t), lambda n: (18.0, 0.0)),
}


def synth_inputs(scratch: Path) -> tuple:
    root = scratch / "synth"
    root.mkdir(parents=True, exist_ok=True)
    source, truth = root / "m13_30.mkv", root / "m13_90.mkv"
    names = list(SCENES)
    if not (source.is_file() and truth.is_file()):
        total = len(names) * PER_SCENE
        m12.write_video(source, (SCENES[names[n // PER_SCENE]][0](n % PER_SCENE) for n in range(total)), W, H, 30)
        m12.write_video(truth, (SCENES[names[n // 3 // PER_SCENE]][0](n / 3 % PER_SCENE)
                                for n in range(total * 3)), W, H, 90)
    return source, truth


def vector_stats(dumped: np.ndarray, kind: str, true: tuple, textured: np.ndarray, t: float) -> dict:
    """How far the dumped vectors are from the true displacement, on textured pixels."""
    codes = dumped.astype(np.float32)
    if kind == "model":  # offsets to previous and current endpoint, and vertical displacement
        d0, d1, vy = (decode_signed(codes[..., c]) for c in range(3))
        vx = d1 - d0
    else:  # chosen block displacement, override type
        vx, vy = decode_signed(codes[..., 0]), decode_signed(codes[..., 1])
    error = np.hypot(vx - true[0], vy - true[1])[textured]
    out = {"medianError": round(float(np.median(error)), 2), "within2px": round(float((error <= 2).mean()), 4),
           "medianVx": round(float(np.median(vx[textured])), 2)}
    if kind == "model":
        # phase convention check: the offset to the previous picture should be -t of the displacement
        out["medianPrevOffsetX"] = round(float(np.median(d0[textured])), 2)
        out["expectedPrevOffsetX"] = round(-t * true[0], 2)
    else:
        kind_code = np.rint(decode_signed(codes[..., 2]) / 50.0)[textured]
        out["overridden"] = round(float((kind_code > 0).mean()), 4)
        out["byPrior"] = round(float((kind_code == 2).mean()), 4)
    return out


def synth(scratch: Path, arms: list = SYNTH_ARMS, dumps: list = SYNTH_DUMPS, output: str = "synth.json",
          cut_arms: list = ("off", "multi", "prior", "both", "multi-strict", "both-strict")):
    source, truth = synth_inputs(scratch)
    names = list(SCENES)
    total = len(names) * PER_SCENE
    work = scratch / "runs" / "synth"
    ref = m12.Frames(work / "reference", run(scratch, "donor", truth, work / "reference", [], 0, total * 3 - 2))
    out = {}
    for arm in arms:
        # some scene boundaries are detected as cuts: the graph holds there, identically in every arm
        entries = run(scratch, arm, source, work / arm, FG, 1, total - 1, holds_expected=True)
        out[arm] = (m12.Frames(work / arm, entries), entries)
    base, entries = out["off"]
    timeline = [(e["pts100ns"], e["kind"], e["subframe"]) for e in entries]
    for arm, (_, other) in out.items():
        assert [(e["pts100ns"], e["kind"], e["subframe"]) for e in other] == timeline, f"{arm}: other timeline"
    for e in entries:
        if e["kind"] == "generated":
            assert round(e["pts100ns"] * 90 / 1e7) == 3 * m12.pair_end(e) - 3 + e["subframe"], e
    scored = [a for a in arms if a not in ("donor", "pass")]
    rows = {a: {s: [] for s in names} for a in scored}
    changed = {a: {s: [0.0, 0.0, 0] for s in names} for a in scored}
    crops = scratch / "crops" / Path(output).stem
    crops.mkdir(parents=True, exist_ok=True)
    for i, entry in enumerate(entries):
        if entry["kind"] != "generated":
            continue
        n = m12.pair_end(entry)
        scene, local = names[n // PER_SCENE], n % PER_SCENE
        index = round(entry["pts100ns"] * 90 / 1e7)
        if local == 0 or index >= total * 3 - 2:  # pairs spanning a scene cut are not scored
            continue
        gt, previous_gt = m12.luma(ref[index]), m12.luma(ref[index - 1])
        baseline = m12.luma(base[i])
        base_error = np.abs(baseline - gt)
        pictures = {}
        for arm in scored:
            frames = out[arm][0]
            picture = m12.luma(frames[i])
            previous = m12.luma(frames[i - 1])
            error = np.abs(picture - gt)
            pictures[arm] = frames[i]
            rows[arm][scene].append({"pair": local, "mae": float(error.mean()), "bad": float((error > 40).mean()),
                                     "stepError": float(np.abs((picture - previous) - (gt - previous_gt)).mean())})
            mask = np.abs(picture - baseline) > 24
            total_row = changed[arm][scene]
            total_row[0] += float(base_error[mask].sum())
            total_row[1] += float(error[mask].sum())
            total_row[2] += int(mask.sum())
        if local == PER_SCENE - 2 and entry["subframe"] == 1:
            cx, cy = {"occlusion": (660, 400), "hud-text": (480, 400), "layers": (900, 400)}.get(scene, (900, 400))
            m12.sheet(crops / f"synth_{scene}.png",
                      [p[cy:cy + 240, cx:cx + 320] for p in
                       [ref[index], base[i], *(pictures[a] for a in scored if a != "off")]], 2)

    def mean(values, key):
        return round(float(np.mean([v[key] for v in values])), 4)

    summary = {"units": "10-bit luma code values; bad = share off by more than 40; reference = same bench without "
                        "FG on the analytic 90 fps picture",
               "cropColumns": ["reference", "off", *(a for a in scored if a != "off")],
               "scenes": {}, "outputs": {a: {"real": sum(e["kind"] == "real" for e in v[1]),
                                             "generated": sum(e["kind"] == "generated" for e in v[1])}
                                         for a, v in out.items()},
               "digests": {a: digest(v[1]) for a, v in out.items()},
               "holdOutputs": sum(e["kind"] not in ("real", "generated") for e in entries)}
    summary["offEqualsDonor"] = summary["digests"]["off"] == summary["digests"]["donor"]
    for scene in names:
        level = {}
        for arm in scored:
            level[arm] = {k: mean(rows[arm][scene], k) for k in ("mae", "bad", "stepError")}
            level[arm]["maeByPair"] = [round(float(np.mean([v["mae"] for v in rows[arm][scene] if v["pair"] == p])), 2)
                                       for p in sorted({v["pair"] for v in rows[arm][scene]})]
            b, a, count = changed[arm][scene]
            if count:
                level[arm]["whereItDiffers"] = {"pixels": count, "offMae": round(b / count, 2),
                                                "armMae": round(a / count, 2)}
        summary["scenes"][scene] = level
    for frames, _ in out.values():
        frames.close()
    for arm in arms:
        m12.drop_raw(work / arm)

    # vectors: the model's own offsets, then what each arm chose
    summary["vectors"] = {s: {} for s in names}
    for arm in dumps:
        kind = "model" if arm == "dump-model" else "chosen"
        dump_entries = run(scratch, arm, source, work / arm, FG, 1, total - 1, holds_expected=True)
        frames = m12.Frames(work / arm, dump_entries)
        per = {s: [] for s in names}
        for i, e in enumerate(dump_entries):
            if e["kind"] != "generated":
                continue
            n = m12.pair_end(e)
            scene, local = names[n // PER_SCENE], n % PER_SCENE
            index = round(e["pts100ns"] * 90 / 1e7)
            if local == 0 or index >= total * 3 - 2:
                continue
            gt = m12.luma(ref[index])
            textured = (np.abs(gt - np.roll(gt, 3, 1)) + np.abs(gt - np.roll(gt, 3, 0))) > 30
            textured[:64] = textured[-64:] = False
            textured[:, :64] = textured[:, -64:] = False
            per[scene].append((local, vector_stats(frames[i], kind, SCENES[scene][1](local - 1), textured,
                                                   e["subframe"] / 3)))
        frames.close()
        m12.drop_raw(work / arm)
        for scene, values in per.items():
            keys = values[0][1].keys()
            summary["vectors"][scene][arm] = {k: round(float(np.mean([v[k] for _, v in values])), 3) for k in keys}
            summary["vectors"][scene][arm]["within2pxByPair"] = [
                round(float(np.mean([v["within2px"] for p, v in values if p == q])), 3)
                for q in sorted({p for p, _ in values})]
    ref.close()
    m12.drop_raw(work / "reference")

    # a detected dark-to-bright cut: history must be dropped and no blend of the two shots emitted
    cut = scratch / "synth" / "cut30.mkv"
    if not cut.is_file():
        m12.write_video(cut, (m12.noise(21, 16, 80, 200) if n < 4 else m12.noise(22, 48, 500, 800)
                              for n in range(8)), W, H, 30)
    summary["detectedCut"] = {}
    for arm in cut_arms:
        cut_entries = run(scratch, arm, cut, work / "cut" / arm, FG, 1, 7, holds_expected=True)
        summary["detectedCut"][arm] = {
            "generatedAcrossCut": sum(e["kind"] == "generated" and m12.pair_end(e) == 4 for e in cut_entries),
            "generatedElsewhere": sum(e["kind"] == "generated" and m12.pair_end(e) != 4 for e in cut_entries)}
        m12.drop_raw(work / "cut" / arm)
    (scratch / output).write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


# ---------------------------------------------------------------------------- real excerpts

def withheld(scratch: Path, source: Path, name: str, work: Path, crops: Path) -> dict:
    """Every 4th picture in, 2x, compared with the picture left out (motion per pair is twice the live case)."""
    content = m12.decimated(scratch, source, name, 4)
    truth = run(scratch, "donor", source, work / "truth", [], m12.LEAD, 60)
    ref = m12.Frames(work / "truth", truth)
    by_time = {round(e["pts100ns"] / 1e5): i for i, e in enumerate(truth)}
    result, baseline, pictures = {}, None, {}
    for arm in ("off", "pass") + CANDIDATES:  # "pass": research shader, no estimation (rounding reference)
        entries = run(scratch, arm, content, work / arm, ["--fg", "vfg-med", "--fg-mult", "2"], 30, 15,
                      holds_expected=True)
        frames = m12.Frames(work / arm, entries)
        errors, bad, moved, worse, kept = [], [], [0.0, 0.0, 0], [], []
        for i, e in enumerate(entries):
            if e["kind"] != "generated":
                continue
            slot = round(e["pts100ns"] / 1e5)
            j = next((by_time[s] for s in (slot, slot - 1, slot + 1) if s in by_time), None)
            if j is None:
                continue
            gt, picture = m12.luma(ref[j]), m12.luma(frames[i])
            error = np.abs(picture - gt)
            errors.append(float(error.mean()))
            bad.append(float((error > 40).mean()))
            kept.append((e["pts100ns"], i, j, picture, error))
        if arm == "off":
            baseline = {pts: (picture, error) for pts, _, _, picture, error in kept}
        else:
            for pts, i, j, picture, error in kept:
                mask = np.abs(picture - baseline[pts][0]) > 24
                moved[0] += float(baseline[pts][1][mask].sum())
                moved[1] += float(error[mask].sum())
                moved[2] += int(mask.sum())
                worse.append(float(error.mean() - baseline[pts][1].mean()))
        result[arm] = {"mae": round(float(np.mean(errors)), 3), "bad": round(float(np.mean(bad)), 5),
                       "scored": len(errors)}
        if arm != "off":
            result[arm]["whereItDiffers"] = None if not moved[2] else {
                "pixels": moved[2], "offMae": round(moved[0] / moved[2], 2), "armMae": round(moved[1] / moved[2], 2)}
            result[arm]["picturesBetterWorse"] = [sum(w < -0.01 for w in worse), sum(w > 0.01 for w in worse)]
        pictures[arm] = {pts: (frames[i], j, i) for pts, i, j, _, _ in kept}
        frames.close()
        m12.drop_raw(work / arm)
    # the output where "both" departs most from the baseline: reference | off | multi | prior | both
    pts, diff = max(((p, np.abs(m12.luma(pictures["both"][p][0]) - m12.luma(pictures["off"][p][0])))
                     for p in pictures["off"]), key=lambda item: item[1].mean())
    result["cropAt"] = None
    x, y = m12.window(diff, 320, 240)
    result["cropAt"] = [x, y]
    row = [ref[pictures["off"][pts][1]]] + [pictures[a][pts][0] for a in ("off",) + CANDIDATES]
    # columns: reference | off | multi | prior | both | multi-strict | both-strict
    m12.sheet(crops / f"real_{name}.png", [m12.crop(p, (x, y), 320, 240) for p in row], 2)
    ref.close()
    m12.drop_raw(work / "truth")
    return result


def live(scratch: Path, source: Path, name: str, work: Path) -> dict:
    """30 -> 90 at Medium 3x with the M11 spatial config: cadence and what each arm changes (no reference)."""
    content = m12.decimated(scratch, source, name, 2)
    args = [*m12.nis_args(25), *m12.SPATIAL, *FG]
    out = {}
    for arm in LIVE:
        entries = run(scratch, arm, content, work / arm, args, 45, 45, holds_expected=True)
        out[arm] = (m12.Frames(work / arm, entries), entries)
    base, entries = out["off"]
    result = {"outputs": len(entries), "generated": sum(e["kind"] == "generated" for e in entries), "arms": {}}
    for arm, (frames, arm_entries) in out.items():
        assert [(e["pts100ns"], e["kind"]) for e in arm_entries] == [(e["pts100ns"], e["kind"]) for e in entries]
        steps, changes, real_equal = [], [], True
        for i in range(1, len(entries)):
            picture = m12.luma(frames[i])
            steps.append(float(np.abs(picture - m12.luma(frames[i - 1])).mean()))
            if entries[i]["kind"] == "generated":
                changes.append(float((np.abs(picture - m12.luma(base[i])) > 24).mean()))
            else:
                real_equal = real_equal and arm_entries[i]["sha256"] == entries[i]["sha256"]
        result["arms"][arm] = {"meanStep": round(float(np.mean(steps)), 3),
                               "stalled": int(sum(s < 0.25 for s in steps)),
                               "generatedPixelsChanged": round(float(np.mean(changes)), 5),
                               "realPicturesIdentical": real_equal}
    if m12.wants_clip(scratch, name):
        m12.clip(work.parent / f"clip_{name}_off_vs_multi-strict", out["off"], out["multi-strict"], "90000/1001")
    for arm, (frames, _) in out.items():
        frames.close()
        m12.drop_raw(work / arm)
    return result


def real(scratch: Path, source: Path, name: str, skip_live: bool):
    out_dir = scratch / "real" / name
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"input": str(source), "inputSha256": sha(source),
               "withheld": withheld(scratch, source, name, out_dir / "withheld", out_dir)}
    if not skip_live:
        summary["live"] = live(scratch, source, name, out_dir / "live")
    (scratch / f"real_{name}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("build", "synth", "real"))
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--donor", type=Path)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--name")
    parser.add_argument("--skip-live", action="store_true")
    parser.add_argument("--arms", nargs="+", help="synth: only these arms")
    parser.add_argument("--dumps", nargs="*", help="synth: only these vector dumps")
    parser.add_argument("--output", default="synth.json")
    options = parser.parse_args()
    scratch = options.scratch.resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    if options.command == "build":
        build(scratch, options.donor.resolve(), options.exe.resolve())
    elif options.command == "synth":
        synth(scratch, options.arms or SYNTH_ARMS, SYNTH_DUMPS if options.dumps is None else options.dumps,
              options.output, [a for a in options.arms or SYNTH_ARMS if a not in ("donor", "pass", "wrong-prior")])
    else:
        real(scratch, options.input.resolve(), options.name, options.skip_live)


if __name__ == "__main__":
    main()
