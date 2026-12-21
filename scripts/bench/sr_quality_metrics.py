#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Full-reference image quality metrics for the AMD SR feasibility study (m2-s).

Pure numpy, no third-party image libraries. All inputs are 8-bit RGBA/RGB arrays of the
same shape; the alpha channel is ignored. Metrics are computed on display-referred
(gamma-coded) 8-bit values exactly as the engine hands them to the sink.
"""
from __future__ import annotations

import math
from typing import Dict

import numpy as np

LUMA_709 = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)


def _rgb(a: np.ndarray) -> np.ndarray:
    if a.ndim != 3 or a.shape[2] not in (3, 4):
        raise ValueError(f"expected HxWx3 or HxWx4, got {a.shape}")
    return a[:, :, :3]


def luma(a: np.ndarray) -> np.ndarray:
    return (_rgb(a).astype(np.float32) @ LUMA_709.astype(np.float32)).astype(np.float32)


def psnr(ref: np.ndarray, test: np.ndarray, peak: float = 255.0) -> float:
    if ref.shape != test.shape:
        raise ValueError(f"shape mismatch {ref.shape} vs {test.shape}")
    d = _rgb(ref).astype(np.float64) - _rgb(test).astype(np.float64)
    mse = float(np.mean(d * d))
    return math.inf if mse == 0.0 else 10.0 * math.log10(peak * peak / mse)


def _box_mean(x: np.ndarray, win: int) -> np.ndarray:
    """Mean over every win x win window fully inside x ('valid'), via an integral image."""
    c = np.cumsum(np.cumsum(x.astype(np.float64), axis=0), axis=1)
    c = np.pad(c, ((1, 0), (1, 0)))
    s = c[win:, win:] - c[:-win, win:] - c[win:, :-win] + c[:-win, :-win]
    return s / float(win * win)


def ssim_luma(ref: np.ndarray, test: np.ndarray, win: int = 7) -> float:
    """Mean SSIM on BT.709 luma with a uniform win x win window (Wang et al., K1=0.01, K2=0.03)."""
    if ref.shape != test.shape:
        raise ValueError(f"shape mismatch {ref.shape} vs {test.shape}")
    x, y = luma(ref), luma(test)
    c1, c2 = (0.01 * 255.0) ** 2, (0.03 * 255.0) ** 2
    mx, my = _box_mean(x, win), _box_mean(y, win)
    n = float(win * win)
    cov_norm = n / (n - 1.0)
    vx = (_box_mean(x * x, win) - mx * mx) * cov_norm
    vy = (_box_mean(y * y, win) - my * my) * cov_norm
    vxy = (_box_mean(x * y, win) - mx * my) * cov_norm
    s = ((2 * mx * my + c1) * (2 * vxy + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))
    return float(np.mean(s))


def gradient_magnitude(l: np.ndarray) -> np.ndarray:
    """Sobel magnitude of the interior (shape H-2 x W-2)."""
    a = l.astype(np.float32)
    gx = (a[:-2, 2:] + 2 * a[1:-1, 2:] + a[2:, 2:]) - (a[:-2, :-2] + 2 * a[1:-1, :-2] + a[2:, :-2])
    gy = (a[2:, :-2] + 2 * a[2:, 1:-1] + a[2:, 2:]) - (a[:-2, :-2] + 2 * a[:-2, 1:-1] + a[:-2, 2:])
    return np.hypot(gx, gy)


def gradient_energy_ratio(ref: np.ndarray, test: np.ndarray) -> float:
    """mean |grad(test)| / mean |grad(ref)|: <1 softer than the reference, >1 sharper or noisier."""
    gr = gradient_magnitude(luma(ref))
    gt = gradient_magnitude(luma(test))
    denom = float(np.mean(gr))
    return float("nan") if denom == 0.0 else float(np.mean(gt)) / denom


def edge_psnr(ref: np.ndarray, test: np.ndarray, top_fraction: float = 0.10) -> float:
    """PSNR over the pixels carrying the strongest reference gradients (where SR matters)."""
    g = gradient_magnitude(luma(ref))
    thr = np.quantile(g, 1.0 - top_fraction)
    mask = g >= thr
    r = _rgb(ref)[1:-1, 1:-1].astype(np.float64)[mask]
    t = _rgb(test)[1:-1, 1:-1].astype(np.float64)[mask]
    mse = float(np.mean((r - t) ** 2))
    return math.inf if mse == 0.0 else 10.0 * math.log10(255.0 * 255.0 / mse)


def overshoot_fraction(ref: np.ndarray, test: np.ndarray, tolerance: float = 6.0) -> float:
    """Fraction of pixels whose luma leaves the reference's local 3x3 [min, max] by more than tolerance
    (ringing / halo indicator)."""
    r = luma(ref)
    t = luma(test)[1:-1, 1:-1]
    stack = [r[dy:r.shape[0] - 2 + dy, dx:r.shape[1] - 2 + dx] for dy in range(3) for dx in range(3)]
    lo = np.minimum.reduce(stack)
    hi = np.maximum.reduce(stack)
    return float(np.mean((t > hi + tolerance) | (t < lo - tolerance)))


def score(ref: np.ndarray, test: np.ndarray) -> Dict[str, float]:
    return {
        "psnrDb": psnr(ref, test),
        "ssimLuma": ssim_luma(ref, test),
        "edgePsnrDb": edge_psnr(ref, test),
        "gradientEnergyRatio": gradient_energy_ratio(ref, test),
        "overshootFraction": overshoot_fraction(ref, test),
    }
