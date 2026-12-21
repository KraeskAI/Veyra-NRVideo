#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "bench"))
import amd_sr_feasibility as study  # noqa: E402
import sr_quality_metrics as m  # noqa: E402


def textured(h: int = 96, w: int = 128, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w]
    base = 128 + 80 * np.sin(x / 5.0) * np.cos(y / 7.0)
    base[:, w // 2:] = np.where(((x[:, w // 2:] // 8) + (y[:, w // 2:] // 8)) % 2 == 0, 30, 220)
    base += rng.normal(0, 2, size=base.shape)
    img = np.clip(np.stack([base, base * 0.9, base * 0.8, np.full_like(base, 255)], axis=2), 0, 255)
    return img.astype(np.uint8)


class SrQualityMetricsTest(unittest.TestCase):
    def test_identical_images_are_perfect(self):
        a = textured()
        s = m.score(a, a.copy())
        self.assertTrue(math.isinf(s["psnrDb"]))
        self.assertAlmostEqual(s["ssimLuma"], 1.0, places=9)
        self.assertAlmostEqual(s["gradientEnergyRatio"], 1.0, places=9)
        self.assertEqual(s["overshootFraction"], 0.0)

    def test_psnr_matches_closed_form(self):
        a = np.full((32, 32, 4), 100, dtype=np.uint8)
        b = a.copy()
        b[:, :, :3] += 5
        self.assertAlmostEqual(m.psnr(a, b), 10 * math.log10(255.0 ** 2 / 25.0), places=9)

    def test_alpha_is_ignored(self):
        a = textured()
        b = a.copy()
        b[:, :, 3] = 0
        self.assertTrue(math.isinf(m.psnr(a, b)))

    def test_blur_lowers_ssim_and_gradient_energy(self):
        a = textured()
        f = a.astype(np.float32)
        blurred = f.copy()
        blurred[:, 1:-1] = (f[:, :-2] + f[:, 1:-1] + f[:, 2:]) / 3.0
        blurred[1:-1] = (blurred[:-2] + blurred[1:-1] + blurred[2:]) / 3.0
        b = blurred.astype(np.uint8)
        self.assertLess(m.ssim_luma(a, b), 0.99)
        self.assertLess(m.gradient_energy_ratio(a, b), 1.0)

    def test_sharpen_overshoot_detected(self):
        a = np.zeros((40, 40, 4), dtype=np.uint8)
        a[:, 20:, :3] = 100
        a[:, :, 3] = 255
        b = a.copy()
        b[:, 19, :3] = 0
        b[:, 20, :3] = 160
        self.assertGreater(m.overshoot_fraction(a, b), 0.0)
        self.assertEqual(m.overshoot_fraction(a, a), 0.0)

    def test_shape_mismatch_raises(self):
        with self.assertRaises(ValueError):
            m.psnr(np.zeros((4, 4, 4), np.uint8), np.zeros((4, 5, 4), np.uint8))


class StudyReportTest(unittest.TestCase):
    def test_text_artifacts_use_lf_and_one_trailing_newline(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.md"
            study.write_text_lf(path, "a\nb\n\n\n")
            raw = path.read_bytes()
            self.assertEqual(raw, b"a\nb\n")
            self.assertNotIn(b"\r", raw)

    def test_markdown_renders_refused_and_scored_rows(self):
        a = textured()
        summary = {
            "generatedUtc": "2026-01-01T00:00:00Z", "gitHead": "abc", "adapter": "test gpu",
            "clips": [{"id": "c", "description": "d", "methods": [
                {"id": "ok", "kind": "k", "quality": m.score(a, a), "gpuMsP50": 0.5},
                {"id": "refused", "kind": "k", "note": "exit=1"}]}],
            "gates": [{"id": "g", "result": "r"}], "limits": ["l"],
        }
        text = study.render_markdown(summary)
        self.assertIn("| `ok` | k | inf |", text)
        self.assertIn("refused / failed: exit=1", text)


if __name__ == "__main__":
    unittest.main()
