#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Offline, quality-first A/B evaluation of Veyra's enhancement stages on local, user-selected clips.

  intake           list and check inputs (provenance, colour, cadence); corrupt files are rejected
  stage-runtime    copy the AMD VFG / FSR runtime files next to a locally built bench
  run              replay every matrix condition over short segments and build the review outputs
  convert-capture  wrap an opt-in Remote Play recording into a playable file

The frames come from veyra_amd_offline_bench: the production decode and enhancement graph, offline. That is
neither the live scheduler nor a physical display, and no output here measures either of them."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

import numpy as np

import eval_media as media
import eval_review as review

HERE = Path(__file__).resolve().parent
BENCH_NAME = "veyra_amd_offline_bench.exe"
# Content-aware descale probes every 30 frames and acts only after 3 equal verdicts.
DESCALE_WARMUP_FRAMES = 120


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1), encoding="utf-8")


def public(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


# -------------------------------------------------------------------------------------------- matrix

def load_matrix(path: Path, groups: list, only: list | None) -> tuple:
    matrix = json.loads(Path(path).read_text(encoding="utf-8"))
    if matrix.get("schemaVersion") != "VeyraEvalMatrix/1":
        raise media.MediaError("not a VeyraEvalMatrix/1 file")
    identifiers = [c["id"] for c in matrix["conditions"]]
    if len(set(identifiers)) != len(identifiers):
        raise media.MediaError("duplicate condition id in the matrix")
    for c in matrix["conditions"]:
        if not c["id"].replace("-", "").replace("_", "").isalnum():
            raise media.MediaError(f"condition id {c['id']!r} is not a plain name")
        # The harness owns the files and the window a run uses; a matrix only selects stages.
        reserved = {"--input", "--json-out", "--log-file", "--dump-seq", "--dump-real", "--dump-gen",
                    "--start-seconds", "--warmup-frames", "--measure-frames", "--dump-max-bytes"}
        bad = reserved & set(c.get("args", []) + c.get("hdrArgs", []))
        if bad:
            raise media.MediaError(f"condition {c['id']} may not set {sorted(bad)}")
        if c.get("sourceStep", 1) not in (1, 2, 3, 4):
            raise media.MediaError(f"condition {c['id']}: sourceStep must be 1 to 4")
    unknown = set(only or []) - set(identifiers)
    if unknown:
        raise media.MediaError(f"unknown condition id: {sorted(unknown)}")
    chosen = [c for c in matrix["conditions"] if (c["id"] in only if only else c["group"] in groups)]
    if not only and not any(c["id"] == matrix["baseline"] for c in chosen):
        chosen.insert(0, next(c for c in matrix["conditions"] if c["id"] == matrix["baseline"]))
    return matrix, chosen


def multiplier_of(args: list) -> int:
    if "--fg" not in args or args[args.index("--fg") + 1] == "off":
        return 1
    return int(args[args.index("--fg-mult") + 1]) if "--fg-mult" in args else 2


# --------------------------------------------------------------------------------------------- bench

def bench_provenance(bench: Path) -> dict:
    out = {"path": str(bench), "sha256": media.sha256_file(bench), "sourceDir": None, "sourceCommit": None,
           "sourceDirty": None}
    cache = bench.parent / "CMakeCache.txt"
    if cache.is_file():
        for line in cache.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("CMAKE_HOME_DIRECTORY:"):
                out["sourceDir"] = line.split("=", 1)[1]
    if out["sourceDir"]:
        head = media.run(["git", "-C", out["sourceDir"], "rev-parse", "HEAD"])
        if head.returncode == 0:
            out["sourceCommit"] = head.stdout.decode().strip()
            status = media.run(["git", "-C", out["sourceDir"], "status", "--porcelain", "--untracked-files=no"])
            out["sourceDirty"] = bool(status.stdout.strip())
    out["runtimeFiles"] = [
        {"path": str(f.relative_to(bench.parent)).replace("\\", "/"), "sha256": media.sha256_file(f)}
        for root in ("runtime/amd-vfg", "runtime_local/amd/fidelityfx")
        for f in sorted((bench.parent / root).glob("*.dll"))]
    return out


def running_veyra() -> list:
    if os.name != "nt":
        return []
    result = media.run(["tasklist", "/fo", "csv", "/nh"])
    names = [line.split('","')[0].strip('"') for line in result.stdout.decode(errors="replace").splitlines()]
    return sorted({n for n in names if n.lower().startswith("veyra") and n.lower() != BENCH_NAME})


def run_bench(bench: Path, source: Path, work: Path, args: list, start: float, warmup: int, frames: int,
              dump_bytes: int, label: str) -> dict:
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    temp = work / "tmp"
    temp.mkdir()
    command = [str(bench), "--bench", "--input", str(source), "--start-seconds", f"{start:.6f}",
               "--warmup-frames", str(warmup), "--measure-frames", str(frames), "--live-graph",
               "--dump-seq", str(work), "--dump-max-bytes", str(dump_bytes), "--json-out", str(work / "run.json"),
               "--log-file", str(work / "bench.log"), "--label", label, *args]
    began = time.monotonic()
    with open(work / "bench.stdout.txt", "wb") as out:
        try:
            code = subprocess.run(command, cwd=bench.parent, stdout=out, stderr=subprocess.STDOUT, timeout=900,
                                  env={**os.environ, "TEMP": str(temp), "TMP": str(temp)}).returncode
        except subprocess.TimeoutExpired:
            code = -1
    shutil.rmtree(temp, ignore_errors=True)
    report = None
    if (work / "run.json").is_file():
        try:
            report = json.loads((work / "run.json").read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            report = None
    return {"exitCode": code, "report": report, "command": command, "wallSeconds": time.monotonic() - began}


def ingest(work: Path, fps: Fraction, multiplier: int, hdr: bool, keep_raw: bool) -> dict:
    """frames.raw + frames.jsonl to a verified lossless store. Returns the frame manifest."""
    lines = (work / "frames.jsonl").read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in lines]
    with_data = [e for e in entries if e["data"]]
    if not with_data:
        raise media.MediaError("the bench produced no frame")
    width, height, texel = with_data[0]["width"], with_data[0]["height"], with_data[0]["format"]
    if (texel == "R10G10B10A2_UNORM") != hdr:
        raise media.MediaError(f"output format {texel} does not match an {'HDR' if hdr else 'SDR'} input")
    maxval = 1023 if hdr else 255
    store = work / "frames.mkv"
    writer = media.LosslessWriter(store, width, height, maxval, fps * multiplier, hdr)
    with open(work / "frames.raw", "rb") as raw:
        for index, entry in enumerate(with_data):
            if (entry["width"], entry["height"], entry["format"]) != (width, height, texel):
                raise media.MediaError("output size or format changed inside one run")
            raw.seek(entry["offset"])
            frame = media.decode_dumped(raw.read(entry["bytes"]), entry)
            entry["rgbSha256"] = media.frame_digest(frame)
            entry["storeIndex"] = index
            writer.write(frame)
    writer.close()
    reader = media.LosslessReader(store, width, height, maxval)
    try:
        for entry in with_data:
            if media.frame_digest(reader.frame(entry["storeIndex"])) != entry["rgbSha256"]:
                raise media.MediaError("lossless store does not reproduce the bench output")
    finally:
        reader.close()
    if not keep_raw:
        (work / "frames.raw").unlink()
    return {"width": width, "height": height, "maxval": maxval, "format": texel, "frames": entries}


def check_run(condition: dict, args: list, report: dict, frames: list, expected_real: int, multiplier: int,
              hdr: bool) -> tuple:
    """(status, problems): the bench must have run what the condition asked for."""
    problems = []
    config, content = report["config"], report["contentAware"]
    if "--sr" in args and not config["srEnabled"]:
        problems.append("SR was requested and is off")
    if "--compression-restore-strength" in args and not content["compressionRestoreEnabled"]:
        problems.append("compression restore was requested and is off")
    if "--hdr-detail-restore-strength" in args and not content["hdrDetailRestoreEnabled"]:
        problems.append("HDR detail restore was requested and is off")
    if "--content-aware-descale" in args and not content["descaleEnabled"]:
        problems.append("content-aware descale was requested and is off")
    if "--fg" in args and not config["fgEnabled"]:
        problems.append("frame generation was requested and is off")
    if config["hdrOutput"] != hdr:
        problems.append("output colour path does not match the input")
    real = sum(1 for f in frames if f["kind"] == "real")
    generated = sum(1 for f in frames if f["kind"] == "generated")
    if real != expected_real:
        problems.append(f"expected {expected_real} decoded frames, got {real}")
    if multiplier > 1 and not (multiplier - 1) * (real - 1) <= generated <= (multiplier - 1) * real:
        problems.append(f"expected about {(multiplier - 1) * real} generated frames, got {generated}")
    order = [f["pts100ns"] for f in frames]
    if order != sorted(order) or len(set(order)) != len(order):
        problems.append("output timestamps are not strictly increasing")
    required = condition.get("requireProvider")
    if required and required[1] not in str(config.get(required[0], "")):
        return "provider-mismatch", [f"{required[0]} is {config.get(required[0])!r}, wanted {required[1]}"]
    return ("failed" if problems else "ok"), problems


def run_condition(bench: Path, source: Path, segment_dir: Path, condition: dict, hdr: bool, fps: Fraction,
                  window: dict, keep_raw: bool, work_name: str | None = None) -> dict:
    record = {"id": condition["id"], "label": condition["label"]}
    if condition.get("hdrOnly") and not hdr:
        return {**record, "status": "skipped", "problems": ["HDR-only stage on SDR input"]}
    args = list(condition.get("args", [])) + (list(condition.get("hdrArgs", [])) if hdr else [])
    multiplier = multiplier_of(args)
    record.update(args=args, multiplier=multiplier)
    work = segment_dir / (work_name or condition["id"])
    outputs = window["frames"] * multiplier
    dump_bytes = int((outputs + multiplier) * 3840 * 2160 * 4)
    result = run_bench(bench, source, work, args, window["startSeconds"], window["warmup"], window["frames"],
                       dump_bytes, condition["id"])
    record.update(exitCode=result["exitCode"], wallSeconds=round(result["wallSeconds"], 2),
                  command=result["command"])
    report = result["report"]
    if result["exitCode"] != 0 or not report:
        tail = (work / "bench.stdout.txt").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-4:]
        status = "refused" if result["exitCode"] == 5 else "failed"
        return {**record, "status": status, "problems": tail or ["bench produced no report"]}
    try:
        manifest = ingest(work, fps, multiplier, hdr, keep_raw)
    except media.MediaError as error:
        return {**record, "status": "failed", "problems": [str(error)]}
    status, problems = check_run(condition, args, report, manifest["frames"], window["frames"], multiplier, hdr)
    record.update(manifest, store=f"{work.name}/frames.mkv", status=status, problems=problems)
    record["bench"] = {"config": report["config"], "contentAware": report["contentAware"],
                       "adapter": report["adapter"], "verification": report["verification"],
                       # Context only: taken while frames were being read back, so no throughput figure.
                       "gpuGraphSpanMsMedian": report["gpuTimeMs"]["graphSpan"]["median"],
                       "gpuFgBatchMsMedian": report["gpuTimeMs"]["fgBatch"]["median"]}
    return record


def run_arm(bench: Path, entry: dict, stamps: list, segment_dir: Path, condition: dict, window: dict,
            keep_raw: bool, work_name: str | None = None) -> dict:
    """One condition of one segment. With "sourceStep": n the graph is given every n-th source picture of the
    window (what 60->30 sampling keeps), and its output is put back on the source clip's timeline and picture
    numbers, so it compares slot by slot with the full-rate arms."""
    fps, step = Fraction(*entry["fps"]), condition.get("sourceStep", 1)
    if step == 1:
        return run_condition(bench, Path(entry["path"]), segment_dir, condition, entry["hdr"], fps, window, keep_raw,
                             work_name)
    first, lead = window["firstFrame"], window["warmup"] // step
    name = work_name or condition["id"]
    excerpt = segment_dir / f"{name}_input.mkv"
    try:
        decimate(Path(entry["path"]), entry, first - lead * step, first + window["frames"], step, excerpt)
    except media.MediaError as error:
        return {"id": condition["id"], "label": condition["label"], "status": "failed", "problems": [str(error)]}
    sampled = {"startSeconds": 0.0, "warmup": lead, "frames": (window["frames"] + step - 1) // step}
    record = run_condition(bench, excerpt, segment_dir, condition, entry["hdr"], fps / step, sampled, keep_raw,
                           work_name)
    if record["status"] != "ok":
        return record
    zero = next((f for f in record["frames"] if f["kind"] == "real" and f["sourceIndex"] == 0), None)
    if not zero:
        return {**record, "status": "failed", "problems": ["no decoded frame for the first measured picture"]}
    offset = int(round(stamps[first] * 1e7)) - zero["pts100ns"]
    for f in record["frames"]:
        f["pts100ns"] += offset
        f["sourceIndex"] *= step
    record.update(sourceStep=step, multiplier=record["multiplier"] / step)
    return record


# ---------------------------------------------------------------------------------- checks / metrics

def compare_real(a: dict, b: dict) -> dict:
    """How many decoded-frame outputs are byte-identical between two runs of the same window."""
    da = {f["sourceIndex"]: f["rgbSha256"] for f in a["frames"] if f["kind"] == "real" and f["data"]}
    db = {f["sourceIndex"]: f["rgbSha256"] for f in b["frames"] if f["kind"] == "real" and f["data"]}
    shared = sorted(set(da) & set(db))
    return {"compared": len(shared), "identical": sum(da[i] == db[i] for i in shared)}


def descale_finding(record: dict) -> str:
    """What content-aware descale actually decided; without a verdict an identical picture proves nothing."""
    state = record["bench"]["contentAware"]
    if not state["descaleSettled"]:
        return (f"{record['id']}: descale reached NO VERDICT in this window, so this pair says nothing about descale "
                "(it needs a longer warm-up: pick a later segment)")
    if not state["descaleHeight"]:
        return f"{record['id']}: descale judged the picture not upscaled and left it alone"
    return f"{record['id']}: descale re-rendered from {state['descaleWidth']}x{state['descaleHeight']}"


def cross_checks(records: list, chosen: list) -> tuple:
    by_id = {r["id"]: r for r in records if r["status"] == "ok"}
    findings, failures = [], []
    for c in chosen:
        record = by_id.get(c["id"])
        if not record:
            continue
        if c.get("descale"):
            findings.append(descale_finding(record))
        twin = by_id.get(c.get("offTwin", ""))
        if twin:
            result = compare_real(record, twin)
            record["versusOff"] = {"twin": twin["id"], **result}
            if result["compared"] and result["identical"] == result["compared"]:
                findings.append(f"{c['id']}: NO EFFECT, every output frame is identical to {twin['id']}")
        source = by_id.get(c.get("realFramesMatch", ""))
        if source:
            result = compare_real(record, source)
            record["realFramesVersus"] = {"reference": source["id"], **result}
            if result["identical"] != result["compared"]:
                failures.append(f"{c['id']}: only {result['identical']}/{result['compared']} decoded frames match "
                                f"{source['id']}; frame generation must not change them")
    return findings, failures


def descriptive_metrics(record: dict, segment_dir: Path, out: tuple, rois: dict) -> dict:
    """No reference exists here, so none of these says which picture is better."""
    stream = review.Stream(record, segment_dir)
    reader = stream.reader()
    detail, change, second, moved = [], [], [], []
    previous, before, coarse = None, None, None
    hdr = stream.maxval > 255
    try:
        for entry in stream.entries:
            frame = reader.frame(entry["storeIndex"])
            whole = media.luma(frame[::4, ::4], stream.maxval, hdr)
            if coarse is not None:
                moved.append(float(np.abs(whole - coarse).mean()))
            coarse = whole
            y = np.stack([media.luma(media.present(frame, *out, stream.maxval, roi), stream.maxval, hdr)
                          for roi in rois.values()])
            detail.append(statistics.fmean(media.detail_energy(tile) for tile in y))
            if previous is not None:
                change.append(float(np.abs(y - previous).mean()))
            if before is not None:
                second.append(float(np.abs(y - 2 * previous + before).mean()))
            before, previous = previous, y
    finally:
        reader.close()
    mean = lambda v: round(statistics.fmean(v), 6) if v else None
    return {"edgeEnergy": mean(detail), "frameToFrameChange": mean(change), "secondDifference": mean(second),
            "stallShare": media.stall_share(moved)}


# ------------------------------------------------------------------------------------------- holdout

def decimate(source: Path, entry: dict, first: int, last: int, step: int, target: Path):
    """Every step-th source picture in [first, last), stored losslessly with the source's colour tags."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source), "-map", "0:v:0", "-an", "-vf",
           f"select='between(n\\,{first}\\,{last - 1})*not(mod(n-{first}\\,{step}))',setpts=N*{step}*"
           f"{entry['fps'][1]}/{entry['fps'][0]}/TB",
           "-fps_mode", "passthrough", "-c:v", "ffv1", "-level", "3", "-g", "1", "-pix_fmt", entry["pixFmt"]]
    for flag, key in (("-color_primaries", "colorPrimaries"), ("-color_trc", "colorTransfer"),
                      ("-colorspace", "colorMatrix"), ("-color_range", "colorRange"),
                      ("-chroma_sample_location", "chromaLocation")):
        if entry[key] not in ("unknown", "unspecified"):
            cmd += [flag, entry[key]]
    result = media.run(cmd + [str(target)])
    if result.returncode:
        raise media.MediaError("holdout transcode failed: " + result.stderr.decode(errors="replace")[:300])


def holdout(bench: Path, entry: dict, segment_dir: Path, window: dict, keep_raw: bool, clip_cuts: list) -> dict:
    """Interpolation against frames the interpolator never saw. The reference is this clip's own decoded
    frames through the same colour path: real captured pictures, but of a lossy recording."""
    step, fps = 3, Fraction(*entry["fps"])
    first = window["firstFrame"]
    lead = min(window["warmup"] // step, first // step)
    usable = (window["frames"] - 1) // step + 1
    if usable < 3:
        return {"status": "skipped", "reason": "segment too short"}
    folder = segment_dir / "holdout"
    folder.mkdir(exist_ok=True)
    source = folder / "decimated.mkv"
    hdr = entry["hdr"]
    decimate(Path(entry["path"]), entry, first - lead * step, first + window["frames"], step, source)

    plain = {"id": "reference", "label": "full rate, no FG", "args": []}
    reference = run_condition(bench, Path(entry["path"]), folder, plain, hdr, fps, window, keep_raw)
    if reference["status"] != "ok":
        return {"status": "failed", "reason": f"reference run: {reference['problems']}"}
    # The excerpt already begins at the warm-up picture: the bench warms up from its start, without a seek.
    dec_window = {"startSeconds": 0.0, "warmup": lead, "frames": usable}
    runs = []
    for quality in ("med", "high"):
        condition = {"id": f"vfg-{quality}", "label": f"VFG {quality} 3x",
                     "args": ["--fg", f"vfg-{quality}", "--fg-mult", "3"]}
        runs.append(run_condition(bench, source, folder, condition, hdr, fps / step, dec_window, keep_raw))
    bad = [f"{r['id']}: {r['problems']}" for r in runs if r["status"] != "ok"]
    if bad:
        return {"status": "failed", "reason": "; ".join(bad)}

    ref_entries = {f["sourceIndex"]: f for f in reference["frames"] if f["kind"] == "real" and f["data"]}
    ref_reader = media.LosslessReader(folder / reference["store"], reference["width"], reference["height"],
                                      reference["maxval"])
    try:
        ref = {i: ref_reader.frame(ref_entries[i]["storeIndex"]).copy() for i in sorted(ref_entries)}
    finally:
        ref_reader.close()
    maxval = reference["maxval"]
    luma = {i: media.luma(f, maxval, hdr) for i, f in ref.items()}
    # The same cuts the segment picker found, numbered from the window's first measured picture.
    cuts = {c - first for c in clip_cuts if first < c < first + window["frames"]}

    result = {"status": "ok", "step": step, "cutsExcluded": sorted(cuts), "conditions": {}}
    period = 1e7 / float(fps)
    for record in runs:
        zero = next(f for f in record["frames"] if f["kind"] == "real" and f["sourceIndex"] == 0)["pts100ns"]
        reader = media.LosslessReader(folder / record["store"], record["width"], record["height"], maxval)
        scores = {"generated": [], "repeatPrevious": [], "linearBlend": []}
        similarity = {k: [] for k in scores}
        identical = checked = missing = 0
        try:
            for f in record["frames"]:
                position = int(round((f["pts100ns"] - zero) / period))
                if not f["data"]:
                    missing += f["kind"] == "generated"
                    continue
                if f["kind"] == "real":
                    if position in ref:
                        checked += 1
                        identical += media.frame_digest(reader.frame(f["storeIndex"])) == ref_entries[position]["rgbSha256"]
                    continue
                a = position - position % step
                b = a + step
                if position not in ref or a not in ref or b not in ref or cuts & set(range(a + 1, b + 1)):
                    continue
                t = (position - a) / step
                candidates = {"generated": reader.frame(f["storeIndex"]), "repeatPrevious": ref[a],
                              "linearBlend": np.rint(ref[a] * (1.0 - t) + ref[b] * t).astype(np.uint16)}
                for name, picture in candidates.items():
                    scores[name].append(media.psnr(picture, ref[position], maxval))
                    similarity[name].append(media.ssim(media.luma(picture, maxval, hdr), luma[position]))
        finally:
            reader.close()
        if identical != checked or not checked:
            return {"status": "failed", "reason": f"{record['id']}: {identical}/{checked} decoded frames match the "
                    "reference, so the frame mapping or colour path differs"}
        if not scores["generated"]:
            return {"status": "failed", "reason": f"{record['id']}: no generated frame could be compared"}
        summary = {name: {"psnrMean": round(statistics.fmean(v), 3), "psnrWorst": round(min(v), 3),
                          "ssimMean": round(statistics.fmean(similarity[name]), 5)} for name, v in scores.items()}
        result["conditions"][record["id"]] = {"compared": len(scores["generated"]), "mappingFramesIdentical": checked,
                                              "generatedMissing": missing, **summary}
    return result


# ------------------------------------------------------------------------------------------ commands

def command_intake(a) -> int:
    files = media.expand_inputs(a.inputs, a.recursive, a.match)
    result = media.catalog(files, a.origin, a.sort, a.reverse, a.hdr, a.min_seconds, a.limit)
    for e in result["inputs"]:
        print(f"OK   {e['name']}: {e['codec']} {e['width']}x{e['height']} {e['fps'][0] / e['fps'][1]:.3f} fps "
              f"{'HDR' if e['hdr'] else 'SDR'} {e['pixFmt']} {e['durationSeconds']:.1f}s [{e['origin']}]")
        for w in e["warnings"]:
            print(f"     warning: {w}")
    for r in result["rejected"]:
        print(f"FAIL {r['path']}: {r['reason']}")
    if a.out:
        write_json(Path(a.out), result)
        print(f"catalog: {a.out}")
    return 0 if result["inputs"] and not result["rejected"] else 1


def command_stage_runtime(a) -> int:
    bench_dir, donor = Path(a.bench_dir).resolve(), Path(a.donor).resolve()
    if not (bench_dir / BENCH_NAME).is_file():
        print(f"{bench_dir} holds no {BENCH_NAME}", file=sys.stderr)
        return 2
    if bench_dir == donor or donor in bench_dir.parents or bench_dir in donor.parents:
        print("the donor and the bench directory must be separate trees", file=sys.stderr)
        return 2
    copied = 0
    for relative in ("runtime/amd-vfg", "runtime_local/amd/fidelityfx"):
        source = donor / relative
        if not source.is_dir():
            print(f"missing in donor: {relative}")
            continue
        target = bench_dir / relative
        target.mkdir(parents=True, exist_ok=True)
        for f in sorted(source.iterdir()):
            if f.is_file():
                shutil.copyfile(f, target / f.name)
                copied += 1
                print(f"copied {relative}/{f.name} sha256={media.sha256_file(target / f.name)[:16]}")
    return 0 if copied else 1


def content_rate_copy(entry: dict, step: int, target: Path) -> dict:
    """The input at its content rate: every step-th picture, decoded and stored losslessly."""
    target.parent.mkdir(parents=True, exist_ok=True)
    decimate(Path(entry["path"]), entry, 0, entry["frames"], step, target)
    copy = media.probe(target, entry["origin"])
    copy["name"] = entry["name"]
    # The intermediate container does not always repeat every tag; the source's description stands.
    for key in ("colorPrimaries", "colorTransfer", "colorMatrix", "colorRange", "chromaLocation", "hdr"):
        copy[key] = entry[key]
    return copy


def segment_windows(a, entry: dict, stamps: list, features: dict | None, min_warmup: int = 0) -> list:
    fps = Fraction(*entry["fps"])
    length = max(4, int(round(a.seconds * float(fps))))
    total = entry["frames"]
    if a.segments:
        picked = []
        for item in a.segments:
            at, _, label = item.partition(":")
            start = min(max(0, int(round(float(at) * float(fps)))), max(0, total - 4))
            picked.append({"label": label or f"at{float(at):g}s", "start": start, "frames": min(length, total - start)})
    else:
        picked = media.pick_segments(features, length, a.max_segments)
    for s in picked:
        first = s["start"]
        warmup = min(first, max(min_warmup, int(round(a.warmup_seconds * float(fps)))))
        start = first - warmup
        # The bench drops pictures whose PTS is below --start-seconds; ask half a picture early.
        s.update(firstFrame=first, warmup=warmup,
                 startSeconds=max(0.0, stamps[start] - 0.5 / float(fps)) if start else 0.0)
    return picked


def frame_stamps(path: Path) -> list:
    result = media.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                        "-of", "csv=p=0", path])
    values = [t.strip().strip(",") for t in result.stdout.decode(errors="replace").splitlines()]
    return sorted(float(v) for v in values if v and v != "N/A")


def check_window(record: dict, window: dict, stamps: list, fps: Fraction) -> list:
    """The first measured output must be the source picture the segment names."""
    first = next((f for f in record["frames"] if f["kind"] == "real" and f["sourceIndex"] == 0), None)
    if not first:
        return ["no decoded frame for the first measured picture"]
    seconds = first["pts100ns"] / 1e7
    wanted = stamps[window["firstFrame"]]
    half = 0.5 / float(fps)
    if min(abs(seconds - wanted), abs(seconds - (wanted - stamps[0]))) > half:
        return [f"first measured picture is at {seconds:.4f}s, the segment starts at {wanted:.4f}s"]
    return []


def report_markdown(results: dict) -> str:
    bench = results["bench"]
    lines = ["# Veyra visual evaluation", "",
             "Offline replay of local clips through the production enhancement graph. Not the live scheduler, not a",
             "physical display. No visual winner is stated: judge the clips and fill in `blind/scorecard.csv` before",
             "opening `blind_key.json`.", "",
             f"Bench source commit: `{bench['sourceCommit']}`{' (local changes)' if bench['sourceDirty'] else ''}", ""]
    if results.get("stopped"):
        lines += [f"**{results['stopped']}**", ""]
    for item in results["inputs"]:
        e = item["input"]
        lines += [f"## {e['name']}", ""] + [f"{n}\n" for n in item.get("notes", [])] + [
                  f"{e['codec']} {e['width']}x{e['height']}, {e['fps'][0] / e['fps'][1]:.3f} fps, "
                  f"{'HDR (' + e['colorTransfer'] + ')' if e['hdr'] else 'SDR'}, {e['pixFmt']}. {e['sourceClass']}.", ""]
        if not e["hdr"]:
            lines += ["SDR input: HDR detail cells are skipped and nothing here says anything about HDR.", ""]
        for segment in item["segments"]:
            w = segment["window"]
            lines += [f"### Segment `{segment['name']}` (source frames {w['firstFrame']}.."
                      f"{w['firstFrame'] + w['frames'] - 1}, warm-up {w['warmup']})", "",
                      "| condition | status | identical to off twin | edge energy | frame change | stalled outputs | GPU ms (context) |",
                      "|---|---|---|---|---|---|---|"]
            for r in segment["conditions"]:
                off = r.get("versusOff")
                m = r.get("metrics", {})
                gpu = r.get("bench", {}).get("gpuGraphSpanMsMedian")
                lines.append(f"| {r['id']} | {r['status']}{': ' + '; '.join(r['problems']) if r['problems'] else ''} | "
                             f"{str(off['identical']) + '/' + str(off['compared']) if off else ''} | "
                             f"{m.get('edgeEnergy', '')} | {m.get('frameToFrameChange', '')} | "
                             f"{'' if m.get('stallShare') is None else m['stallShare']} | "
                             f"{'' if gpu is None else round(gpu, 2)} |")
            lines.append("")
            for finding in segment["findings"]:
                lines.append(f"- {finding}")
            for failure in segment["failures"]:
                lines.append(f"- FAILURE: {failure}")
            rv = segment.get("review", {})
            base = f"{segment['relative']}/review"
            links = rv.get("sheets", []) + rv.get("strips", []) + [f for ab in rv.get("ab", []) for f in ab["files"]] \
                + rv.get("full", [])
            lines += ["", "Review files: " + ", ".join(f"[{n}]({base}/{n})" for n in links), ""]
            h = segment.get("holdout")
            if h and h.get("status") == "ok":
                lines += ["Interpolation against withheld frames of the same clip (every 3rd frame in, 3x out):", "",
                          "| condition | frames | generated PSNR / SSIM | repeat previous | linear blend |",
                          "|---|---|---|---|---|"]
                for name, c in h["conditions"].items():
                    cell = lambda k: f"{c[k]['psnrMean']} / {c[k]['ssimMean']}"
                    lines.append(f"| {name} | {c['compared']} | {cell('generated')} | {cell('repeatPrevious')} | "
                                 f"{cell('linearBlend')} |")
                lines.append("")
            elif h:
                lines += [f"Holdout {h['status']}: {h.get('reason', '')}", ""]
        if item.get("determinism"):
            lines += ["Repeat runs: " + ", ".join(
                f"{k} {v['identical']}/{v['compared']} identical" for k, v in item["determinism"].items()), ""]
    lines += ["Edge energy and frame change are descriptive: ringing, noise and artefacts raise them as much as detail.",
              "GPU ms was read while frames were being copied back and is not a throughput measurement.", ""]
    return "\n".join(lines)


def write_results(out_dir: Path, results: dict):
    write_json(out_dir / "results.json", results)
    (out_dir / "report.md").write_text(report_markdown(results), encoding="utf-8")
    print(f"report: {out_dir / 'report.md'}")


def command_run(a) -> int:
    bench = Path(a.bench).resolve()
    if not bench.is_file():
        print(f"bench not found: {bench}", file=sys.stderr)
        return 2
    busy = running_veyra()
    if busy and not a.allow_while_veyra_running:
        print(f"Veyra is running ({', '.join(busy)}). A replay would compete for the GPU; close it or pass "
              "--allow-while-veyra-running.", file=sys.stderr)
        return 2
    out_dir = Path(a.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    matrix, chosen = load_matrix(a.matrix, a.groups.split(","), a.only.split(",") if a.only else None)
    size = (matrix["output"]["width"], matrix["output"]["height"])
    listing = media.catalog(media.expand_inputs(a.inputs, a.recursive, a.match), a.origin, a.sort)
    for r in listing["rejected"]:
        print(f"rejected {r['path']}: {r['reason']}", file=sys.stderr)
    write_json(out_dir / "catalog.json", listing)
    if not listing["inputs"]:
        print("no usable input", file=sys.stderr)
        return 2
    # A condition may name its own bench build ("bench"), so that two builds are compared on the same pictures.
    benches = {c["id"]: Path(c["bench"]).resolve() for c in chosen if c.get("bench")}
    for identifier, path in benches.items():
        if not path.is_file():
            print(f"bench not found for {identifier}: {path}", file=sys.stderr)
            return 2
    results = {"schemaVersion": "VeyraEvalResults/1", "bench": bench_provenance(bench),
               "conditionBenches": {i: bench_provenance(p) for i, p in benches.items()}, "matrix": matrix,
               "selected": [c["id"] for c in chosen], "output": {"width": size[0], "height": size[1]},
               "blindSeed": a.blind_seed, "inputs": [], "rejected": listing["rejected"]}
    failed = bool(listing["rejected"])

    for number, entry in enumerate(listing["inputs"]):
        original = public(entry)
        features = media.analyse(Path(entry["path"]), min(entry["frames"], int(a.analyze_seconds * entry["fps"][0] / entry["fps"][1])))
        notes = []
        if a.content_step > 1:
            entry = content_rate_copy(entry, a.content_step, out_dir / "derived" / f"in{number:02d}.mkv")
            features = media.analyse(Path(entry["path"]), min(entry["frames"], int(a.analyze_seconds * entry["fps"][0] / entry["fps"][1])))
            notes.append(f"every {a.content_step}. picture of the file was kept (lossless copy) to match the content rate")
        elif media.duplicate_step(features["diff"]) == 2:
            notes.append("WARNING: every other picture repeats; this looks like 30 fps content in a 60 fps file, so "
                         "frame generation results are not meaningful. Run again with --content-step 2.")
        for note in notes:
            print(f"{entry['name']}: {note}", flush=True)
        stamps = frame_stamps(Path(entry["path"]))
        fps = Fraction(*entry["fps"])
        item = {"input": original, "notes": notes, "segments": []}
        results["inputs"].append(item)
        min_warmup = DESCALE_WARMUP_FRAMES if any(c.get("descale") for c in chosen) else 0
        for index, window in enumerate(segment_windows(a, entry, stamps, features, min_warmup)):
            name = f"in{number:02d}_s{index:02d}_{''.join(ch for ch in window['label'] if ch.isalnum())}"
            folder = out_dir / name
            folder.mkdir(exist_ok=True)
            segment = {"name": name, "relative": name, "window": window, "conditions": [], "findings": [],
                       "failures": []}
            item["segments"].append(segment)
            for condition in chosen:
                used = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file())
                if used > a.max_gib * 2 ** 30:
                    print(f"stopping: {out_dir} passed --max-gib {a.max_gib}", file=sys.stderr)
                    results["stopped"] = (f"INCOMPLETE: stopped before {name} {condition['id']} because the output "
                                          f"passed --max-gib {a.max_gib:g}")
                    write_results(out_dir, results)
                    return 1
                record = run_arm(benches.get(condition["id"], bench), entry, stamps, folder, condition, window,
                                 a.keep_raw)
                if record["status"] == "ok":
                    wrong = check_window(record, window, stamps, fps)
                    if wrong:
                        record["status"], record["problems"] = "failed", wrong
                print(f"{name} {condition['id']}: {record['status']}"
                      f"{' ' + '; '.join(record['problems']) if record['problems'] else ''}", flush=True)
                segment["conditions"].append(record)
            findings, failures = cross_checks(segment["conditions"], chosen)
            segment["findings"] += findings
            segment["failures"] += failures
            failed |= any(r["status"] in ("failed", "refused", "provider-mismatch") for r in segment["conditions"])
            good = [r for r in segment["conditions"] if r["status"] == "ok"]
            if good:
                have = {r["id"] for r in good}
                pairs = [(c["compare"], c["id"]) for c in chosen
                         if c.get("compare") and c["id"] in have and c["compare"] in have]
                rois = {f"roi{i}": tuple(int(v) for v in text.split(",")) + (size[0] // 6, size[1] // 6)
                        for i, text in enumerate(a.roi)} if a.roi else None
                full = [i for i in a.full_clips.split(",") if i]
                segment["review"] = review.build(folder, folder / "review", segment["conditions"], pairs, size, fps,
                                                 entry["hdr"], a.blind_seed + 1000 * number + index, rois, full)
                for record in good:
                    record["metrics"] = descriptive_metrics(record, folder, size, segment["review"]["rois"])
                print(f"{name} review: {folder / 'review'}", flush=True)
            if a.holdout:
                try:
                    segment["holdout"] = holdout(bench, entry, folder, window, a.keep_raw, media.cut_frames(features))
                except media.MediaError as error:
                    segment["holdout"] = {"status": "failed", "reason": str(error)}
                failed |= segment["holdout"]["status"] == "failed"
                print(f"{name} holdout: {segment['holdout']['status']} {segment['holdout'].get('reason', '')}", flush=True)
            failed |= bool(segment["failures"])

        # Determinism: the same window again must reproduce the same bytes.
        if a.repeat and item["segments"]:
            segment = item["segments"][0]
            firsts = {r["id"]: r for r in segment["conditions"] if r["status"] == "ok"}
            item["determinism"] = {}
            for identifier in a.repeat.split(","):
                condition = next((c for c in chosen if c["id"] == identifier), None)
                if not condition or identifier not in firsts:
                    continue
                again = run_arm(benches.get(identifier, bench), entry, stamps, out_dir / segment["name"], condition,
                                segment["window"], False, f"repeat_{identifier}")
                if again["status"] != "ok":
                    failed = True
                    item["determinism"][identifier] = {"identical": 0, "compared": 0}
                    continue
                key = lambda f: (f["sourceIndex"], f["kind"], f["subframe"])
                one = {key(f): f.get("rgbSha256") for f in firsts[identifier]["frames"]}
                two = {key(f): f.get("rgbSha256") for f in again["frames"]}
                same = sum(one.get(k) == v for k, v in two.items())
                item["determinism"][identifier] = {"identical": same, "compared": max(len(one), len(two))}
                failed |= same != max(len(one), len(two))
                shutil.rmtree(out_dir / segment["name"] / f"repeat_{identifier}", ignore_errors=True)

    write_results(out_dir, results)
    return 1 if failed else 0


def command_convert_capture(a) -> int:
    session = Path(a.session)
    try:
        summary = json.loads((session / "summary.json").read_text(encoding="utf-8"))
        index = [json.loads(l) for l in (session / "index.jsonl").read_text(encoding="utf-8").splitlines()]
    except (OSError, json.JSONDecodeError) as error:
        print(f"not a complete recording: {error}", file=sys.stderr)
        return 1
    pictures = [e for e in index if e["kind"] == "picture"]
    h264 = summary.get("codec") == "h264"
    stream = session / ("stream.h264" if h264 else "stream.h265")
    if summary.get("schemaVersion") != "VeyraStreamCapture/1" or len(pictures) < 2 or not stream.is_file():
        print("not a complete recording", file=sys.stderr)
        return 1
    if stream.stat().st_size != summary["bytes"]:
        print("stream size does not match summary.json", file=sys.stderr)
        return 1
    if a.fps:
        fps = Fraction(a.fps).limit_denominator(1001)
    else:
        deltas = [b["arrivalRel100ns"] - x["arrivalRel100ns"] for x, b in zip(pictures, pictures[1:])]
        measured = 1e7 * len(deltas) / max(1, sum(deltas))
        fps = min((Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30), Fraction(50),
                   Fraction(60000, 1001), Fraction(60)), key=lambda c: abs(float(c) - measured))
    target = Path(a.out)
    if target.exists() or target.suffix.lower() != ".mkv":
        print(f"output must be a new .mkv file: {target}", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    # A raw elementary stream has no timestamps, so they are numbered here. That is only right when pictures are
    # stored in the order they are shown, which is checked on the decoded result before the file is kept.
    stamp = f"N*{fps.denominator}/{fps.numerator}/TB"
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        partial = Path(scratch) / "replay.mkv"
        result = media.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "h264" if h264 else "hevc", "-framerate",
                            f"{fps.numerator}/{fps.denominator}", "-i", stream, "-c", "copy",
                            "-bsf:v", f"setts=pts={stamp}:dts={stamp}", partial])
        if result.returncode:
            print(result.stderr.decode(errors="replace")[:500], file=sys.stderr)
            return 1
        try:
            entry = public(media.probe(partial, "remoteplay-capture"))
        except media.MediaError as error:
            print(f"recording does not decode: {error}", file=sys.stderr)
            return 1
        shown = media.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pts",
                           "-of", "csv=p=0", partial]).stdout.decode(errors="replace").split()
        order = [int(v.strip(",")) for v in shown if v.strip(",").lstrip("-").isdigit()]
        if len(order) != entry["frames"] or any(b <= x for x, b in zip(order, order[1:])):
            print("recording reorders pictures (B frames); it cannot be timed from a raw stream", file=sys.stderr)
            return 1
        os.replace(partial, target)
    entry["path"], entry["name"] = str(target.resolve()), target.name
    gaps = sum(1 for e in pictures if e["afterGap"])
    write_json(target.with_suffix(".capture.json"), {
        "session": session.name, "summary": summary, "assumedFps": [fps.numerator, fps.denominator],
        "timing": "constant rate assigned here; the recording only has local arrival times, not console PTS",
        "pictures": len(pictures), "decodedFrames": entry["frames"], "gaps": gaps, "video": entry})
    print(f"{target}: {entry['frames']} of {len(pictures)} recorded pictures decode, {gaps} gap(s), {float(fps):.3f} fps")
    return 0 if entry["frames"] == len(pictures) else 1


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    def inputs(s):
        s.add_argument("--inputs", nargs="+", required=True, help="clip files or folders you choose")
        s.add_argument("--recursive", action="store_true")
        s.add_argument("--match", help="file name glob, e.g. *trophy*")
        s.add_argument("--origin", choices=sorted(media.ORIGINS), default="unspecified")
        s.add_argument("--sort", choices=["name", "mtime", "duration", "size", "pixels"], default="name")

    s = sub.add_parser("intake")
    inputs(s)
    s.add_argument("--reverse", action="store_true")
    s.add_argument("--hdr", choices=["any", "hdr", "sdr"], default="any")
    s.add_argument("--min-seconds", type=float, default=0.0)
    s.add_argument("--limit", type=int, default=0)
    s.add_argument("--out", help="write the catalog JSON here")
    s.set_defaults(handler=command_intake)

    s = sub.add_parser("stage-runtime")
    s.add_argument("--bench-dir", required=True)
    s.add_argument("--donor", required=True, help="an existing Veyra build or portable version directory (read only)")
    s.set_defaults(handler=command_stage_runtime)

    s = sub.add_parser("run")
    inputs(s)
    s.add_argument("--bench", required=True, help=f"path to {BENCH_NAME}")
    s.add_argument("--out", required=True, help="local output folder; keep it outside the repository")
    s.add_argument("--matrix", default=str(HERE / "matrix.json"))
    s.add_argument("--groups", default="isolation,combo,fg", help="isolation,combo,fg,4k")
    s.add_argument("--only", help="comma separated condition ids instead of groups")
    s.add_argument("--seconds", type=float, default=1.0, help="length of one segment")
    s.add_argument("--max-segments", type=int, default=5, help="automatic picks: cut, motion, detail, dark, highlights")
    s.add_argument("--segments", nargs="*", help="explicit START_SECONDS[:label] instead of automatic picks")
    s.add_argument("--warmup-seconds", type=float, default=1.0)
    s.add_argument("--content-step", type=int, choices=[1, 2], default=1,
                   help="2: the file repeats every picture (30 fps content stored at 60)")
    s.add_argument("--analyze-seconds", type=float, default=600.0)
    s.add_argument("--roi", action="append", default=[], help="X,Y of a crop in 2560x1440 output pixels")
    s.add_argument("--full-clips", default="bypass,exp-current,daily-fg-med,exp-fg-med")
    s.add_argument("--blind-seed", type=int, default=1)
    s.add_argument("--repeat", default="exp-current,exp-fg-med", help="conditions run twice to prove determinism")
    s.add_argument("--holdout", action="store_true", help="also score interpolation against withheld frames")
    s.add_argument("--keep-raw", action="store_true", help="keep frames.raw beside the lossless store")
    s.add_argument("--max-gib", type=float, default=80.0)
    s.add_argument("--allow-while-veyra-running", action="store_true")
    s.set_defaults(handler=command_run)

    s = sub.add_parser("convert-capture")
    s.add_argument("session", help="an rpcap-* directory")
    s.add_argument("out", help="output .mkv (never overwritten)")
    s.add_argument("--fps", help="override the rate estimated from arrival times")
    s.set_defaults(handler=command_convert_capture)
    return p


def main(argv=None) -> int:
    # Redirected output on Windows takes the ANSI code page, and a path outside it must not end a run.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    a = parser().parse_args(argv)
    try:
        return a.handler(a)
    except media.MediaError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
