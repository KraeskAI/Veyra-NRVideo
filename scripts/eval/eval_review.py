# SPDX-License-Identifier: GPL-3.0-only
"""Turns the lossless stores of one segment into what a person looks at: contact sheets, temporal strips,
synchronised side-by-side and blind A/B clips."""

from __future__ import annotations

import csv
import json
import math
import random
import subprocess
from fractions import Fraction
from pathlib import Path

import numpy as np

import eval_draw as draw
import eval_media as media

BAR = 28


class Stream:
    """One condition of one segment: its stored frames on the shared content timeline."""

    def __init__(self, record: dict, segment_dir: Path):
        self.id = record["id"]
        self.label = record["label"]
        self.maxval = record["maxval"]
        self.multiplier = record["multiplier"]
        self.width, self.height = record["width"], record["height"]
        self.path = segment_dir / record["store"]
        self.entries = [e for e in record["frames"] if e["data"]]
        self.generates = any(e["kind"] == "generated" for e in self.entries)

    def at(self, pts: int, tolerance: int) -> dict:
        """The latest frame whose content time has been reached: what a viewer would have on screen."""
        best = self.entries[0]
        for entry in self.entries:
            if entry["pts100ns"] > pts + tolerance:
                break
            best = entry
        return best

    def reader(self) -> media.LosslessReader:
        return media.LosslessReader(self.path, self.width, self.height, self.maxval)


def timeline(streams: list, fps: Fraction) -> tuple:
    """Slot times shared by the given streams: from the first real frame to the last, at the highest rate."""
    # A multiplier is output frames per source picture of the clip; it is fractional for an arm that samples the
    # source. The shared grid is the lowest rate every arm divides, so no arm is shown with uneven pulldown.
    rates = [Fraction(s.multiplier).limit_denominator(16) for s in streams]
    multiplier = Fraction(math.lcm(*(r.numerator for r in rates)), math.gcd(*(r.denominator for r in rates)))
    first = max(next(e["pts100ns"] for e in s.entries if e["kind"] == "real" and e["sourceIndex"] == 0)
                for s in streams)
    last = min(max(e["pts100ns"] for e in s.entries if e["kind"] == "real") for s in streams)
    step = 1e7 / float(fps * multiplier)
    count = int(round((last - first) / step)) + 1
    return [first + int(round(i * step)) for i in range(count)], int(step / 4), multiplier


def label_bar(width: int, text: str) -> np.ndarray:
    return draw.text_bar(width, BAR, text)


def labelled(picture: np.ndarray, text: str) -> np.ndarray:
    return np.concatenate([label_bar(picture.shape[1], text), picture], axis=0)


def grid(cells: list, columns: int) -> np.ndarray:
    h, w = cells[0].shape[:2]
    rows = (len(cells) + columns - 1) // columns
    sheet = np.zeros((rows * h, columns * w, 3), np.uint8)
    for i, cell in enumerate(cells):
        y, x = divmod(i, columns)
        sheet[y * h:(y + 1) * h, x * w:(x + 1) * w] = cell
    return sheet


# ------------------------------------------------------------------------------------------ regions

def auto_rois(stream: Stream, out: tuple, size: tuple) -> dict:
    """Three tiles of the presented baseline: most change between frames, most fine detail, and the most
    detailed tile that hardly changes (static text/HUD candidate). Heuristics, not recognition."""
    reals = [e for e in stream.entries if e["kind"] == "real"]
    picks = sorted({0, len(reals) // 3, len(reals) // 2, len(reals) // 2 + 1, len(reals) - 1})
    reader, lumas = stream.reader(), {}
    try:
        for i in picks:
            i = min(max(i, 0), len(reals) - 1)
            if i not in lumas:
                shown = media.present(reader.frame(reals[i]["storeIndex"]), *out, stream.maxval)
                lumas[i] = media.luma(shown, stream.maxval, stream.maxval > 255)
    finally:
        reader.close()
    ordered = [lumas[k] for k in sorted(lumas)]
    w, h = size
    tiles = [(x, y) for y in range(0, out[1] - h + 1, h // 2) for x in range(0, out[0] - w + 1, w // 2)]

    def detail(t):
        return sum(media.detail_energy(v[t[1]:t[1] + h, t[0]:t[0] + w]) for v in ordered) / len(ordered)

    def motion(t):
        diffs = [np.abs(b[t[1]:t[1] + h, t[0]:t[0] + w] - a[t[1]:t[1] + h, t[0]:t[0] + w]).mean()
                 for a, b in zip(ordered, ordered[1:])]
        return float(max(diffs)) if diffs else 0.0

    detail_of = {t: detail(t) for t in tiles}
    motion_of = {t: motion(t) for t in tiles}
    apart = lambda t, chosen: all(abs(t[0] - c[0]) >= w // 2 or abs(t[1] - c[1]) >= h // 2 for c in chosen)
    chosen = {"motion": max(tiles, key=lambda t: (motion_of[t], -t[1], -t[0]))}
    chosen["detail"] = max((t for t in tiles if apart(t, chosen.values())), key=lambda t: (detail_of[t], -t[1], -t[0]))
    limit = sorted(motion_of.values())[len(tiles) // 4]
    calm = [t for t in tiles if motion_of[t] <= limit and apart(t, chosen.values())]
    if calm:
        chosen["static"] = max(calm, key=lambda t: (detail_of[t], -t[1], -t[0]))
    return {name: (x, y, w, h) for name, (x, y) in chosen.items()}


# ------------------------------------------------------------------------------------------- sheets

def contact_sheets(streams: list, out: tuple, rois: dict, fps: Fraction, review: Path, hdr: bool) -> list:
    """Full-picture and 1:1 crop sheets of one matched instant (the middle real frame) across conditions."""
    base = streams[0]
    reals = [e for e in base.entries if e["kind"] == "real"]
    instant = reals[len(reals) // 2]["pts100ns"]
    tolerance = int(1e7 / float(fps) / 8)
    full, crops = [], {name: [] for name in rois}
    for stream in streams:
        entry = stream.at(instant, tolerance)
        reader = stream.reader()
        try:
            shown = media.present(reader.frame(entry["storeIndex"]), *out, stream.maxval)
        finally:
            reader.close()
        view = media.preview8(shown, hdr)
        small = media.present(view, 640, 640 * out[1] // out[0], 255).astype(np.uint8)
        full.append(labelled(small, stream.label))
        for name, (x, y, w, h) in rois.items():
            tile = view[y:y + h, x:x + w].repeat(2, axis=0).repeat(2, axis=1)
            crops[name].append(labelled(tile, stream.label))
    written = [review / "sheet_full.png"]
    draw.save_png(written[-1], grid(full, 3))
    for name, cells in crops.items():
        written.append(review / f"sheet_crop_{name}.png")
        draw.save_png(written[-1], grid(cells, 2))
    return written


def slot_frames(stream: Stream, slots: list, start: int, count: int, tolerance: int) -> list:
    """(frame, mark) per output slot. The mark compares with what was on screen in the slot before, including
    the one before the first cell shown, so a held picture never reads as a new one."""
    previous = stream.at(slots[start - 1], tolerance) if start else None
    cells = []
    for pts in slots[start:start + count]:
        entry = stream.at(pts, tolerance)
        cells.append((entry, "-" if entry is previous else ("G" if entry["kind"] == "generated" else "R")))
        previous = entry
    return cells


def temporal_strip(streams: list, out: tuple, roi: tuple, fps: Fraction, review: Path, hdr: bool, name: str) -> Path:
    """Consecutive output slots around the middle of the segment, one row per condition, R = decoded frame,
    G = generated frame, - = repeat of the previous one."""
    slots, tolerance, _ = timeline(streams, fps)
    start = max(0, len(slots) // 2 - 3)
    x, y, w, h = roi
    rows = []
    for stream in streams:
        reader, cells = stream.reader(), []
        try:
            for entry, mark in slot_frames(stream, slots, start, 7, tolerance):
                view = media.preview8(media.present(reader.frame(entry["storeIndex"]), *out, stream.maxval, roi), hdr)
                cells.append(labelled(view, f"{stream.id} {mark}"))
        finally:
            reader.close()
        rows.append(np.concatenate(cells, axis=1))
    path = review / f"strip_{name}.png"
    draw.save_png(path, np.concatenate(rows, axis=0))
    return path


# -------------------------------------------------------------------------------------------- clips

class Encoder:
    """SDR preview (H.264) or HDR10 (HEVC Main10, BT.2020 PQ) from RGB code values. No audio is ever added."""

    def __init__(self, path: Path, width: int, height: int, fps: Fraction, hdr10: bool):
        self.hdr10 = hdr10
        rate = f"{fps.numerator}/{fps.denominator}"
        if hdr10:
            vf = ("zscale=matrixin=gbr:transferin=smpte2084:primariesin=bt2020:rangein=full:"
                  "matrix=2020_ncl:transfer=smpte2084:primaries=bt2020:range=limited,format=yuv420p10le")
            codec = ["-c:v", "libx265", "-preset", "fast", "-crf", "12", "-tag:v", "hvc1", "-x265-params",
                     "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:hdr10=1",
                     "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc"]
            pix = "gbrp10le"
        else:
            vf = ("zscale=matrixin=gbr:transferin=bt709:primariesin=bt709:rangein=full:"
                  "matrix=709:transfer=bt709:primaries=bt709:range=limited,format=yuv420p")
            codec = ["-c:v", "libx264", "-preset", "medium", "-crf", "14", "-color_primaries", "bt709",
                     "-color_trc", "bt709", "-colorspace", "bt709"]
            pix = "gbrp"
        source = ["-color_primaries", "bt2020" if hdr10 else "bt709", "-color_trc", "smpte2084" if hdr10 else "bt709"]
        self.process = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", pix, "-s", f"{width}x{height}",
             "-r", rate, *source, "-i", "-", "-an", "-vf", vf, *codec, "-color_range", "tv", str(path)],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, frame: np.ndarray):
        self.process.stdin.write(media.planar(frame, 1023 if self.hdr10 else 255))

    def close(self):
        self.process.stdin.close()
        error = self.process.stderr.read().decode(errors="replace")
        self.process.stderr.close()
        if self.process.wait():
            raise media.MediaError("clip encode failed: " + error[:300])


def _pq_grey_bar(bar: np.ndarray) -> np.ndarray:
    # Label pixels for HDR10 output: 0..255 text mapped onto PQ codes up to ~203 nit.
    return (bar.astype(np.float32) / 255.0 * 0.58 * 1023).astype(np.uint16)


def side_by_side(a: Stream, b: Stream, out: tuple, rois: dict, fps: Fraction, views: list, hdr: bool) -> int:
    """Every ROI at 2x nearest neighbour, two conditions next to each other on the shared timeline. Each view is
    (paths, (left label, right label), swapped); the views share the rendering, so a blind copy costs only its
    encode. paths maps "preview" (tone mapped for HDR input), optionally "hdr10" and "slow" (quarter speed)."""
    slots, tolerance, multiplier = timeline([a, b], fps)
    w, h = next(iter(rois.values()))[2:]
    width, height = 4 * w + 4, BAR + len(rois) * 2 * h
    rate = fps * multiplier
    outputs = []
    for paths, labels, swapped in views:
        encoders = {"preview": Encoder(paths["preview"], width, height, rate, False)}
        if "hdr10" in paths:
            encoders["hdr10"] = Encoder(paths["hdr10"], width, height, rate, True)
        if "slow" in paths:
            encoders["slow"] = Encoder(paths["slow"], width, height, rate / 4, False)
        head = np.concatenate([label_bar(2 * w, labels[0]), np.zeros((BAR, 4, 3), np.uint8),
                               label_bar(2 * w, labels[1])], axis=1)
        outputs.append((encoders, head, (1, 0) if swapped else (0, 1)))
    double = lambda tiles: np.concatenate(tiles, axis=0).repeat(2, 0).repeat(2, 1)
    readers = [a.reader(), b.reader()]
    cache = [None, None]
    try:
        for pts in slots:
            for side, stream in enumerate((a, b)):
                entry = stream.at(pts, tolerance)
                if not cache[side] or cache[side][0] != entry["storeIndex"]:
                    frame = readers[side].frame(entry["storeIndex"])
                    tiles = [media.present(frame, *out, stream.maxval, roi) for roi in rois.values()]
                    cache[side] = (entry["storeIndex"], double(tiles),
                                   double([media.preview8(t, hdr) for t in tiles]))
            for encoders, head, order in outputs:
                def joined(kind):
                    left, right = (cache[i][kind] for i in order)
                    return np.concatenate([left, np.zeros((left.shape[0], 4, 3), left.dtype), right], axis=1)

                sdr = np.concatenate([head, joined(2)], axis=0)
                encoders["preview"].write(sdr)
                if "slow" in encoders:
                    encoders["slow"].write(sdr)
                if "hdr10" in encoders:
                    encoders["hdr10"].write(np.concatenate([_pq_grey_bar(head), joined(1)], axis=0))
    finally:
        for reader in readers:
            reader.close()
        for encoders, _, _ in outputs:
            for encoder in encoders.values():
                encoder.close()
    return len(slots)


def full_clip(stream: Stream, out: tuple, fps: Fraction, path: Path, hdr: bool) -> int:
    """The whole presented picture of one condition (HDR10 for HDR input, so it can be judged on an HDR
    screen), for switching between conditions in a player."""
    slots, tolerance, multiplier = timeline([stream], fps)
    encoder = Encoder(path, out[0], out[1], fps * multiplier, hdr)
    reader, cache = stream.reader(), (None, None)
    try:
        for pts in slots:
            entry = stream.at(pts, tolerance)
            if cache[0] != entry["storeIndex"]:
                shown = media.present(reader.frame(entry["storeIndex"]), *out, stream.maxval)
                cache = (entry["storeIndex"], shown if hdr else shown.astype(np.uint8))
            encoder.write(cache[1])
    finally:
        reader.close()
        encoder.close()
    return len(slots)


# ------------------------------------------------------------------------------------------- review

def build(segment_dir: Path, review: Path, records: list, pairs: list, out: tuple, fps: Fraction, hdr: bool,
          seed: int, rois: dict | None, full_clips: list) -> dict:
    streams = {r["id"]: Stream(r, segment_dir) for r in records if r["status"] == "ok"}
    review.mkdir(parents=True, exist_ok=True)
    if not streams:
        return {"error": "no successful condition"}
    base = next(iter(streams.values()))
    rois = rois or auto_rois(base, out, (out[0] // 6 & ~1, out[1] // 6 & ~1))
    result = {"rois": rois, "sheets": [], "strips": [], "ab": [], "blind": [], "full": []}
    still = [s for s in streams.values() if not s.generates]
    result["sheets"] = [p.name for p in contact_sheets(still or list(streams.values()), out, rois, fps, review, hdr)]

    generating = [s for s in streams.values() if s.generates]
    if generating:
        for name in ("motion", "static"):
            if name in rois:
                result["strips"].append(
                    temporal_strip([base] + generating, out, rois[name], fps, review, hdr, name).name)

    blind = review / "blind"
    rng = random.Random(seed)
    key = []
    usable = [(x, y) for x, y in pairs if x in streams and y in streams]
    for number, (first, second) in enumerate(usable, 1):
        a, b = streams[first], streams[second]
        name = f"ab_{first}__{second}"
        paths = {"preview": review / f"{name}.mp4"}
        if hdr:
            paths["hdr10"] = review / f"{name}_hdr10.mp4"
        if a.generates or b.generates:
            paths["slow"] = review / f"{name}_quarter.mp4"

        blind.mkdir(exist_ok=True)
        swapped = rng.random() < 0.5
        x, y = (b, a) if swapped else (a, b)
        blind_paths = {"preview": blind / f"pair{number:02d}.mp4"}
        if hdr:
            blind_paths["hdr10"] = blind / f"pair{number:02d}_hdr10.mp4"
        print(f"  clips {number}/{len(usable)}: {first} vs {second}", flush=True)
        views = [(paths, (a.label, b.label), False), (blind_paths, ("X", "Y"), swapped)]
        slots = side_by_side(a, b, out, rois, fps, views, hdr)
        result["ab"].append({"a": first, "b": second, "slots": slots, "files": [p.name for p in paths.values()]})
        key.append({"pair": number, "X": x.id, "Y": y.id})
        result["blind"].append(f"pair{number:02d}")
    if key:
        (review / "blind_key.json").write_text(json.dumps({"seed": seed, "pairs": key}, indent=1), encoding="utf-8")
        with open(blind / "scorecard.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["pair", "sharper text/HUD (X/Y/same)", "cleaner motion (X/Y/same)",
                             "artifacts seen in X", "artifacts seen in Y", "preferred (X/Y/none)", "notes"])
            writer.writerows([[k["pair"], "", "", "", "", "", ""] for k in key])

    for identifier in full_clips:
        if identifier in streams:
            path = review / f"full_{identifier}.mp4"
            full_clip(streams[identifier], out, fps, path, hdr)
            result["full"].append(path.name)
    return result
