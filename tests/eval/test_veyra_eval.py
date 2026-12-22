# SPDX-License-Identifier: GPL-3.0-only
"""Harness tests. Needs numpy and ffmpeg; no GPU and no console. Also runs under python -I.

    python tests/eval/test_veyra_eval.py

Optional: VEYRA_PRESENT_SCALING_TESTS=<veyra_present_scaling_tests.exe> also compares the present model with the
real PresentBlit shader on the GPU."""

import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "eval"))

import numpy as np

import eval_draw as draw
import eval_media as media
import eval_review as review
import veyra_eval as harness

MATRIX = Path(harness.__file__).with_name("matrix.json")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def reference_magnify(frame, dst_w, dst_h):
    """Texel-by-texel transcription of MagnifySample in PresentBlit.hlsl."""
    src_h, src_w = frame.shape[:2]
    out = np.zeros((dst_h, dst_w, 3))

    def weights(t):
        return [-0.5 * t + t * t - 0.5 * t ** 3, 1 - 2.5 * t * t + 1.5 * t ** 3,
                0.5 * t + 2 * t * t - 1.5 * t ** 3, -0.5 * t * t + 0.5 * t ** 3]

    for j in range(dst_h):
        for i in range(dst_w):
            px, py = (i + 0.5) / dst_w * src_w - 0.5, (j + 0.5) / dst_h * src_h - 0.5
            bx, by = math.floor(px), math.floor(py)
            wx, wy = weights(px - bx), weights(py - by)
            total, inner = np.zeros(3), []
            for y in range(4):
                for x in range(4):
                    s = frame[min(max(by + y - 1, 0), src_h - 1), min(max(bx + x - 1, 0), src_w - 1)].astype(float)
                    total += s * wx[x] * wy[y]
                    if x in (1, 2) and y in (1, 2):
                        inner.append(s)
            out[j, i] = np.clip(total, np.min(inner, axis=0), np.max(inner, axis=0))
    return out


def noise(h, w, maxval, seed=3):
    return np.random.default_rng(seed).integers(0, maxval + 1, (h, w, 3)).astype(np.uint16)


class PresentModel(unittest.TestCase):
    def test_same_size_is_exact(self):
        frame = noise(36, 64, 1023)
        self.assertTrue(np.array_equal(media.present(frame, 64, 36, 1023), frame))

    def test_magnify_matches_texel_transcription(self):
        frame = noise(18, 32, 255)
        got = media.present(frame, 48, 27, 255).astype(float)
        self.assertLessEqual(np.abs(got - reference_magnify(frame, 48, 27)).max(), 0.51)

    def test_flat_stays_flat_in_both_directions(self):
        frame = np.full((36, 64, 3), 700, np.uint16)
        for size in ((96, 54), (32, 18), (20, 11)):
            shown = media.present(frame, *size, 1023)
            left, top, w, h = media.fit_rect(64, 36, *size)
            self.assertTrue(np.all(shown[top:top + h, left:left + w] == 700), size)

    def test_roi_equals_crop_of_full_picture(self):
        frame = noise(54, 96, 1023)
        for size in ((144, 81), (64, 36), (96, 54), (200, 200)):
            full = media.present(frame, *size, 1023)
            roi = (size[0] // 3, size[1] // 4, size[0] // 2, size[1] // 2)
            x, y, w, h = roi
            self.assertTrue(np.array_equal(media.present(frame, *size, 1023, roi), full[y:y + h, x:x + w]), size)

    def test_letterbox_is_black(self):
        shown = media.present(np.full((10, 40, 3), 200, np.uint16), 40, 40, 255)
        self.assertEqual(int(shown[:15].max()), 0)
        self.assertEqual(int(shown[15:25].min()), 200)

    def test_shrink_removes_detail_above_the_window_nyquist(self):
        stripes = np.zeros((64, 64, 3), np.uint16)
        stripes[:, ::2] = 1023  # one-texel stripes cannot be shown at half size
        shown = media.present(stripes, 32, 32, 1023).astype(float)
        self.assertLess(shown[:, 4:-4].std(), 40)

    @unittest.skipUnless(os.environ.get("VEYRA_PRESENT_SCALING_TESTS"), "needs the built GPU present test")
    def test_model_matches_the_real_shader(self):
        exe = Path(os.environ["VEYRA_PRESENT_SCALING_TESTS"])
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            # Smooth structure plus noise, in 10-bit code steps, so both filters are exercised.
            yy, xx = np.mgrid[0:270, 0:480]
            base = (0.5 + 0.35 * np.sin(xx * 0.9) * np.cos(yy * 0.7))[..., None] * 1023
            frame = np.clip(base + np.random.default_rng(5).normal(0, 60, (270, 480, 3)), 0, 1023).astype(np.uint16)
            rgba = np.ones((270, 480, 4), np.float32)
            rgba[..., :3] = frame.astype(np.float32) / 1023.0
            (tmp / "in.raw").write_bytes(b"VRAW" + struct.pack("<ii", 480, 270) + rgba.tobytes())
            sizes = [(640, 360), (960, 540), (320, 180)]
            args = [str(exe), "--image", str(tmp / "in.raw"), "--out", str(tmp)]
            for w, h in sizes:
                args += ["--size", f"{w}x{h}"]
            subprocess.run(args, check=True, cwd=exe.parent, capture_output=True)
            for w, h in sizes:
                data = (tmp / f"in-{w}x{h}-new.raw").read_bytes()
                gpu = np.frombuffer(data, np.float32, offset=12).reshape(h, w, 4)[..., :3] * 1023.0
                model = media.present(frame, w, h, 1023).astype(np.float32)
                diff = np.abs(np.clip(gpu, 0, 1023) - model)
                print(f"present model vs PresentBlit {w}x{h}: max={diff.max():.2f} p99={np.percentile(diff, 99):.2f} "
                      f"mean={diff.mean():.3f} (10-bit codes)")
                self.assertLess(np.percentile(diff, 99), 2.5, (w, h))
                self.assertLess(diff.max(), 8.0, (w, h))


class FrameIo(unittest.TestCase):
    def test_packed_formats(self):
        word = (100 | (200 << 10) | (1023 << 20) | (3 << 30)).to_bytes(4, "little")
        got = media.decode_dumped(word, {"width": 1, "height": 1, "format": "R10G10B10A2_UNORM"})
        self.assertEqual(got.tolist(), [[[100, 200, 1023]]])
        got = media.decode_dumped(bytes([1, 2, 3, 255]), {"width": 1, "height": 1, "format": "R8G8B8A8_UNORM"})
        self.assertEqual(got.tolist(), [[[1, 2, 3]]])

    def test_lossless_store_round_trip(self):
        for maxval, hdr in ((1023, True), (255, False)):
            with tempfile.TemporaryDirectory() as tmp:
                frames = [noise(36, 64, maxval, seed) for seed in range(3)]
                writer = media.LosslessWriter(Path(tmp) / "f.mkv", 64, 36, maxval, Fraction(30), hdr)
                for f in frames:
                    writer.write(f)
                writer.close()
                reader = media.LosslessReader(Path(tmp) / "f.mkv", 64, 36, maxval)
                for i, f in enumerate(frames):
                    self.assertTrue(np.array_equal(reader.frame(i), f), (maxval, i))
                self.assertRaises(media.MediaError, reader.frame, 3)
                reader.close()

    def test_hdr_preview_is_monotonic_and_sdr_passes_through(self):
        ramp = np.repeat(np.arange(0, 1024, 16, dtype=np.uint16)[None, :, None], 3, axis=2)
        shown = media.preview8(ramp, True)[0, :, 0].astype(int)
        self.assertTrue(np.all(np.diff(shown) >= 0))
        self.assertEqual(shown[0], 0)
        self.assertGreater(shown[-1], 250)
        sdr = noise(4, 4, 255)
        self.assertTrue(np.array_equal(media.preview8(sdr, False), sdr))


class Drawing(unittest.TestCase):
    def test_png_holds_exactly_the_pixels_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            picture = noise(23, 41, 255).astype(np.uint8)
            path = Path(tmp) / "p.png"
            draw.save_png(path, picture)
            back = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt",
                                   "rgb24", "-"], check=True, capture_output=True).stdout
            self.assertEqual(back, picture.tobytes())

    def test_label_text_is_legible_and_cut_at_the_edge(self):
        printable = [chr(c) for c in range(0x21, 0x7F)]
        self.assertEqual(len({draw.glyph(c).tobytes() for c in printable}), len(printable))  # no two look alike
        self.assertFalse(draw.glyph(" ").any())
        self.assertEqual(draw.glyph("\u9879").tobytes(), draw.glyph("?").tobytes())
        self.assertGreater(int((draw.text_bar(200, 28, "NIS 1440p") > 200).sum()), 100)
        narrow = draw.text_bar(30, 28, "a long condition label")
        self.assertEqual(narrow.shape, (28, 30, 3))


class Intake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=2", "-f", "lavfi", "-i", "sine=duration=2",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", root / "sdr.mp4")
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60:duration=1", "-vf",
               "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv",
               "-c:v", "libvpx-vp9", "-b:v", "500k", root / "hdr.webm")
        (root / "garbage.mp4").write_bytes(os.urandom(4096))
        (root / "empty.mp4").write_bytes(b"")
        data = (root / "sdr.mp4").read_bytes()
        (root / "truncated.mp4").write_bytes(data[:len(data) // 2])
        stream = root / "damaged.webm"
        hdr = bytearray((root / "hdr.webm").read_bytes())
        hdr[len(hdr) // 3:len(hdr) // 3 * 2] = os.urandom(len(hdr) // 3 * 2 - len(hdr) // 3)
        stream.write_bytes(bytes(hdr))
        (root / "notes.txt").write_text("not a clip")
        cls.root = root

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_provenance_without_ground_truth(self):
        sdr = media.probe(self.root / "sdr.mp4", "ps-app")
        self.assertEqual((sdr["codec"], sdr["width"], sdr["fps"], sdr["frames"], sdr["hdr"]),
                         ("h264", 320, [30, 1], 60, False))
        self.assertEqual(sdr["audioStreams"], 1)
        self.assertFalse(sdr["groundTruth"])
        self.assertIn("not ground truth", sdr["sourceClass"])
        hdr = media.probe(self.root / "hdr.webm", "ps5-usb")
        self.assertEqual((hdr["codec"], hdr["hdr"], hdr["bitDepth"], hdr["colorTransfer"], hdr["fps"]),
                         ("vp9", True, 10, "smpte2084", [60, 1]))

    def test_corrupt_inputs_are_rejected(self):
        for name in ("garbage.mp4", "empty.mp4", "truncated.mp4", "damaged.webm"):
            self.assertRaises(media.MediaError, media.probe, self.root / name)

    def test_folder_filter_and_sort(self):
        files = media.expand_inputs([self.root], match="*.mp4")
        listing = media.catalog(files, "unspecified")
        self.assertEqual([e["name"] for e in listing["inputs"]], ["sdr.mp4"])
        self.assertEqual(len(listing["rejected"]), 3)
        listing = media.catalog(media.expand_inputs([self.root]), "unspecified", sort="duration", reverse=True)
        self.assertEqual([e["name"] for e in listing["inputs"]], ["sdr.mp4", "hdr.webm"])
        only_hdr = media.catalog(media.expand_inputs([self.root]), "unspecified", hdr="hdr")
        self.assertEqual([e["name"] for e in only_hdr["inputs"]], ["hdr.webm"])

    def test_intake_command_reports_rejections(self):
        out = self.root / "catalog.json"
        code = harness.main(["intake", "--inputs", str(self.root), "--out", str(out)])
        self.assertEqual(code, 1)
        self.assertEqual(len(json.loads(out.read_text())["rejected"]), 4)
        self.assertEqual(harness.main(["intake", "--inputs", str(self.root / "sdr.mp4")]), 0)


class Segments(unittest.TestCase):
    def features(self):
        n = 300
        f = {k: np.full(n, 100.0) for k in ("mean", "peak", "diff", "detail")}
        f["diff"][:] = 1.0
        f["diff"][150] = 90.0            # one cut
        f["diff"][200:260] = 9.0         # a pan
        f["mean"][40:100] = 10.0         # a dark stretch
        f["peak"][260:] = 250.0
        f["detail"][0:40] = 500.0
        return f

    def test_picks_are_deterministic_and_cover_the_cases(self):
        picked = media.pick_segments(self.features(), 40, 5)
        self.assertEqual(picked, media.pick_segments(self.features(), 40, 5))
        by = {s["label"]: s["start"] for s in picked}
        self.assertEqual(set(by), {"cut", "motion", "detail", "dark", "highlights"})
        self.assertEqual(media.cut_frames(self.features()), [150])
        self.assertTrue(by["cut"] <= 150 < by["cut"] + 40)
        self.assertTrue(200 <= by["motion"] < 260)
        self.assertEqual(by["detail"], 0)
        self.assertTrue(40 <= by["dark"] < 100)
        self.assertGreaterEqual(by["highlights"], 240)

    def test_doubled_pictures_are_recognised(self):
        doubled = np.array([0.0] + [0.02, 6.0] * 30)
        self.assertEqual(media.duplicate_step(doubled), 2)
        self.assertEqual(media.duplicate_step(np.array([0.0] + [5.0, 6.0] * 30)), 1)
        self.assertEqual(media.duplicate_step(np.zeros(60)), 1)  # a still picture is not a cadence

    def test_short_clip_and_limit(self):
        f = {k: v[:20] for k, v in self.features().items()}
        picked = media.pick_segments(f, 60, 2)
        self.assertTrue(picked and all(s["start"] == 0 and s["frames"] == 20 for s in picked))
        self.assertEqual(len(media.pick_segments(self.features(), 40, 2)), 2)


class Matrix(unittest.TestCase):
    def test_shipped_matrix(self):
        matrix, chosen = harness.load_matrix(MATRIX, ["isolation", "combo", "fg"], None)
        ids = [c["id"] for c in chosen]
        self.assertEqual(matrix["output"], {"width": 2560, "height": 1440})
        for wanted in ("bypass", "sr-nis", "sr-fsr31", "sr-fsr4", "restore-050", "restore-100", "hdr-030", "hdr-060",
                       "hdr-100", "sr-nis-descale", "exp-current", "daily-fg-med", "exp-fg-high"):
            self.assertIn(wanted, ids)
        self.assertNotIn("sr-nis-4k", ids)
        for c in matrix["conditions"]:
            for key in ("compare", "offTwin", "realFramesMatch"):
                if key in c:
                    self.assertIn(c[key], [x["id"] for x in matrix["conditions"]], (c["id"], key))
        isolation = [c for c in chosen if c["group"] == "isolation"]
        self.assertTrue(all("--fg" not in c["args"] for c in isolation))
        self.assertEqual(harness.multiplier_of(next(c for c in chosen if c["id"] == "exp-fg-med")["args"]), 3)

    def test_matrix_cannot_redirect_harness_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = json.loads(MATRIX.read_text())
            bad["conditions"][0]["args"] = ["--json-out", "C:\\elsewhere.json"]
            path = Path(tmp) / "m.json"
            path.write_text(json.dumps(bad))
            self.assertRaises(media.MediaError, harness.load_matrix, path, ["isolation"], None)
            self.assertRaises(media.MediaError, harness.load_matrix, MATRIX, [], ["no-such-cell"])


class Checks(unittest.TestCase):
    def record(self, identifier, digests):
        return {"id": identifier, "status": "ok",
                "frames": [{"kind": "real", "data": True, "sourceIndex": i, "rgbSha256": d} for i, d in enumerate(digests)]}

    def test_ineffective_stage_and_altered_real_frames_are_reported(self):
        records = [self.record("sr", "ab"), self.record("sr-restore", "ab"), self.record("fg", "ax")]
        chosen = [{"id": "sr-restore", "offTwin": "sr"}, {"id": "fg", "realFramesMatch": "sr"}]
        findings, failures = harness.cross_checks(records, chosen)
        self.assertEqual(len(findings), 1)
        self.assertIn("NO EFFECT", findings[0])
        self.assertEqual(len(failures), 1)
        self.assertIn("1/2", failures[0])


    def test_descale_without_a_verdict_is_not_reported_as_a_comparison(self):
        def finding(settled, width, height):
            record = self.record("d", "ab")
            record["bench"] = {"contentAware": {"descaleSettled": settled, "descaleWidth": width,
                                                "descaleHeight": height}}
            return harness.cross_checks([record], [{"id": "d", "descale": True}])[0][0]

        self.assertIn("NO VERDICT", finding(False, 0, 0))
        self.assertIn("left it alone", finding(True, 0, 0))
        self.assertIn("1280x720", finding(True, 1280, 720))

    def test_descale_gets_enough_warmup_where_the_clip_has_it(self):
        a = harness.parser().parse_args(["run", "--inputs", "x", "--bench", "b", "--out", "o", "--segments", "1", "8"])
        entry = {"fps": [30, 1], "frames": 600}
        stamps = [i / 30 for i in range(600)]
        self.assertEqual([w["warmup"] for w in harness.segment_windows(a, entry, stamps, None)], [30, 30])
        longer = harness.segment_windows(a, entry, stamps, None, harness.DESCALE_WARMUP_FRAMES)
        self.assertEqual([w["warmup"] for w in longer], [30, 120])  # the first one has only 30 frames before it


class Run(unittest.TestCase):
    def test_a_run_stopped_by_the_size_cap_still_reports_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=1", "-c:v", "libx264", "-pix_fmt",
                   "yuv420p", tmp / "clip.mp4")
            bench = tmp / harness.BENCH_NAME
            bench.write_bytes(b"never started: the cap is reached first")
            code = harness.main(["run", "--inputs", str(tmp / "clip.mp4"), "--bench", str(bench), "--out",
                                 str(tmp / "out"), "--max-gib", "0", "--allow-while-veyra-running"])
            self.assertEqual(code, 1)
            self.assertIn("INCOMPLETE", (tmp / "out" / "report.md").read_text(encoding="utf-8"))
            self.assertIn("INCOMPLETE", json.loads((tmp / "out" / "results.json").read_text())["stopped"])


    @unittest.skipUnless(os.name == "nt", "the stand-in benches are Windows batch files")
    def test_a_condition_with_its_own_bench_is_replayed_by_that_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=1", "-c:v", "libx264", "-pix_fmt",
                   "yuv420p", tmp / "clip.mp4")
            for name in ("shared", "patched"):
                (tmp / f"{name}.cmd").write_text(f"@echo answered by {name}\n@exit /b 5\n")
            matrix = {"schemaVersion": "VeyraEvalMatrix/1", "output": {"width": 640, "height": 360},
                      "baseline": "plain", "conditions": [
                          {"id": "plain", "group": "a", "label": "shared build", "args": []},
                          {"id": "fixed", "group": "a", "label": "patched build", "args": [],
                           "bench": str(tmp / "patched.cmd")}]}
            (tmp / "m.json").write_text(json.dumps(matrix))
            command = ["run", "--inputs", str(tmp / "clip.mp4"), "--bench", str(tmp / "shared.cmd"), "--matrix",
                       str(tmp / "m.json"), "--groups", "a", "--segments", "0:s", "--repeat", "",
                       "--out", str(tmp / "out"), "--allow-while-veyra-running"]
            harness.main(command)
            results = json.loads((tmp / "out" / "results.json").read_text())
            answered = {c["id"]: " ".join(c["problems"]) for c in results["inputs"][0]["segments"][0]["conditions"]}
            self.assertIn("answered by shared", answered["plain"])
            self.assertIn("answered by patched", answered["fixed"])
            self.assertEqual(list(results["conditionBenches"]), ["fixed"])
            (tmp / "patched.cmd").unlink()
            self.assertEqual(harness.main(command), 2)


class MetricControls(unittest.TestCase):
    """Deliberately bad pictures against a known synthetic reference: what each measure may be trusted to say."""

    def setUp(self):
        y, x = np.mgrid[0:128, 0:192].astype(np.float64)
        self.reference = np.clip(0.5 + 0.2 * np.sin(x / 2.1) * np.cos(y / 2.7) + 0.15 * ((x // 16 + y // 16) % 2)
                                 - 0.075, 0.0, 1.0)
        f = self.reference
        soft = (4 * f + np.roll(f, 1, 0) + np.roll(f, -1, 0) + np.roll(f, 1, 1) + np.roll(f, -1, 1)) / 8
        self.bad = {"blurred": soft, "oversharpened": np.clip(f + 2.5 * (f - soft), 0.0, 1.0),
                    "shifted": np.roll(f, 2, 1)}

    def test_reference_measures_reject_every_bad_picture(self):
        # The yardstick is a change nobody can see: one ten-bit code of dither.
        y, x = np.mgrid[0:128, 0:192]
        invisible = self.reference + ((x + y) % 2) / 1023
        self.assertEqual(media.psnr(self.reference, self.reference, 1), 99.0)
        for name, picture in self.bad.items():
            self.assertLess(media.psnr(self.reference, picture, 1), media.psnr(self.reference, invisible, 1) - 20, name)
            self.assertLess(media.ssim(self.reference, picture), media.ssim(self.reference, invisible), name)

    def test_detail_energy_rewards_oversharpening_so_it_cannot_rank_quality(self):
        energy = media.detail_energy(self.reference)
        self.assertGreater(media.detail_energy(self.bad["oversharpened"]), 1.2 * energy)
        self.assertLess(media.detail_energy(self.bad["blurred"]), energy)


class Review(unittest.TestCase):
    def test_blind_clips_show_the_sides_the_key_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            def record(identifier, level):
                writer = media.LosslessWriter(tmp / f"{identifier}.mkv", 192, 108, 255, Fraction(30), False)
                frames = []
                for i in range(4):
                    writer.write(np.full((108, 192, 3), level, np.uint16))
                    frames.append({"data": True, "kind": "real", "sourceIndex": i, "pts100ns": i * 333333,
                                   "storeIndex": i})
                writer.close()
                return {"id": identifier, "label": identifier, "status": "ok", "maxval": 255, "multiplier": 1,
                        "width": 192, "height": 108, "store": f"{identifier}.mkv", "frames": frames}

            records = [record("dark", 40), record("light", 200)]
            rois = {"one": (0, 0, 64, 36)}
            seen = set()
            for seed in range(1, 5):
                folder = tmp / f"review{seed}"
                review.build(tmp, folder, records, [("dark", "light")], (192, 108), Fraction(30), False, seed, rois,
                             [])
                key = json.loads((folder / "blind_key.json").read_text())["pairs"][0]
                for path, left in ((folder / "ab_dark__light.mp4", "dark"), (folder / "blind" / "pair01.mp4", key["X"])):
                    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-frames:v", "1",
                                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], check=True,
                                         capture_output=True).stdout
                    picture = np.frombuffer(raw, np.uint8).reshape(review.BAR + 72, 4 * 64 + 4)
                    halves = picture[review.BAR + 36, 60], picture[review.BAR + 36, 196]
                    self.assertEqual(halves[0] < halves[1], left == "dark", (seed, path.name, halves))
                seen.add(key["X"])
            self.assertEqual(seen, {"dark", "light"})
            # The sheet sets both conditions side by side: a 640x360 thumbnail under a label bar each.
            sheet = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(folder / "sheet_full.png"), "-f",
                                    "rawvideo", "-pix_fmt", "gray", "-"], check=True, capture_output=True).stdout
            picture = np.frombuffer(sheet, np.uint8).reshape(review.BAR + 360, 3 * 640)
            self.assertLess(int(picture[-1, 320]), int(picture[-1, 960]))


class Tools(unittest.TestCase):
    def test_stage_runtime_copies_only_runtime_files_into_a_bench(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            donor, bench = tmp / "donor", tmp / "bench"
            (donor / "runtime" / "amd-vfg").mkdir(parents=True)
            (donor / "runtime" / "amd-vfg" / "a.dll").write_bytes(b"a")
            bench.mkdir()
            args = ["stage-runtime", "--bench-dir", str(bench), "--donor", str(donor)]
            self.assertEqual(harness.main(args), 2)  # not a bench directory
            (bench / harness.BENCH_NAME).write_bytes(b"x")
            self.assertEqual(harness.main(args), 0)
            self.assertEqual((bench / "runtime" / "amd-vfg" / "a.dll").read_bytes(), b"a")
            self.assertEqual(harness.main(["stage-runtime", "--bench-dir", str(bench), "--donor", str(tmp)]), 2)

    def test_redirected_output_survives_paths_outside_the_code_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "\u9879\u76ee"
            folder.mkdir()
            (folder / "broken.mp4").write_bytes(b"")
            result = subprocess.run([sys.executable, harness.__file__, "intake", "--inputs", str(folder),
                                     "--out", str(folder / "catalog.json")], capture_output=True,
                                    env={**os.environ, "PYTHONIOENCODING": "cp1252"})
            self.assertEqual(result.returncode, 1, result.stderr.decode(errors="replace"))
            self.assertIn("\u9879\u76ee", result.stdout.decode("utf-8"))
            self.assertTrue((folder / "catalog.json").is_file())

    def test_incomplete_recording_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(harness.main(["convert-capture", tmp, str(Path(tmp) / "o.mkv")]), 1)

    def test_recording_converts_to_a_replayable_file_or_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            def session(name, bframes):
                folder = tmp / name
                folder.mkdir()
                stream = folder / "stream.h264"
                ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=1", "-c:v", "libx264", "-bf",
                       bframes, "-pix_fmt", "yuv420p", "-f", "h264", stream)
                (folder / "summary.json").write_text(json.dumps(
                    {"schemaVersion": "VeyraStreamCapture/1", "codec": "h264", "bytes": stream.stat().st_size}))
                (folder / "index.jsonl").write_text("".join(json.dumps(
                    {"kind": "picture", "arrivalRel100ns": i * 333333, "afterGap": False}) + "\n" for i in range(30)))
                return folder

            good = tmp / "good.mkv"
            self.assertEqual(harness.main(["convert-capture", str(session("low-delay", 0)), str(good)]), 0)
            entry = media.probe(good, "remoteplay-capture")
            self.assertEqual((entry["frames"], entry["fps"]), (30, [30, 1]))
            self.assertEqual(json.loads(good.with_suffix(".capture.json").read_text())["video"]["name"], "good.mkv")
            before = good.read_bytes()
            self.assertEqual(harness.main(["convert-capture", str(tmp / "low-delay"), str(good)]), 1)
            self.assertEqual(good.read_bytes(), before)
            bad = tmp / "bad.mkv"
            self.assertEqual(harness.main(["convert-capture", str(session("reordered", 3)), str(bad)]), 1)
            self.assertFalse(bad.exists())
            self.assertEqual(sorted(p.name for p in tmp.iterdir()),
                             ["good.capture.json", "good.mkv", "low-delay", "reordered"])

    def test_timeline_holds_the_last_frame_at_the_lower_rate(self):
        def stream(multiplier, entries):
            s = review.Stream.__new__(review.Stream)
            s.multiplier, s.entries = multiplier, entries
            return s

        def entry(pts, kind, index, store):
            return {"pts100ns": pts, "kind": kind, "sourceIndex": index, "storeIndex": store}

        slow = stream(1, [entry(0, "real", 0, 0), entry(300000, "real", 1, 1)])
        fast = stream(3, [entry(0, "real", 0, 0), entry(100000, "generated", 1, 1), entry(200000, "generated", 1, 2),
                          entry(300000, "real", 1, 3)])
        slots, tolerance, multiplier = review.timeline([slow, fast], Fraction(100, 3))
        self.assertEqual((len(slots), multiplier), (4, 3))
        self.assertEqual([slow.at(t, tolerance)["storeIndex"] for t in slots], [0, 0, 0, 1])
        self.assertEqual([fast.at(t, tolerance)["storeIndex"] for t in slots], [0, 1, 2, 3])
        # A strip that starts inside a hold must say so in its first cell.
        self.assertEqual([m for _, m in review.slot_frames(slow, slots, 1, 3, tolerance)], ["-", "-", "R"])
        self.assertEqual([m for _, m in review.slot_frames(fast, slots, 0, 4, tolerance)], ["R", "G", "G", "R"])



class Cadence(unittest.TestCase):
    def test_a_stall_every_other_picture_is_reported_and_even_motion_is_not(self):
        even = [0.010, 0.011, 0.0095, 0.0105] * 6
        # 3x frame generation over a picture that repeats: three outputs stand still, three move.
        repeated = [0.0001, 0.0002, 0.0001, 0.010, 0.011, 0.010] * 4
        self.assertEqual(media.stall_share(even), 0.0)
        self.assertEqual(media.stall_share(repeated), 0.5)

    def test_a_still_window_has_no_cadence_to_judge(self):
        self.assertIsNone(media.stall_share([0.0, 0.0002, 0.0001] * 5))
        self.assertIsNone(media.stall_share([]))

    def test_arms_with_different_output_rates_share_one_grid(self):
        def stream(multiplier, step_100ns, count):
            s = review.Stream.__new__(review.Stream)
            s.multiplier = multiplier
            s.entries = [{"pts100ns": i * step_100ns, "kind": "real", "sourceIndex": i, "storeIndex": i}
                         for i in range(count)]
            return s

        # 60 fps source frames, a 90 fps arm (3x over every second picture) and a 180 fps arm.
        for arms, expected in (((1, 1.5), 3), ((3, 3.0), 3), ((1.5, 1.5), 1.5)):
            streams = [stream(m, round(1e7 / (60 * m)), int(6 * m) + 1) for m in arms]
            slots, _, multiplier = review.timeline(streams, Fraction(60))
            self.assertEqual(multiplier, expected, arms)
            self.assertAlmostEqual(slots[1] - slots[0], 1e7 / (60 * expected), delta=1)


class SampledArm(unittest.TestCase):
    """An arm with "sourceStep" 2 must come out on the full-rate arm's picture numbers and times. Only the bench
    executable is replaced: the stand-in decodes whatever file it is handed, so identity is shown by pixels."""

    FPS = 60

    def fake_bench(self, bench, source, work, args, start, warmup, frames, dump_bytes, label):
        work.mkdir(parents=True, exist_ok=True)
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-fps_mode", "passthrough", "-f",
                              "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True, check=True).stdout
        pictures = [raw[i:i + 64 * 36 * 4] for i in range(0, len(raw), 64 * 36 * 4)]
        stamps = harness.frame_stamps(source)
        first = next(i for i, t in enumerate(stamps) if t >= start) + warmup
        multiplier = harness.multiplier_of(args)
        lines, offset = [], 0
        with open(work / "frames.raw", "wb") as out:
            def emit(data, kind, index, subframe, seconds):
                nonlocal offset
                out.write(data)
                lines.append(json.dumps({"data": True, "width": 64, "height": 36, "format": "R8G8B8A8_UNORM",
                                         "offset": offset, "bytes": len(data), "kind": kind, "sourceIndex": index,
                                         "subframe": subframe, "pts100ns": int(round(seconds * 1e7))}))
                offset += len(data)

            for index in range(frames):
                at = first + index
                for k in range(1, multiplier):
                    seconds = stamps[at - 1] + (stamps[at] - stamps[at - 1]) * k / multiplier
                    emit(pictures[at - 1], "generated", index, k, seconds)
                emit(pictures[at], "real", index, 0, stamps[at])
        (work / "frames.jsonl").write_text("\n".join(lines))
        report = {"config": {"srEnabled": False, "fgEnabled": multiplier > 1, "hdrOutput": False},
                  "contentAware": {"compressionRestoreEnabled": False, "hdrDetailRestoreEnabled": False,
                                   "descaleEnabled": False},
                  "adapter": {}, "verification": {},
                  "gpuTimeMs": {"graphSpan": {"median": 0.0}, "fgBatch": {"median": 0.0}}}
        return {"exitCode": 0, "report": report, "command": [], "wallSeconds": 0.0}

    def test_sampled_arm_matches_the_full_rate_arm_picture_for_picture(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            clip = tmp / "clip.mkv"
            ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=64x36:rate={self.FPS}", "-frames:v", 24, "-c:v", "ffv1",
                   "-pix_fmt", "yuv420p", clip)
            entry = media.probe(clip, "synthetic")
            stamps = harness.frame_stamps(clip)
            window = {"firstFrame": 8, "warmup": 8, "frames": 12, "startSeconds": 0.0}
            plain = {"id": "full", "label": "full", "args": []}
            sampled = {"id": "half", "label": "half", "args": ["--fg", "vfg-med", "--fg-mult", "6"], "sourceStep": 2}
            original = harness.run_bench
            harness.run_bench = self.fake_bench
            try:
                full = harness.run_arm(Path("bench"), entry, stamps, tmp, plain, window, False)
                half = harness.run_arm(Path("bench"), entry, stamps, tmp, sampled, window, False)
            finally:
                harness.run_bench = original
            self.assertEqual((full["status"], half["status"]), ("ok", "ok"), (full["problems"], half["problems"]))
            reals = [f for f in half["frames"] if f["kind"] == "real"]
            self.assertEqual([f["sourceIndex"] for f in reals], [0, 2, 4, 6, 8, 10])
            self.assertEqual(harness.compare_real(half, full), {"compared": 6, "identical": 6})
            times = {f["sourceIndex"]: f["pts100ns"] for f in full["frames"]}
            for f in reals:
                self.assertAlmostEqual(f["pts100ns"], times[f["sourceIndex"]], delta=15000, msg=f["sourceIndex"])
            # 6x over every second picture is three output slots per source picture: the 180 Hz grid.
            self.assertEqual(half["multiplier"], 3)
            slots = [f["pts100ns"] for f in half["frames"]]
            self.assertTrue(all(abs((b - a) - 1e7 / 180) < 15000 for a, b in zip(slots[5:], slots[6:])))


if __name__ == "__main__":
    unittest.main(verbosity=2)
