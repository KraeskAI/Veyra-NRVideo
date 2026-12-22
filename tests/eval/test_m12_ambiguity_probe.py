import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "m12_probe", Path(__file__).resolve().parents[2] / "scripts/eval/m12_ambiguity_probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class AmbiguityControls(unittest.TestCase):
    def test_periodic_alias_has_same_endpoints_but_different_middle(self):
        result = probe.probe()
        self.assertEqual(result["periodic_matching_displacements"], [-6, -2, 2, 6])
        self.assertTrue(result["indistinguishable_endpoints_d2_d6"])
        self.assertTrue(result["different_intermediates_d2_d6"])

    def test_unique_texture_negative_control(self):
        self.assertEqual(probe.probe()["ordinary_matching_displacements"], [2])

    def test_nearest_real_fallback_breaks_uniform_motion(self):
        result = probe.probe()
        self.assertEqual(result["nearest_real_30_to_90_positions"], [0., 0., 3., 3.])
        self.assertEqual(result["nearest_real_repeated_intervals"], 2)
        self.assertNotEqual(result["nearest_real_30_to_90_positions"],
                            result["known_uniform_30_to_90_positions"])


if __name__ == "__main__":
    unittest.main()
