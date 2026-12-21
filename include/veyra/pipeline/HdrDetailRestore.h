// SPDX-License-Identifier: GPL-3.0-only
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>

namespace veyra::pipeline {

// Reference CPU mirror of shaders/HdrDetailRestore.hlsl (M4):
// Opt-in HDR-aware detail restoration operating in perceptual transfer space
// (ST.2084 PQ BT.2020 luminance for HDR scRGB working space where 1.0 = 80 cd/m2;
// sRGB BT.709 luminance for linear SDR working space).
//
// Invariants enforced identically on CPU and GPU:
// 1. Transfer preservation: smooth linear gradients have zero high-pass residual
//    and return bit-exact input; PQ/sRGB black and white points are never shifted.
// 2. HUD legibility: high-contrast sharp edges and strokes attenuate gain and
//    clamp strictly inside local 3x3 extrema (zero overshoot/ringing).
// 3. Anti-halo & anti-clipping: shadow/highlight roll-off + local extrema clamping
//    + chromaticity-preserving scalar ratio capped below 10000 nits (HDR BT.2020)
//    or 1.0 (SDR BT.709).
struct HdrDetailPixel {
    float r = 0.0f;
    float g = 0.0f;
    float b = 0.0f;
};

namespace hdr_detail {

inline HdrDetailPixel hdrTo2020(HdrDetailPixel c) noexcept {
    return {
        0.627404f * c.r + 0.329283f * c.g + 0.043313f * c.b,
        0.069097f * c.r + 0.919540f * c.g + 0.011362f * c.b,
        0.016391f * c.r + 0.088013f * c.g + 0.895595f * c.b
    };
}

inline float smoothstep(float edge0, float edge1, float x) noexcept {
    const float t = std::clamp((x - edge0) / (edge1 - edge0), 0.0f, 1.0f);
    return t * t * (3.0f - 2.0f * t);
}

inline float pqOetf(float yNorm) noexcept {
    constexpr float m1 = 2610.0f / 16384.0f;
    constexpr float m2 = 2523.0f / 32.0f;
    constexpr float c1 = 3424.0f / 4096.0f;
    constexpr float c2 = 2413.0f / 128.0f;
    constexpr float c3 = 2392.0f / 128.0f;
    const float p = std::pow(std::clamp(yNorm, 0.0f, 1.0f), m1);
    return std::pow((c1 + c2 * p) / (1.0f + c3 * p), m2);
}

inline float pqEotf(float pq) noexcept {
    constexpr float invM1 = 16384.0f / 2610.0f;
    constexpr float invM2 = 32.0f / 2523.0f;
    constexpr float c1 = 3424.0f / 4096.0f;
    constexpr float c2 = 2413.0f / 128.0f;
    constexpr float c3 = 2392.0f / 128.0f;
    const float p = std::pow(std::clamp(pq, 0.0f, 1.0f), invM2);
    const float num = std::max(p - c1, 0.0f);
    const float den = std::max(c2 - c3 * p, 1e-6f);
    return std::pow(num / den, invM1);
}

inline float srgbOetf(float y) noexcept {
    const float c = std::clamp(y, 0.0f, 1.0f);
    return c <= 0.0031308f ? (12.92f * c) : (1.055f * std::pow(c, 1.0f / 2.4f) - 0.055f);
}

inline float srgbEotf(float s) noexcept {
    const float c = std::clamp(s, 0.0f, 1.0f);
    return c <= 0.04045f ? (c / 12.92f) : std::pow((c + 0.055f) / 1.055f, 2.4f);
}

inline float linearLuma(HdrDetailPixel rgb, bool hdrWorking) noexcept {
    if (hdrWorking) {
        const auto c2020 = hdrTo2020(rgb);
        return std::max(c2020.r, 0.0f) * 0.2627f +
               std::max(c2020.g, 0.0f) * 0.6780f +
               std::max(c2020.b, 0.0f) * 0.0593f;
    }
    return std::max(rgb.r, 0.0f) * 0.2126f +
           std::max(rgb.g, 0.0f) * 0.7152f +
           std::max(rgb.b, 0.0f) * 0.0722f;
}

inline float encodePerceptualLuma(float y, bool hdrWorking) noexcept {
    return hdrWorking ? pqOetf(y * 0.008f) : srgbOetf(y);
}

inline float decodePerceptualLuma(float p, bool hdrWorking) noexcept {
    return hdrWorking ? (pqEotf(p) * 125.0f) : srgbEotf(p);
}

// Evaluates one pixel given its 3x3 neighborhood in row-major order (index 4 = center).
inline HdrDetailPixel restorePixel3x3(const std::array<HdrDetailPixel, 9>& n,
                                      float strength, bool hdrWorking) noexcept {
    const HdrDetailPixel source = n[4];
    if (!(strength > 0.0f)) return source;

    const float yC = linearLuma(source, hdrWorking);
    if (yC <= 1e-6f) return source;

    std::array<float, 9> p{};
    for (size_t i = 0; i < 9; ++i) {
        p[i] = encodePerceptualLuma(linearLuma(n[i], hdrWorking), hdrWorking);
    }

    const float pUL = p[0], pU = p[1], pUR = p[2];
    const float pL  = p[3], pC = p[4], pR  = p[5];
    const float pDL = p[6], pD = p[7], pDR = p[8];

    const float meanBlur = (2.0f * (pL + pR + pU + pD) + (pUL + pUR + pDL + pDR)) / 12.0f;
    const float detail = pC - meanBlur;

    const float min3 = std::min({pUL, pU, pUR, pL, pC, pR, pDL, pD, pDR});
    const float max3 = std::max({pUL, pU, pUR, pL, pC, pR, pDL, pD, pDR});
    const float localContrast = max3 - min3;

    // Quantization / gradient noise-floor coring.
    const float coring = hdrWorking ? 0.0025f : 0.0040f;
    const float detailMag = std::fabs(detail);
    if (detailMag <= coring) return source;
    const float coredDetail = (detail >= 0.0f ? 1.0f : -1.0f) * (detailMag - coring);

    // HUD & sharp step-edge legibility protection.
    const float contrastGate = smoothstep(hdrWorking ? 0.18f : 0.24f, hdrWorking ? 0.36f : 0.48f, localContrast);
    const float edgeSpan = std::max(std::fabs(pR - pL), std::fabs(pD - pU));
    const float stepGate = smoothstep(hdrWorking ? 0.16f : 0.22f, hdrWorking ? 0.34f : 0.44f, edgeSpan);
    const float hudProtect = std::clamp(std::max(contrastGate, stepGate), 0.0f, 1.0f);

    // Transfer-boundary roll-off (no black crush, no highlight or single-channel clipping).
    const float maxChannel = hdrWorking
        ? [&]() { const auto c2020 = hdrTo2020(source); return std::max({c2020.r, c2020.g, c2020.b}); }()
        : std::max({source.r, source.g, source.b});
    const float pHighlight = std::max(pC, encodePerceptualLuma(std::max(maxChannel, 0.0f), hdrWorking));
    const float shadowGate = hdrWorking ? smoothstep(0.05f, 0.15f, pC) : smoothstep(0.03f, 0.12f, pC);
    const float highlightGate = hdrWorking ? (1.0f - smoothstep(0.68f, 0.88f, pHighlight))
                                           : (1.0f - smoothstep(0.82f, 0.96f, pHighlight));

    const float maxGain = hdrWorking ? 0.85f : 0.75f;
    const float gain = std::clamp(strength, 0.0f, 1.0f) * maxGain * shadowGate * highlightGate *
                       (1.0f - 0.90f * hudProtect);
    if (gain <= 1e-6f) return source;

    // Anti-halo clamping: strict local [min3, max3] on high-contrast/HUD edges,
    // tiny bounded margin on soft mid-contrast textures so flattened micro-peaks recover without halos.
    const float maxMargin = hdrWorking ? 0.012f : 0.016f;
    const float margin = std::min(0.08f * localContrast * (1.0f - hudProtect) * shadowGate * highlightGate, maxMargin);
    const float maxDeltaP = hdrWorking ? 0.045f : 0.055f;
    const float loP = std::max(0.0f, std::max(min3 - margin, pC - maxDeltaP));
    const float hiP = std::min(1.0f, std::min(max3 + margin, pC + maxDeltaP));
    const float pTarget = std::clamp(pC + gain * coredDetail, loP, hiP);
    if (std::fabs(pTarget - pC) <= 1e-6f) return source;

    const float yTarget = decodePerceptualLuma(pTarget, hdrWorking);
    float scale = std::clamp(yTarget / yC, 0.5f, 2.0f);

    // Hard clipping guard in output gamut.
    if (hdrWorking) {
        const auto c2020 = hdrTo2020(source);
        const float max2020 = std::max({c2020.r, c2020.g, c2020.b});
        if (max2020 > 1e-6f) {
            scale = std::min(scale, 125.0f / max2020);
        }
    } else {
        const float max709 = std::max({source.r, source.g, source.b});
        if (max709 > 1e-6f) {
            scale = std::min(scale, 1.0f / max709);
        }
    }

    return {source.r * scale, source.g * scale, source.b * scale};
}

} // namespace hdr_detail
} // namespace veyra::pipeline
