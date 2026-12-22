"""Synthetic identifiability control, not a VFG implementation or quality scorer.

Run with python -B scripts/eval/m12_ambiguity_probe.py. No media or files written.
"""
import json
import math


def translated(signal, displacement):
    return [signal[(x - displacement) % len(signal)] for x in range(len(signal))]


def matching_displacements(previous, current, radius):
    return [d for d in range(-radius, radius + 1)
            if translated(previous, d) == current]


def nearest_real_positions(start, end):
    return [start, start, end, end]


def probe():
    periodic = [0., 0., 1., 1.] * 12
    # Identical endpoint observations can hide different intermediate trajectories.
    current = translated(periodic, 2)
    aliases = matching_displacements(periodic, current, 6)
    ordinary = [float(x * x + x % 3) for x in range(48)]
    ordinary_matches = matching_displacements(ordinary, translated(ordinary, 2), 6)
    # Softmax certainty can be high for an incorrect warp; logits alone cannot
    # exclude periodic aliases without another source of evidence.
    logits = [20., 0., 0., 0.]
    weights = [math.exp(x - max(logits)) for x in logits]
    certainty = max(weights) / sum(weights)
    nearest = nearest_real_positions(0., 3.)
    return {
        "schema": "M12AmbiguityControl/1",
        "route": "CPU synthetic circular 1D; not production VFG",
        "periodic_matching_displacements": aliases,
        "ordinary_matching_displacements": ordinary_matches,
        "indistinguishable_endpoints_d2_d6": translated(periodic, 2) == translated(periodic, 6),
        "different_intermediates_d2_d6": translated(periodic, 1) != translated(periodic, 3),
        "arbitrary_logit_certainty": certainty,
        "nearest_real_30_to_90_positions": nearest,
        "known_uniform_30_to_90_positions": [0., 1., 2., 3.],
        "nearest_real_repeated_intervals": sum(a == b for a, b in zip(nearest, nearest[1:])),
        "conclusion": "Logit certainty alone cannot resolve aliases; nearest-real fallback can stall motion.",
    }


if __name__ == "__main__":
    print(json.dumps(probe(), indent=2))
