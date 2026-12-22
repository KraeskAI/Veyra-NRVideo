# SPDX-License-Identifier: GPL-3.0-only
"""Local media handling for the visual evaluation harness: intake, segment picking, frame IO and the
present-scaler model. Needs ffmpeg/ffprobe on PATH and numpy. Nothing here touches the network."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import numpy as np

_WORKERS = min(8, os.cpu_count() or 1)
_POOL = ThreadPoolExecutor(max_workers=_WORKERS)

EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".h264", ".h265", ".hevc"}

# What each declared origin can and cannot be used as. None of them is ground truth: every console path
# yields an already lossy encode.
ORIGINS = {
    "ps5-usb": "console-encoded recording copied over USB (lossy; not ground truth)",
    "ps-app": "console-encoded recording downloaded through PS App (lossy, possibly re-encoded; not ground truth)",
    "remoteplay-capture": "received Remote Play stream (stream-compressed input; not ground truth)",
    "synthetic": "synthetic test content (harness checks only, says nothing about PS5 picture quality)",
    "unspecified": "origin not declared (not ground truth)",
}


class MediaError(RuntimeError):
    pass


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], capture_output=True, **kw)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ------------------------------------------------------------------------------------------- intake

def probe(path: Path, origin: str = "unspecified", full_decode: bool = True) -> dict:
    """Provenance of one user-selected clip. Raises MediaError for anything the bench should not see."""
    path = Path(path)
    if origin not in ORIGINS:
        raise MediaError(f"unknown origin {origin!r}")
    if not path.is_file() or path.stat().st_size == 0:
        raise MediaError("missing or empty file")
    result = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path])
    if result.returncode:
        raise MediaError("ffprobe failed: " + result.stderr.decode(errors="replace").strip()[:300])
    info = json.loads(result.stdout or b"{}")
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video or not video.get("width") or not video.get("height"):
        raise MediaError("no video stream")

    packets = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                   "-of", "csv=p=0", path])
    stamps = []
    for line in packets.stdout.decode(errors="replace").splitlines():
        token = line.strip().strip(",")
        if token and token != "N/A":
            stamps.append(float(token))
    stamps.sort()

    decoded = None
    if full_decode:
        # -xerror stops at the first damaged packet; -progress gives the decoded picture count.
        check = run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:v:0",
                     "-fps_mode", "passthrough", "-progress", "pipe:1", "-f", "null", "-"])
        errors = check.stderr.decode(errors="replace").strip()
        counts = [int(l.split("=", 1)[1]) for l in check.stdout.decode().splitlines() if l.startswith("frame=")]
        decoded = counts[-1] if counts else 0
        if check.returncode or errors:
            raise MediaError("decode errors: " + (errors.splitlines()[0] if errors else "ffmpeg failed")[:300])
        if decoded == 0:
            raise MediaError("no frame decodes")

    deltas = [b - a for a, b in zip(stamps, stamps[1:]) if b > a]
    fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
    if not fps:
        fps = Fraction(1 / statistics.median(deltas)).limit_denominator(1001) if deltas else Fraction(30)
    nominal = 1 / float(fps)
    vfr = bool(deltas) and (max(deltas) > 1.5 * nominal or min(deltas) < 0.5 * nominal)
    transfer = video.get("color_transfer", "unknown")
    hdr = transfer in ("smpte2084", "arib-std-b67")
    side = [s.get("side_data_type") for s in video.get("side_data_list", [])]
    pix = video.get("pix_fmt", "unknown")
    warnings = []
    for key in ("color_primaries", "color_transfer", "color_space", "color_range"):
        if video.get(key) in (None, "unknown"):
            warnings.append(f"{key} untagged: the player's default interpretation applies")
    if vfr:
        warnings.append("variable frame timing: output clips play at the average rate")
    if decoded is not None and stamps and decoded != len(stamps):
        warnings.append(f"decoded {decoded} pictures from {len(stamps)} packets")

    return {
        "path": str(path.resolve()), "name": path.name, "sizeBytes": path.stat().st_size,
        "mtime": path.stat().st_mtime, "sha256": sha256_file(path),
        "origin": origin, "sourceClass": ORIGINS[origin], "groundTruth": False,
        "container": info.get("format", {}).get("format_name"), "codec": video.get("codec_name"),
        "profile": video.get("profile"), "pixFmt": pix, "bitDepth": 10 if "10" in pix else 12 if "12" in pix else 8,
        "width": int(video["width"]), "height": int(video["height"]),
        "fps": [fps.numerator, fps.denominator], "vfr": vfr,
        "frames": decoded if decoded is not None else len(stamps),
        "durationSeconds": float(info.get("format", {}).get("duration") or (len(stamps) * nominal)),
        "firstPtsSeconds": stamps[0] if stamps else 0.0, "lastPtsSeconds": stamps[-1] if stamps else 0.0,
        "colorPrimaries": video.get("color_primaries", "unknown"), "colorTransfer": transfer,
        "colorMatrix": video.get("color_space", "unknown"), "colorRange": video.get("color_range", "unknown"),
        "chromaLocation": video.get("chroma_location", "unspecified"), "hdr": hdr, "hdrSideData": side,
        "audioStreams": sum(1 for s in streams if s.get("codec_type") == "audio"),
        "encoderTag": (video.get("tags") or {}).get("encoder") or
                      (info.get("format", {}).get("tags") or {}).get("encoder"),
        "warnings": warnings,
    }


def _rate(text) -> Fraction | None:
    try:
        value = Fraction(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return value if 0 < value <= 240 else None


def expand_inputs(paths: list, recursive: bool = False, match: str | None = None) -> list:
    """Only the files and folders the user named. No default locations are ever scanned."""
    out = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            found = p.rglob("*") if recursive else p.iterdir()
            out += sorted(f for f in found if f.is_file() and f.suffix.lower() in EXTENSIONS)
        elif p.exists():
            out.append(p)
        else:
            raise MediaError(f"input does not exist: {p}")
    if match:
        out = [f for f in out if fnmatch.fnmatch(f.name.lower(), match.lower())]
    return out


def catalog(files: list, origin: str, sort: str = "name", reverse: bool = False, hdr: str = "any",
            min_seconds: float = 0.0, limit: int = 0) -> dict:
    accepted, rejected = [], []
    for f in files:
        try:
            entry = probe(f, origin)
        except (MediaError, json.JSONDecodeError) as error:
            rejected.append({"path": str(f), "reason": str(error)})
            continue
        if (hdr == "hdr" and not entry["hdr"]) or (hdr == "sdr" and entry["hdr"]):
            continue
        if entry["durationSeconds"] < min_seconds:
            continue
        accepted.append(entry)
    keys = {"name": lambda e: e["name"].lower(), "mtime": lambda e: e["mtime"],
            "duration": lambda e: e["durationSeconds"], "size": lambda e: e["sizeBytes"],
            "pixels": lambda e: e["width"] * e["height"]}
    accepted.sort(key=keys[sort], reverse=reverse)
    return {"schemaVersion": "VeyraEvalCatalog/1", "inputs": accepted[:limit] if limit else accepted,
            "rejected": rejected}


# ------------------------------------------------------------------------------------------ segments

def analyse(path: Path, max_frames: int) -> dict:
    """Per-frame descriptors from a 160x90 luma proxy (code values of the stored transfer)."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-vf",
           "scale=160:90:flags=area,format=gray", "-fps_mode", "passthrough", "-frames:v", str(max_frames),
           "-f", "rawvideo", "-"]
    result = run(cmd)
    if result.returncode or len(result.stdout) < 160 * 90:
        raise MediaError("segment analysis failed: " + result.stderr.decode(errors="replace")[:300])
    n = len(result.stdout) // (160 * 90)
    frames = np.frombuffer(result.stdout[:n * 160 * 90], np.uint8).reshape(n, 90, 160).astype(np.float32)
    diff = np.zeros(n)
    if n > 1:
        diff[1:] = np.abs(frames[1:] - frames[:-1]).mean(axis=(1, 2))
    return {
        "mean": frames.mean(axis=(1, 2)), "peak": np.percentile(frames, 99.5, axis=(1, 2)), "diff": diff,
        "detail": np.abs(np.diff(frames, axis=2)).mean(axis=(1, 2)) + np.abs(np.diff(frames, axis=1)).mean(axis=(1, 2)),
    }


def duplicate_step(diff: np.ndarray) -> int:
    """2 when every other picture repeats its predecessor (30 fps content stored at 60), else 1."""
    moves = diff[1:]
    if len(moves) < 8:
        return 1
    even, odd = float(np.median(moves[0::2])), float(np.median(moves[1::2]))
    low, high = min(even, odd), max(even, odd)
    return 2 if high > 0.5 and low < 0.15 * high else 1


def cut_frames(features: dict) -> list:
    """Indices of pictures that differ so much from their predecessor that they start a new shot."""
    diff = features["diff"]
    threshold = max(20.0, 5.0 * float(np.median(diff)))
    return [i for i in range(1, len(diff)) if diff[i] > threshold]


def pick_segments(features: dict, length: int, limit: int) -> list:
    """Deterministic windows for: a cut, fast motion, fine detail/text, dark, bright highlights.
    The labels are heuristics over the proxy; they do not recognise what is on screen."""
    n = len(features["mean"])
    length = min(length, n)
    step = max(1, length // 4)
    starts = list(range(0, n - length + 1, step))
    if starts[-1] != n - length:
        starts.append(n - length)
    diff = features["diff"]
    cuts = cut_frames(features)

    def has_cut(s):
        return any(s < c < s + length for c in cuts)

    def mean_of(key, s):
        return float(features[key][s:s + length].mean())

    ranked = []
    if cuts:
        biggest = max(cuts, key=lambda i: diff[i])
        ranked.append(("cut", [min(max(0, biggest - length // 2), n - length)]))
    steady = [s for s in starts if not has_cut(s)] or starts
    ranked += [
        ("motion", sorted(steady, key=lambda s: (-float(diff[s + 1:s + length].mean()) if length > 1 else 0, s))),
        ("detail", sorted(starts, key=lambda s: (-mean_of("detail", s), s))),
        ("dark", sorted(starts, key=lambda s: (mean_of("mean", s), s))),
        ("highlights", sorted(starts, key=lambda s: (-mean_of("peak", s), -mean_of("mean", s), s))),
    ]
    chosen = []
    for label, order in ranked:
        if len(chosen) >= limit:
            break
        for s in order:
            if all(abs(s - other["start"]) >= length // 2 for other in chosen):
                chosen.append({"label": label, "start": int(s), "frames": int(length)})
                break
    return chosen


# ----------------------------------------------------------------------------------------- frame IO

def decode_dumped(raw: bytes, entry: dict) -> np.ndarray:
    """Bench texels to HxWx3 code values (R, G, B)."""
    w, h = entry["width"], entry["height"]
    if entry["format"] == "R10G10B10A2_UNORM":
        packed = np.frombuffer(raw, np.uint32).reshape(h, w)
        return np.stack([packed & 1023, (packed >> 10) & 1023, (packed >> 20) & 1023], axis=-1).astype(np.uint16)
    if entry["format"] == "R8G8B8A8_UNORM":
        return np.frombuffer(raw, np.uint8).reshape(h, w, 4)[..., :3].astype(np.uint16)
    raise MediaError(f"unsupported dump format {entry['format']}")


def planar(frame: np.ndarray, maxval: int) -> bytes:
    """HxWx3 RGB code values to the gbrp / gbrp10le plane order ffmpeg reads."""
    kind = np.uint16 if maxval > 255 else np.uint8
    return b"".join(np.ascontiguousarray(frame[..., c], dtype=kind).tobytes() for c in (1, 2, 0))


class LosslessWriter:
    """FFV1 store of exact output code values. PTS are slot numbers; real PTS live in the manifest."""

    def __init__(self, path: Path, width: int, height: int, maxval: int, fps: Fraction, hdr: bool):
        self.maxval = maxval
        colour = ["-color_primaries", "bt2020", "-color_trc", "smpte2084"] if hdr else \
                 ["-color_primaries", "bt709", "-color_trc", "iec61966-2-1"]
        self.process = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt",
             "gbrp10le" if maxval > 255 else "gbrp", "-s", f"{width}x{height}",
             "-r", f"{fps.numerator}/{fps.denominator}", *colour, "-i", "-", "-c:v", "ffv1", "-level", "3",
             "-g", "1", "-slices", "16", *colour, str(path)], stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, frame: np.ndarray):
        self.process.stdin.write(planar(frame, self.maxval))

    def close(self):
        self.process.stdin.close()
        error = self.process.stderr.read().decode(errors="replace")
        self.process.stderr.close()
        if self.process.wait():
            raise MediaError("lossless store failed: " + error[:300])


class LosslessReader:
    """Sequential decode of a LosslessWriter file; frame(i) must be asked in non-decreasing order."""

    def __init__(self, path: Path, width: int, height: int, maxval: int):
        self.width, self.height, self.maxval = width, height, maxval
        self.size = width * height * 3 * (2 if maxval > 255 else 1)
        self.process = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt",
             "gbrp10le" if maxval > 255 else "gbrp", "-"], stdout=subprocess.PIPE)
        self.position, self.current = -1, None

    def frame(self, index: int) -> np.ndarray:
        if index < self.position:
            raise MediaError("lossless reader cannot seek backwards")
        while self.position < index:
            data = self.process.stdout.read(self.size)
            if len(data) != self.size:
                raise MediaError("lossless store is shorter than its manifest")
            planes = np.frombuffer(data, np.uint16 if self.maxval > 255 else np.uint8).reshape(3, self.height, self.width)
            self.current = np.stack([planes[2], planes[0], planes[1]], axis=-1).astype(np.uint16)
            self.position += 1
        return self.current

    def close(self):
        self.process.kill()
        self.process.stdout.close()
        self.process.wait()


def frame_digest(frame: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(frame, dtype=np.uint16).tobytes()).hexdigest()


# ------------------------------------------------------------------------- present-scaler model
# The last step of the app: shaders/PresentBlit.hlsl draws the working frame into the window with the fine
# sampler, on the frame's own code values. Enlarging and 1:1: Catmull-Rom clamped to the surrounding 2x2
# (MagnifySample). Shrinking: Lanczos-2 widened by the texels per output pixel (MinifySample). This model
# evaluates the same kernels per texel; the GPU's paired bilinear taps differ by its 8-bit filter fraction.

def fit_rect(src_w: int, src_h: int, dst_w: int, dst_h: int) -> tuple:
    scale = min(dst_w / src_w, dst_h / src_h)
    w, h = int(round(src_w * scale)), int(round(src_h * scale))
    return (dst_w - w) // 2, (dst_h - h) // 2, w, h


def _catmull_rom(t):
    t2, t3 = t * t, t * t * t
    return np.stack([-0.5 * t + t2 - 0.5 * t3, 1.0 - 2.5 * t2 + 1.5 * t3,
                     0.5 * t + 2.0 * t2 - 1.5 * t3, -0.5 * t2 + 0.5 * t3])


def _lanczos2(x):
    x = np.abs(x)
    return np.where(x < 2.0, np.sinc(x) * np.sinc(x / 2.0), 0.0)


def _taps(source: int, shown: int, first: int, count: int):
    """Texel indices and normalised weights for output pixels [first, first+count) along one axis."""
    scale = source / shown
    p = (np.arange(first, first + count) + 0.5) * scale - 0.5
    if scale < 1.001:
        base = np.floor(p).astype(np.int64)
        weights = _catmull_rom(p - base)
        index = np.stack([base - 1, base, base + 1, base + 2])
        inner = (np.clip(base, 0, source - 1), np.clip(base + 1, 0, source - 1))
    else:
        # MinifySample: the kernel widens with the shrink up to 4:1, past that it is held at 2:1.
        width = scale if scale <= 4.001 else 2.0
        low = np.floor(p - 2 * width).astype(np.int64) + 1
        index = np.stack([low + k for k in range(int(math.ceil(4 * width)))])
        weights = _lanczos2((index - p) / width)
        weights = weights / weights.sum(axis=0)
        inner = None
    return np.clip(index, 0, source - 1), weights.astype(np.float32), inner


def _in_strips(height: int, work) -> np.ndarray:
    """work(first_row, rows) over horizontal strips on a few threads; numpy releases the GIL for the sums."""
    count = min(_WORKERS, height // 64)
    if count < 2:
        return work(0, height)
    edges = [height * i // count for i in range(count + 1)]
    return np.concatenate(list(_POOL.map(lambda i: work(edges[i], edges[i + 1] - edges[i]), range(count))), axis=0)


def present(frame: np.ndarray, dst_w: int, dst_h: int, maxval: int, roi: tuple | None = None) -> np.ndarray:
    """The frame as shown in a dst_w x dst_h window (black bars included). roi = (x, y, w, h) in window
    pixels computes only that rectangle, with the same result as cropping the full picture."""
    x0, y0, w, h = roi or (0, 0, dst_w, dst_h)
    return _in_strips(h, lambda first, rows: _present_rect(frame, dst_w, dst_h, maxval, (x0, y0 + first, w, rows)))


def _present_rect(frame: np.ndarray, dst_w: int, dst_h: int, maxval: int, rect: tuple) -> np.ndarray:
    x0, y0, w, h = rect
    src_h, src_w = frame.shape[:2]
    left, top, shown_w, shown_h = fit_rect(src_w, src_h, dst_w, dst_h)
    ix0, iy0 = max(x0, left), max(y0, top)
    ix1, iy1 = min(x0 + w, left + shown_w), min(y0 + h, top + shown_h)
    out = np.zeros((h, w, 3), np.uint16)
    if ix1 <= ix0 or iy1 <= iy0:
        return out
    if shown_w == src_w and shown_h == src_h:
        out[iy0 - y0:iy1 - y0, ix0 - x0:ix1 - x0] = frame[iy0 - top:iy1 - top, ix0 - left:ix1 - left]
        return out
    xi, xw, xin = _taps(src_w, shown_w, ix0 - left, ix1 - ix0)
    yi, yw, yin = _taps(src_h, shown_h, iy0 - top, iy1 - iy0)
    used_y = np.unique(yi)
    used_x = np.unique(xi)
    sub = frame[used_y[0]:used_y[-1] + 1, used_x[0]:used_x[-1] + 1].astype(np.float32)
    xi, yi = xi - used_x[0], yi - used_y[0]
    rows = sum(sub[yi[k]] * yw[k][:, None, None] for k in range(len(yi)))
    value = sum(rows[:, xi[k]] * xw[k][None, :, None] for k in range(len(xi)))
    if xin is not None and yin is not None:
        ylo, yhi = sub[yin[0] - used_y[0]], sub[yin[1] - used_y[0]]
        xlo, xhi = xin[0] - used_x[0], xin[1] - used_x[0]
        corners = (ylo[:, xlo], ylo[:, xhi], yhi[:, xlo], yhi[:, xhi])
        low = np.minimum(np.minimum(corners[0], corners[1]), np.minimum(corners[2], corners[3]))
        high = np.maximum(np.maximum(corners[0], corners[1]), np.maximum(corners[2], corners[3]))
        value = np.clip(value, low, high)
    out[iy0 - y0:iy1 - y0, ix0 - x0:ix1 - x0] = np.clip(np.rint(value), 0, maxval).astype(np.uint16)
    return out


# ------------------------------------------------------------------------------- preview and metrics

def pq_to_nits(code: np.ndarray) -> np.ndarray:
    m1, m2, c1, c2, c3 = 2610 / 16384, 2523 / 4096 * 128, 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32
    e = np.power(np.clip(code, 0, 1), 1 / m2)
    return 10000.0 * np.power(np.maximum(e - c1, 0) / (c2 - c3 * e), 1 / m1)


_BT2020_TO_709 = np.array([[1.660491, -0.587641, -0.072850], [-0.124550, 1.132900, -0.008349],
                           [-0.018151, -0.100579, 1.118730]], np.float32)


_PREVIEW_WHITE = 1000.0 / 203.0


def _preview_tables() -> tuple:
    """PQ code to linear light relative to 203 nit, then linear (0..white, 16 bit steps) to tone mapped sRGB."""
    decode = pq_to_nits(np.arange(1024) / 1023.0).astype(np.float32) / 203.0
    linear = np.arange(65536) / 65535.0 * _PREVIEW_WHITE
    mapped = np.clip(linear * (1 + linear / (_PREVIEW_WHITE ** 2)) / (1 + linear), 0, 1)
    srgb = np.where(mapped <= 0.0031308, mapped * 12.92, 1.055 * np.power(mapped, 1 / 2.4) - 0.055)
    return decode, np.rint(srgb * 255).astype(np.uint8)


_PREVIEW_TABLES = _preview_tables()


def preview8(frame: np.ndarray, hdr: bool) -> np.ndarray:
    """8-bit sRGB for viewing. SDR passes through. HDR10 is tone mapped with one fixed curve for every
    condition (203 nit reference white, extended Reinhard up to 1000 nit): a preview, not HDR evidence."""
    if not hdr:
        return frame.astype(np.uint8)
    decode, encode = _PREVIEW_TABLES

    def strip(first, rows):
        linear = decode[frame[first:first + rows]] @ _BT2020_TO_709.T
        scaled = np.clip(linear * np.float32(65535.0 / _PREVIEW_WHITE), 0, 65535) + np.float32(0.5)
        return encode[scaled.astype(np.uint16)]

    return _in_strips(frame.shape[0], strip)


def luma(frame: np.ndarray, maxval: int, hdr: bool) -> np.ndarray:
    k = (0.2627, 0.6780, 0.0593) if hdr else (0.2126, 0.7152, 0.0722)
    f = frame.astype(np.float32) / maxval
    return f[..., 0] * k[0] + f[..., 1] * k[1] + f[..., 2] * k[2]


def detail_energy(y: np.ndarray) -> float:
    """Mean absolute Laplacian. Descriptive only: ringing and noise raise it as much as real detail."""
    lap = 4 * y[1:-1, 1:-1] - y[:-2, 1:-1] - y[2:, 1:-1] - y[1:-1, :-2] - y[1:-1, 2:]
    return float(np.abs(lap).mean())


def stall_share(changes: list, moving: float = 0.001) -> float | None:
    """Share of consecutive output frames that barely move although the window is moving (judder). None for a still
    window. It measures cadence only: a ghosted or warped in-between frame counts as movement."""
    if not changes:
        return None
    typical = float(np.percentile(changes, 75))
    if typical < moving:
        return None
    return round(sum(c < 0.25 * typical for c in changes) / len(changes), 4)


def psnr(a: np.ndarray, b: np.ndarray, maxval: int) -> float:
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    return 99.0 if mse == 0 else 10 * math.log10(maxval * maxval / mse)


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Block SSIM (8x8, non-overlapping) on luma in 0..1."""
    h, w = (a.shape[0] // 8) * 8, (a.shape[1] // 8) * 8
    blocks = lambda v: v[:h, :w].reshape(h // 8, 8, w // 8, 8).swapaxes(1, 2).reshape(-1, 64)
    x, y = blocks(a.astype(np.float64)), blocks(b.astype(np.float64))
    mx, my = x.mean(1), y.mean(1)
    vx, vy = x.var(1), y.var(1)
    cov = ((x - mx[:, None]) * (y - my[:, None])).mean(1)
    c1, c2 = 0.01 ** 2, 0.03 ** 2
    return float((((2 * mx * my + c1) * (2 * cov + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))).mean())
