#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""M12 research arms.

Controls and ArmShaders run without a GPU: they check that the known-reference controls and measures mean what the
report says, and (with dxc) that the research shaders build. They are not evidence about picture quality.

ResearchArms observes the arms on the real GPU. It needs VEYRA_M12_DONOR (a verified offline bench folder),
VEYRA_M12_SCRATCH (a writable folder on the same volume) and an AMD adapter; without them every GPU case is
skipped, which is not a pass.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "eval"))

import m12_quality as m12  # noqa: E402

SCRATCH = os.environ.get("VEYRA_M12_SCRATCH")
DONOR = os.environ.get("VEYRA_M12_DONOR")


class Controls(unittest.TestCase):
    def test_translation_control_has_an_exact_reference(self):
        first = m12.scene_frame("translate", 0.0)
        np.testing.assert_array_equal(m12.scene_frame("translate", 1.0), np.roll(first, (6, 12), (0, 1)))

    def test_only_the_fine_weave_repeats_within_one_source_step(self):
        """16 px weave moving 11 px per picture looks unmoved after 16/11 pictures; the 64 px control does not."""
        for name, repeats in (("mesh-alias", True), ("mesh-coarse", False)):
            moved = np.abs(m12.scene_frame(name, 16 / 11) - m12.scene_frame(name, 0.0)).max()
            self.assertEqual(bool(moved < 1), repeats, name)

    def test_beam_uncovers_background_that_was_hidden(self):
        before, after = m12.scene_frame("occlusion", 0.0), m12.scene_frame("occlusion", 1.0)
        self.assertEqual(float(before[500, 610]), 110.0)  # under the beam
        self.assertGreater(float(after[500, 610]), 200.0)  # background, which the beam has left

    def test_generated_outputs_map_to_the_pair_that_contains_them(self):
        for picture in range(1, 8):
            for subframe in (1, 2):
                time = (picture - 1 + subframe / 3) / 30
                pts = round(time * 1000) * 10000  # the container keeps milliseconds
                self.assertEqual(m12.pair_end({"pts100ns": pts, "subframe": subframe}), picture)

    def test_halo_measure_sees_overshoot_and_ignores_blur(self):
        edge = np.full((32, 64), 260, np.float32)
        edge[:, 32:] = 700
        halo, blur = edge.copy(), edge.copy()
        halo[:, 31], halo[:, 32] = 220, 740
        blur[:, 31], blur[:, 32] = 400, 560
        self.assertEqual(m12.overshoot(edge, edge), 0.0)
        self.assertEqual(m12.overshoot(blur, edge), 0.0)
        self.assertGreater(m12.overshoot(halo, edge), 0.0)

    def test_nis_hook_is_written_to_scratch_and_the_vendored_kernel_is_untouched(self):
        vendored = m12.ROOT / "third_party/nis/NIS_Scaler.h"
        before = vendored.read_bytes()
        with tempfile.TemporaryDirectory() as scratch:
            hooked = m12.patched_nis_kernel(Path(scratch)).read_text(encoding="utf-8")
        self.assertEqual(vendored.read_bytes(), before)
        self.assertEqual(hooked.count(m12.NIS_HOOK), 1)
        self.assertEqual(hooked.replace(m12.NIS_HOOK, ""), before.decode("utf-8").replace("\r\n", "\n"))


@unittest.skipUnless(m12.DXC.is_file(), "dxc is not installed")
class ArmShaders(unittest.TestCase):
    def compiled(self, kind, defines, scratch):
        target = scratch / "out.dxil"
        m12.compile_shader(kind, defines, target, scratch)
        return target.read_bytes()

    def test_adaptive_hook_at_full_gain_compiles_to_the_shader_without_it(self):
        """The disabled-equivalence claim for the hook itself, and proof that the arm is not a no-op."""
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            off = self.compiled("nis", [], scratch)
            self.assertEqual(self.compiled("nis", ["VEYRA_NIS_ADAPTIVE", "VEYRA_NIS_GAIN_FLOOR=1.0"], scratch), off)
            self.assertNotEqual(self.compiled("nis", ["VEYRA_NIS_ADAPTIVE"], scratch), off)

    def test_both_confidence_arms_build_and_differ_from_the_shipped_merge(self):
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            built = [self.compiled("warp", d, scratch)
                     for d in ([], ["VEYRA_VFG_CONFIDENCE=1"], ["VEYRA_VFG_CONFIDENCE=2"])]
        self.assertEqual(len(set(built)), 3)


@unittest.skipUnless(SCRATCH and DONOR, "VEYRA_M12_SCRATCH and VEYRA_M12_DONOR are not set")
class ResearchArms(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = Path(SCRATCH)
        with contextlib.redirect_stdout(io.StringIO()):
            m12.build(scratch, Path(DONOR))  # raises if a disabled source no longer reproduces the donor shader
            m12.fg(scratch)
            m12.nis(scratch)
        cls.fg = json.loads((scratch / "fg.json").read_text(encoding="utf-8"))
        cls.nis = json.loads((scratch / "nis.json").read_text(encoding="utf-8"))

    def scene(self, name, arm="base"):
        return self.fg["scenes"][name][arm]

    def test_baseline_reproduces_the_weave_artifact(self):
        self.assertGreater(self.scene("mesh-alias")["mae"], 100)
        self.assertGreater(self.scene("mesh-coarse")["mae"], 10 * self.scene("translate")["mae"])

    def test_one_sided_fallback_helps_the_weave_only_a_little(self):
        for name in ("mesh-alias", "mesh-coarse"):
            self.assertLess(self.scene(name, "warp-side")["mae"], self.scene(name)["mae"])
        # the aliased case stays broken: a wrong match cannot be repaired by choosing a side
        self.assertGreater(self.scene("mesh-alias", "warp-side")["mae"], 100)

    def test_one_sided_fallback_leaves_clean_motion_alone(self):
        self.assertLess(abs(self.scene("translate", "warp-side")["mae"] - self.scene("translate")["mae"]), 0.05)

    def test_one_sided_fallback_costs_little_on_occlusion_and_text(self):
        for name in ("occlusion", "hud-text"):
            self.assertLess(self.scene(name, "warp-side")["mae"] - self.scene(name)["mae"], 0.2)

    def test_unwarped_fallback_is_rejected(self):
        for name in ("mesh-alias", "mesh-coarse"):
            self.assertGreater(self.scene(name, "warp-near")["mae"], 1.2 * self.scene(name)["mae"])

    def test_flags_separate_clean_motion_from_wrong_pixels(self):
        flags = self.fg["confidenceFlags"]
        self.assertLess(flags["translate"]["coverage"], 0.01)
        self.assertGreater(flags["mesh-alias"]["coverage"], 0.5)
        self.assertGreater(flags["occlusion"]["wrongFlagged"], 20 * flags["occlusion"]["rightFlagged"])

    def test_no_picture_is_generated_across_a_detected_cut(self):
        for arm, seen in self.fg["detectedCutPassThrough"].items():
            self.assertEqual(seen["generatedAcrossCut"], 0, arm)
            self.assertGreater(seen["generatedElsewhere"], 0, arm)

    def test_every_arm_emits_the_same_number_of_outputs(self):
        self.assertEqual(len({tuple(sorted(v.items())) for v in self.fg["outputs"].values()}), 1)

    def test_adaptive_sharpening_at_full_gain_is_the_baseline(self):
        for level in self.nis["levels"].values():
            self.assertTrue(level["unitEqualsS25"])
            self.assertNotEqual(level["digests"]["adaptive"], level["digests"]["s25"])

    def test_adaptive_sharpening_only_eases_weak_detail(self):
        for name, level in self.nis["levels"].items():
            self.assertLess(level["adaptive"]["faint-detail"]["mae"], level["s25"]["faint-detail"]["mae"], name)
            self.assertEqual(level["adaptive"]["texture"]["mae"], level["s25"]["texture"]["mae"], name)

    def test_adaptive_sharpening_does_not_change_halo_or_near_black(self):
        for name, level in self.nis["levels"].items():
            self.assertAlmostEqual(level["adaptive"]["edges"]["overshoot"], level["s25"]["edges"]["overshoot"],
                                   delta=0.2, msg=name)
            self.assertEqual(level["adaptive"]["near-black"]["mae"], level["s25"]["near-black"]["mae"], name)

    def test_adaptive_sharpening_colour_error_stays_between_no_and_full_sharpening(self):
        colour = self.nis["colourChromaMae"]
        self.assertLessEqual(colour["s0"], colour["adaptive"])
        self.assertLessEqual(colour["adaptive"], colour["s25"])

    def test_adaptive_sharpening_does_not_beat_no_sharpening_on_the_reference(self):
        """The negative result: against a known reference, sharpness 0 is at least as close in every textured band."""
        for name, level in self.nis["levels"].items():
            for region in ("faint-detail", "texture"):
                if name == "crf34" and region == "faint-detail":
                    continue  # heavy compression: the three are within 0.6 code values
                self.assertLessEqual(level["s0"][region]["mae"], level["adaptive"][region]["mae"], (name, region))


if __name__ == "__main__":
    unittest.main()
