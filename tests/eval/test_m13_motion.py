# SPDX-License-Identifier: GPL-3.0-only
"""M13 motion research arms.

The first two classes need no GPU (the compile cases need dxc). The GPU class needs VEYRA_M13_SCRATCH, a
directory already laid out by `m13_motion.py build`, and runs the real AMD VFG Medium route.
"""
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

SCRATCH = os.environ.get("VEYRA_M13_SCRATCH")


class KnownMotionScenes(unittest.TestCase):
    """The references must move by exactly the displacement the vector scores call true."""

    def test_translation_reference_moves_by_the_stated_vector(self):
        picture, true = m13.SCENES["translate"]
        dx, dy = (int(v) for v in true(3))
        np.testing.assert_allclose(np.roll(picture(3), (dy, dx), (0, 1)), picture(4), atol=0.01)

    def test_accelerating_and_reversing_weaves_move_by_the_stated_vector(self):
        for name in ("mesh-ramp", "mesh-reverse"):
            picture, true = m13.SCENES[name]
            for n in (0, 6):
                row, after = picture(n)[100], picture(n + 1)[100]
                shift = true(n)[0]
                x = np.arange(200, 1700)
                moved = np.interp(x - shift, np.arange(row.size), row)
                # resampling thin lines is inexact; the stated shift must still explain most of the change
                unmoved = float(np.abs(row[x] - after[x]).mean())
                self.assertLess(float(np.abs(moved - after[x]).mean()), 0.25 * unmoved, (name, n))

    def test_ramp_accelerates_then_holds_and_reverse_turns(self):
        steps = [m13.ramp(n + 1, 3, 11) - m13.ramp(n, 3, 11) for n in range(10)]
        self.assertEqual(steps, [3.5, 4.5, 5.5, 6.5, 7.5, 8.5, 9.5, 10.5, 11.0, 11.0])
        self.assertEqual([m13.reverse(n + 1, 6, 5) - m13.reverse(n, 6, 5) for n in (4, 5)], [6, -6])

    def test_vector_scores_use_the_offset_sign_and_phase_of_the_shader(self):
        def code(v):
            return np.full((2, 2), 512 + 4 * v, np.float32)

        # displacement (12, 6) seen at one third of the way: -4 to the previous picture, +8 to the current one
        dumped = np.stack([code(-4), code(8), code(6)], axis=-1)
        stats = m13.vector_stats(dumped, "model", (12.0, 6.0), np.ones((2, 2), bool), 1 / 3)
        self.assertEqual(stats["within2px"], 1.0)
        self.assertEqual(stats["medianPrevOffsetX"], stats["expectedPrevOffsetX"])
        swapped = np.stack([code(8), code(-4), code(6)], axis=-1)
        self.assertEqual(m13.vector_stats(swapped, "model", (12.0, 6.0), np.ones((2, 2), bool), 1 / 3)["within2px"], 0)


@unittest.skipUnless(m12.DXC.is_file(), "dxc is not installed")
class Shaders(unittest.TestCase):
    def compile(self, name: str, *defines: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temp:
            return subprocess.run([str(m12.DXC), "-T", "cs_6_0", "-E", "main", "-O3", *defines, "-Fo",
                                   str(Path(temp) / "out.dxil"), str(ROOT / "shaders" / name)],
                                  capture_output=True, text=True)

    def test_research_and_product_warp_compile(self):
        for name in ("VfgAmdMedMotionResearch.hlsl", "VfgAmdMedFinalWarp.hlsl"):
            result = self.compile(name)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_product_warp_has_no_research_resources(self):
        with tempfile.TemporaryDirectory() as temp:
            listing = Path(temp) / "warp.txt"
            subprocess.run([str(m12.DXC), "-T", "cs_6_0", "-E", "main", "-O3", "-Fc", str(listing),
                            str(ROOT / "shaders/VfgAmdMedFinalWarp.hlsl")], check=True, capture_output=True)
            text = listing.read_text(encoding="utf-8", errors="replace")
        self.assertIn("outTex", text)
        self.assertNotIn("motion", text.split("target datalayout")[0])


# ---------------------------------------------------------------------------- real GPU

def netting_on(level: float, n: int) -> np.ndarray:
    return m12.netting(m13.ramp(n, 3, 11), 16, 1.6, np.full((m13.H, m13.W), level, np.float32))


def as_output(y: np.ndarray) -> np.ndarray:
    """A scene picture (limited-range luma codes as written) in the bench's full-range RGB codes."""
    return (np.clip(np.floor(y + 0.5), 64, 940) - 64) * 1023 / 876


@unittest.skipUnless(SCRATCH, "set VEYRA_M13_SCRATCH to run the GPU cases")
class Gpu(unittest.TestCase):
    """Short clips on the real route. Every run checks in the bench log which final pass executed."""

    @classmethod
    def setUpClass(cls):
        cls.scratch = Path(SCRATCH)
        cls.root = cls.scratch / "test"
        cls.root.mkdir(exist_ok=True)
        cls.cache = {}
        translate = m13.SCENES["translate"][0]
        m12.write_video(cls.root / "translate.mkv", (translate(n) for n in range(6)), m13.W, m13.H, 30)
        # four dark pictures, then a bright accelerating weave: the cut between them is one the graph detects
        m12.write_video(cls.root / "cut.mkv",
                        (m12.noise(21, 16, 80, 200) if n < 4 else netting_on(700, n - 4) for n in range(11)),
                        m13.W, m13.H, 30)
        for name in ("mesh-reverse", "mesh-alias"):
            picture = m13.SCENES[name][0]
            m12.write_video(cls.root / f"{name}.mkv", (picture(n) for n in range(7)), m13.W, m13.H, 30)

    def frames(self, arm: str, clip: str, count: int):
        """[(pair index, subframe, kind, picture)] of one arm."""
        key = (arm, clip)
        if key not in self.cache:
            work = self.root / "runs" / clip / arm
            entries = m13.run(self.scratch, arm, self.root / f"{clip}.mkv", work, m13.FG, 1, count - 1,
                              holds_expected=True)
            dump = m12.Frames(work, entries)
            self.cache[key] = [(m12.pair_end(e), e["subframe"], e["kind"], dump[i].astype(np.uint16))
                               for i, e in enumerate(entries)]
            dump.close()
            m12.drop_raw(work)
        return self.cache[key]

    def generated(self, arm: str, clip: str, count: int) -> dict:
        return {(pair, sub): picture for pair, sub, kind, picture in self.frames(arm, clip, count)
                if kind == "generated"}

    def test_every_arm_renders_the_full_90fps_timeline(self):
        for arm in ("off", "multi", "prior", "both", "multi-strict", "both-strict"):
            frames = self.frames(arm, "translate", 6)
            self.assertEqual([k for _, _, k, _ in frames].count("real"), 5, arm)
            self.assertEqual(len(self.generated(arm, "translate", 6)), 10, arm)

    def test_unset_variable_is_byte_identical_to_the_donor_bench(self):
        for donor, off in zip(self.frames("donor", "translate", 6), self.frames("off", "translate", 6)):
            self.assertTrue(np.array_equal(donor[3], off[3]))

    def test_research_path_without_estimation_reproduces_the_product_output_within_rounding(self):
        for clip, count in (("translate", 6), ("mesh-alias", 7)):
            off = self.generated("off", clip, count)
            for key, picture in self.generated("pass", clip, count).items():
                difference = np.abs(picture.astype(int) - off[key].astype(int))
                self.assertLessEqual(float(difference.mean()), 0.05, (clip, key))
                self.assertLess(float((difference > 2).mean()), 0.001, (clip, key))

    def test_dumped_model_offsets_match_the_known_translation_and_phase(self):
        for (_, sub), picture in self.generated("dump-model", "translate", 6).items():
            stats = m13.vector_stats(picture, "model", (12.0, 6.0), np.ones((m13.H, m13.W), bool), sub / 3)
            self.assertGreater(stats["within2px"], 0.95)
            self.assertAlmostEqual(stats["medianPrevOffsetX"], stats["expectedPrevOffsetX"], delta=0.5)

    def test_unambiguous_motion_is_preserved_and_a_wrong_prior_rejected(self):
        off = self.generated("off", "translate", 6)
        low, high = as_output(np.float32(200)) - 40, as_output(np.float32(640)) + 40
        for arm in ("multi", "prior", "both", "multi-strict", "both-strict", "wrong-prior"):
            for key, picture in self.generated(arm, "translate", 6).items():
                difference = np.abs(m12.luma(picture.astype(np.float32)) - m12.luma(off[key].astype(np.float32)))
                self.assertLess(float((difference > 24).mean()), 0.002, (arm, key))
                self.assertTrue(low <= picture.min() and picture.max() <= high, (arm, key))

    def test_search_takes_another_hypothesis_where_the_model_vector_is_wrong(self):
        reference = m13.SCENES["mesh-reverse"][0]
        errors = {}
        for arm in ("off", "multi"):
            errors[arm] = np.mean([np.abs(m12.luma(picture.astype(np.float32)) - as_output(reference(pair - 1 + sub / 3))).mean()
                                   for (pair, sub), picture in self.generated(arm, "mesh-reverse", 7).items()
                                   if pair <= 5])
        self.assertLess(errors["multi"], 0.2 * errors["off"], errors)

    def test_strict_search_refuses_an_ambiguous_periodic_match(self):
        off = self.generated("off", "mesh-alias", 7)
        for key, picture in self.generated("multi-strict", "mesh-alias", 7).items():
            self.assertLess(float((np.abs(picture.astype(int) - off[key].astype(int)) > 24).mean()), 0.001, key)
        changed = [float((np.abs(p.astype(int) - off[k].astype(int)) > 24).mean())
                   for k, p in self.generated("multi", "mesh-alias", 7).items()]
        self.assertGreater(np.mean(changed), 0.05)  # the case does happen: the loose search acts here

    def test_history_is_used_and_dropped_at_a_detected_cut(self):
        # "pass" is the same research shader without estimation, so any difference is the prior acting
        off = self.generated("pass", "cut", 11)
        prior = self.generated("prior", "cut", 11)
        self.assertEqual(sorted(off), sorted(prior))
        self.assertFalse(any(pair == 4 for pair, _ in off), "a blend across the cut was emitted")
        for key in [k for k in off if k[0] == 5]:  # first pair of the new shot: nothing to carry over
            self.assertTrue(np.array_equal(off[key], prior[key]), key)
        later = [k for k in off if k[0] >= 6]
        self.assertTrue(any(not np.array_equal(off[k], prior[k]) for k in later), "the prior never acted")


if __name__ == "__main__":
    unittest.main()
