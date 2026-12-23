# SPDX-License-Identifier: GPL-3.0-only
"""M14 context-aware motion research arms.

The first two classes need no GPU (the compile case needs dxc). The GPU class needs VEYRA_M14_SCRATCH, a
directory already laid out by `m14_context.py build`, and runs the real AMD VFG Medium route.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "eval"))

import m12_quality as m12  # noqa: E402
import m13_motion as m13  # noqa: E402
import m14_context as m14  # noqa: E402

SCRATCH = os.environ.get("VEYRA_M14_SCRATCH")


class KnownMotionScenes(unittest.TestCase):
    """Each region's reference must move by exactly the vector the scores call true."""

    def test_new_scene_regions_move_by_their_stated_vector(self):
        for name in ("framed", "framed-large", "framed-independent", "parallax"):
            picture, regions = m14.SCENES[name]
            before, after = picture(1), picture(2)
            for region, (mask, (dx, dy)) in regions(1, 1).items():
                moved = np.roll(before, (int(dy), int(dx)), (0, 1))
                if region == "near-front":  # ring around the object: drop what it covers in the next picture
                    left, top, width, height, speed = m14.FRONT
                    mask = mask & ~np.roll(m14.inside(left + 2 * speed, top, width, height, -2), -int(dx), 1)
                y, x = np.nonzero(mask)
                keep = (x + int(dx) >= 0) & (x + int(dx) < m12.W)
                y, x = y[keep], x[keep] + int(dx)
                # near-front pixels can be covered in the next picture: allow that share
                self.assertLess(float((np.abs(moved[y, x] - after[y, x]) > 20).mean()), 0.06, (name, region))


@unittest.skipUnless(m12.DXC.is_file(), "dxc is not installed")
class Shader(unittest.TestCase):
    def test_context_shader_compiles(self):
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run([str(m12.DXC), "-T", "cs_6_0", "-E", "main", "-O3", "-Fo",
                                     str(Path(temp) / "out.dxil"),
                                     str(ROOT / "shaders/VfgAmdMedContextMotion.hlsl")],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipUnless(SCRATCH, "set VEYRA_M14_SCRATCH to run the real GPU route")
class GpuRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = Path(SCRATCH)
        m14.synth(cls.scratch, 4, ["off", "c2f", "two-sided", "noprop", "wrong-anchor"],
                  ["raw-c2f", "used-c2f", "raw-noprop", "raw-wrong-anchor"], "test.json",
                  ["framed", "mesh-alias", "parallax", "hud-text", "mesh-coarse"])
        cls.result = json.loads((cls.scratch / "test.json").read_text(encoding="utf-8"))

    def vec(self, scene, region, arm):
        return self.result["vectors"][scene][region][arm]

    def mae(self, scene, region, arm):
        return self.result["scenes"][scene][region][arm]["mae"]

    def test_disabled_route_equals_donor_and_real_pictures_and_cadence_stay(self):
        self.assertTrue(self.result["offEqualsDonor"])
        self.assertTrue(all(self.result["realPicturesIdentical"].values()))
        outputs = self.result["outputs"]
        self.assertEqual(outputs["generated"], 2 * outputs["real"])

    def test_propagation_recovers_the_periodic_interior_from_its_frame(self):
        self.assertGreater(self.vec("framed", "interior", "raw-c2f")["within2px"], 0.95)
        self.assertGreater(self.vec("framed", "interior", "raw-c2f")["flag"], 0.95)  # anchor supported
        self.assertLess(self.vec("framed", "interior", "raw-noprop")["within2px"], 0.3)

    def test_two_surfaces_keep_their_own_motion(self):
        self.assertGreater(self.vec("parallax", "interior", "raw-c2f")["within2px"], 0.9)
        self.assertGreater(self.vec("parallax", "other", "raw-c2f")["within2px"], 0.9)

    def test_wrong_anchors_drive_the_ambiguous_interior(self):
        # one weave period beyond the truth: photometrically as good, so only the context decides
        self.assertAlmostEqual(self.vec("framed", "interior", "raw-wrong-anchor")["medianVx"], 27, delta=2)

    def test_weave_without_any_anchor_keeps_the_model_output(self):
        self.assertEqual(self.vec("mesh-alias", "all", "used-c2f")["flag"], 0.0)
        for arm in ("c2f", "noprop", "wrong-anchor"):
            self.assertEqual(self.mae("mesh-alias", "whole", arm), self.mae("mesh-alias", "whole", "off"))

    def test_two_sided_variant_spares_static_text_and_still_repairs_the_coarse_mesh(self):
        self.assertLess(self.mae("hud-text", "text", "two-sided"), self.mae("hud-text", "text", "off") + 1.0)
        self.assertLess(self.mae("mesh-coarse", "all", "two-sided"), self.mae("mesh-coarse", "all", "off") - 2.0)

    def test_detected_cut_emits_no_blend(self):
        cut = self.scratch / "synth" / "cut30.mkv"
        if not cut.is_file():
            m12.write_video(cut, (m12.noise(21, 16, 80, 200) if n < 4 else m12.noise(22, 48, 500, 800)
                                  for n in range(8)), m12.W, m12.H, 30)
        digests = set()
        for arm in ("off", "c2f"):
            entries = m13.run(self.scratch, arm, cut, self.scratch / "runs" / "cut" / arm, m13.FG, 1, 7,
                              holds_expected=True)
            self.assertEqual(sum(e["kind"] == "generated" and m12.pair_end(e) == 4 for e in entries), 0)
            digests.add(tuple((e["pts100ns"], e["kind"]) for e in entries))
            m12.drop_raw(self.scratch / "runs" / "cut" / arm)
        self.assertEqual(len(digests), 1)


if __name__ == "__main__":
    unittest.main()
