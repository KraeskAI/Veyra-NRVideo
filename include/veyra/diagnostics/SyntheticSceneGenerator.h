// SPDX-License-Identifier: GPL-3.0-only
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <string_view>
#include <vector>

namespace veyra::diagnostics {

enum class SyntheticPreset : uint8_t {
    NativeComposite = 0,       // Clean native-extent render: motion + foliage + HUD + gradients
    Prescaled720WithHud = 1,   // World rendered at 2/3 extent -> bilinear upscaled + native crisp HUD
};

struct SyntheticRoi {
    const char* name = "";
    uint32_t x = 0;
    uint32_t y = 0;
    uint32_t width = 0;
    uint32_t height = 0;
};

struct LinearRgbNits {
    float r = 0.0f;
    float g = 0.0f;
    float b = 0.0f;
};

namespace detail {

inline uint32_t hash2d(int32_t x, int32_t y, uint32_t seed = 0x9E3779B9u) {
    uint32_t h = seed ^ (static_cast<uint32_t>(x) * 374761393u) ^ (static_cast<uint32_t>(y) * 668265263u);
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}

inline float hash01(int32_t x, int32_t y, uint32_t seed = 0x9E3779B9u) {
    return static_cast<float>(hash2d(x, y, seed) & 0x00FFFFFFu) * (1.0f / 16777215.0f);
}

inline float smoothstep01(float t) {
    const float c = std::clamp(t, 0.0f, 1.0f);
    return c * c * (3.0f - 2.0f * c);
}

inline float valueNoise2d(float x, float y, uint32_t seed) {
    const int32_t ix = static_cast<int32_t>(std::floor(x));
    const int32_t iy = static_cast<int32_t>(std::floor(y));
    const float fx = smoothstep01(x - static_cast<float>(ix));
    const float fy = smoothstep01(y - static_cast<float>(iy));
    const float v00 = hash01(ix, iy, seed);
    const float v10 = hash01(ix + 1, iy, seed);
    const float v01 = hash01(ix, iy + 1, seed);
    const float v11 = hash01(ix + 1, iy + 1, seed);
    const float vx0 = v00 + (v10 - v00) * fx;
    const float vx1 = v01 + (v11 - v01) * fx;
    return vx0 + (vx1 - vx0) * fy;
}

inline float fbmFoliage(float x, float y, uint32_t seed) {
    float sum = 0.0f;
    float amp = 0.52f;
    float freq = 1.0f;
    for (int i = 0; i < 4; ++i) {
        sum += amp * valueNoise2d(x * freq, y * freq, seed + static_cast<uint32_t>(i * 7919));
        freq *= 2.13f;
        amp *= 0.48f;
    }
    return sum;
}

// Clean 5x7 uppercase/digit bitmap font for deterministic HUD & subtitle legibility checks.
inline uint8_t glyphRow5x7(char ch, int row) {
    if (row < 0 || row >= 7) return 0;
    struct Glyph {
        char c;
        std::array<uint8_t, 7> r;
    };
    static constexpr std::array<Glyph, 29> kFont{{
        {' ', {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00}},
        {'0', {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E}},
        {'1', {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E}},
        {'6', {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E}},
        {'7', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}},
        {'8', {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E}},
        {'A', {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
        {'C', {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E}},
        {'D', {0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E}},
        {'E', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F}},
        {'F', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10}},
        {'G', {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F}},
        {'H', {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
        {'I', {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E}},
        {'L', {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F}},
        {'M', {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11}},
        {'N', {0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11}},
        {'O', {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
        {'P', {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10}},
        {'R', {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11}},
        {'S', {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E}},
        {'T', {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
        {'U', {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
        {'V', {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04}},
        {'X', {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11}},
        {'Y', {0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04}},
        {':', {0x00, 0x04, 0x04, 0x00, 0x04, 0x04, 0x00}},
        {'|', {0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
        {'-', {0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00}},
    }};
    for (const auto& g : kFont) {
        if (g.c == ch) return g.r[static_cast<size_t>(row)];
    }
    return 0;
}

inline bool sampleBitmapText(std::string_view text, int px, int py, int scale) {
    if (px < 0 || py < 0 || scale <= 0) return false;
    const int gx = px / scale;
    const int gy = py / scale;
    if (gy < 0 || gy >= 7) return false;
    const size_t charIdx = static_cast<size_t>(gx / 6);
    const int col = gx % 6;
    if (col >= 5 || charIdx >= text.size()) return false;
    const uint8_t mask = glyphRow5x7(text[charIdx], gy);
    return ((mask >> (4 - col)) & 1u) != 0u;
}

// World scene (gradients + foliage + motion) evaluated at continuous normalized coordinates
// (u, v) in [0, 1]^2 and integer frame index `frame`, returning physical Rec.709 linear nits.
// Diffuse scene fills [0..95 nits], while HDR specular sun/glints reach up to 1000 nits.
inline LinearRgbNits evalWorldLinearNits(float u, float v, uint32_t refW, uint32_t refH, uint32_t frame) {
    const float t = static_cast<float>(frame);
    const float px = u * static_cast<float>(refW);
    const float py = v * static_cast<float>(refH);

    // 1. Gradients: continuous deep twilight-to-warm-horizon sky + precision banding test ramp + radial sun glow.
    const float skyT = std::clamp(v / 0.48f, 0.0f, 1.0f);
    LinearRgbNits col{};
    col.r = 3.5f + 54.0f * std::pow(skyT, 1.55f) + 8.0f * u;
    col.g = 9.0f + 44.0f * std::pow(skyT, 1.25f);
    col.b = 26.0f + 38.0f * (1.0f - 0.55f * skyT);

    // Radial solar glow (smooth gradient up to ~950 nits at core for HDR10, rolled off smoothly for SDR).
    const float sunCx = 0.74f * static_cast<float>(refW) + 28.0f * std::sin(t * 0.07f);
    const float sunCy = 0.21f * static_cast<float>(refH);
    const float dxSun = (px - sunCx) / static_cast<float>(refH);
    const float dySun = (py - sunCy) / static_cast<float>(refH);
    const float r2Sun = dxSun * dxSun + dySun * dySun;
    const float sunHalo = 72.0f * std::exp(-r2Sun * 38.0f);
    const float sunCore = 860.0f * std::exp(-r2Sun * 1150.0f);
    col.r += sunHalo * 1.15f + sunCore * 1.05f;
    col.g += sunHalo * 0.94f + sunCore * 0.98f;
    col.b += sunHalo * 0.62f + sunCore * 0.86f;

    // Ultra-clean monotonic horizontal luminance gradient strip in upper-right sky (banding & PQ transfer check).
    if (u >= 0.52f && u <= 0.96f && v >= 0.04f && v <= 0.11f) {
        const float ramp = (u - 0.52f) / 0.44f;
        const float baseNits = 2.0f + 88.0f * ramp;
        col.r = baseNits * 0.96f;
        col.g = baseNits * 0.98f;
        col.b = baseNits * 1.00f;
    }

    // 2. Foliage: sub-pixel camera pan (+6.5 px/frame, +1.25 px/frame) + wind-swaying multi-scale canopy & grass.
    const float panX = px + t * 6.5f;
    const float panY = py + t * 1.25f;
    const float ridge = 0.36f + 0.045f * std::sin(panX * 0.0042f) + 0.022f * std::cos(panX * 0.011f);
    if (v >= ridge) {
        const float wind = 2.4f * std::sin(t * 0.22f + py * 0.031f) + 1.1f * std::cos(t * 0.37f + px * 0.019f);
        const float fx = (panX + wind) * 0.055f;
        const float fy = panY * 0.062f;
        const float canopy = fbmFoliage(fx, fy, 0xA511E9B3u);
        const float fineLeaves = valueNoise2d((panX + wind * 1.4f) * 0.38f, panY * 0.41f, 0x51F011A6u);
        const float microVeins = 0.5f + 0.5f * std::sin((panX + wind) * 1.35f + fineLeaves * 4.2f)
                                            * std::cos(panY * 1.25f - canopy * 3.7f);
        const float leafLit = std::clamp((canopy * 0.62f + fineLeaves * 0.38f) * (0.65f + 0.55f * microVeins), 0.0f, 1.35f);
        const float depthShade = 0.45f + 0.65f * std::clamp((v - ridge) / 0.58f, 0.0f, 1.0f);

        col.r = (4.5f + 29.0f * leafLit * leafLit) * depthShade;
        col.g = (9.0f + 56.0f * leafLit) * depthShade;
        col.b = (3.5f + 16.0f * leafLit) * depthShade;

        // Sunlit specular leaf tips (tests fine HDR detail vs SDR compression grain).
        if (fineLeaves > 0.80f && microVeins > 0.72f) {
            const float glint = (fineLeaves - 0.80f) * (microVeins - 0.72f) * 720.0f;
            col.r += glint * 0.95f;
            col.g += glint * 1.10f;
            col.b += glint * 0.60f;
        }
    }

    // Foreground swaying thin grass blades along lower region (v in [0.68, 1.0]).
    if (v >= 0.68f) {
        const float bladeRegion = (1.0f - v) / 0.32f; // 1 at top of grass, 0 at bottom
        const float bladePitch = 7.5f;
        const float worldBladeX = px + t * 9.25f;
        const int32_t bladeId = static_cast<int32_t>(std::floor(worldBladeX / bladePitch));
        const float bladeHeight = 0.35f + 0.60f * hash01(bladeId, 17, 0x77A55B1Du);
        if ((1.0f - bladeRegion) <= bladeHeight + 0.15f) {
            const float sway = (4.2f * bladeRegion * bladeRegion) *
                std::sin(t * 0.29f + static_cast<float>(bladeId) * 0.73f);
            const float center = (static_cast<float>(bladeId) + 0.5f) * bladePitch + sway;
            const float dist = std::fabs(worldBladeX - center);
            const float halfWidth = 0.65f + 0.75f * (1.0f - bladeRegion);
            if (dist < halfWidth + 0.75f) {
                const float cov = std::clamp(halfWidth + 0.5f - dist, 0.0f, 1.0f);
                const float tipBright = 0.55f + 0.85f * bladeRegion;
                const float gr = 12.0f * tipBright;
                const float gg = 44.0f * tipBright;
                const float gb = 8.0f * tipBright;
                col.r = col.r * (1.0f - cov) + gr * cov;
                col.g = col.g * (1.0f - cov) + gg * cov;
                col.b = col.b * (1.0f - cov) + gb * cov;
            }
        }
    }

    // 3. Motion: fast counter-moving parallax foreground pillars & diagonal cables (-14.0 px/frame).
    if (v >= 0.22f && v <= 0.88f) {
        const float period = 420.0f;
        float relX = std::fmod(px - (-t * 14.0f), period);
        if (relX < 0.0f) relX += period;
        // Crisp metallic structural bar (width 34 px) creating sharp disocclusion over foliage.
        if (relX >= 40.0f && relX < 74.0f) {
            const float barU = (relX - 40.0f) / 34.0f;
            const float highlight = std::exp(-std::pow((barU - 0.24f) * 7.0f, 2.0f));
            col.r = 14.0f + 78.0f * highlight;
            col.g = 16.0f + 82.0f * highlight;
            col.b = 20.0f + 88.0f * highlight;
            // Diagonal orange-gold warning chevron stripes inside the moving pillar.
            const float stripePhase = std::fmod(py + relX * 1.25f, 36.0f);
            if (stripePhase < 12.0f) {
                col.r = 68.0f + 45.0f * highlight;
                col.g = 38.0f + 28.0f * highlight;
                col.b = 5.0f + 8.0f * highlight;
            }
        }
        // Thin diagonal tension cable (1.6 px anti-aliased) testing sub-pixel motion reconstruction.
        const float cableY = 0.25f * static_cast<float>(refH) + (relX / period) * 0.52f * static_cast<float>(refH);
        const float dCable = std::fabs(py - cableY);
        if (dCable < 1.5f) {
            const float cov = std::clamp(1.35f - dCable, 0.0f, 1.0f);
            col.r = col.r * (1.0f - cov) + 82.0f * cov;
            col.g = col.g * (1.0f - cov) + 86.0f * cov;
            col.b = col.b * (1.0f - cov) + 92.0f * cov;
        }
    }

    return col;
}

// 4. HUD overlay composited at native output pixel coordinates (x, y) over linear scene nits.
inline LinearRgbNits applyHudOverlayNits(LinearRgbNits base,
                                         uint32_t x,
                                         uint32_t y,
                                         uint32_t w,
                                         uint32_t h,
                                         uint32_t frame,
                                         float hudPaperWhiteNits) {
    // (a) Top-left Health / Stamina HUD bars with 1px crisp border and smooth fill gradient.
    const uint32_t barX0 = w * 3 / 100;
    const uint32_t barX1 = w * 23 / 100;
    const uint32_t hpY0 = h * 4 / 100;
    const uint32_t hpY1 = hpY0 + std::max(14u, h * 18 / 1000);
    if (x >= barX0 && x < barX1 && y >= hpY0 && y < hpY1) {
        const bool border = (x == barX0 || x + 1 == barX1 || y == hpY0 || y + 1 == hpY1);
        if (border) {
            return {hudPaperWhiteNits, hudPaperWhiteNits, hudPaperWhiteNits};
        }
        const float fillT = static_cast<float>(x - barX0) / static_cast<float>(std::max(1u, barX1 - barX0));
        if (fillT < 0.82f) {
            const float grad = 0.45f + 0.55f * (fillT / 0.82f);
            return {10.0f * grad, 68.0f * grad, 26.0f * grad};
        }
        return {base.r * 0.25f, base.g * 0.25f, base.b * 0.25f};
    }

    // (b) Bottom-left framed rectangular minimap with moving 'N' cardinal marker & waypoint.
    const uint32_t mapX0 = w * 3 / 100;
    const uint32_t mapW = std::max(120u, w * 12 / 100);
    const uint32_t mapH = std::max(96u, h * 16 / 100);
    const uint32_t mapY1 = h * 94 / 100;
    const uint32_t mapY0 = mapY1 > mapH ? mapY1 - mapH : 0u;
    const uint32_t mapX1 = std::min(w, mapX0 + mapW);
    if (x >= mapX0 && x < mapX1 && y >= mapY0 && y < mapY1) {
        const bool outerBorder = (x < mapX0 + 2 || x + 2 >= mapX1 || y < mapY0 + 2 || y + 2 >= mapY1);
        if (outerBorder) {
            return {hudPaperWhiteNits * 0.92f, hudPaperWhiteNits * 0.92f, hudPaperWhiteNits * 0.95f};
        }
        // Translucent dark radar plate + panning grid lines inside minimap.
        LinearRgbNits plate{base.r * 0.20f + 2.0f, base.g * 0.24f + 4.0f, base.b * 0.22f + 5.0f};
        const uint32_t gx = (x - mapX0 + frame * 2u) % 24u;
        const uint32_t gy = (y - mapY0 + frame) % 24u;
        if (gx == 0 || gy == 0) {
            plate.r += 8.0f;
            plate.g += 16.0f;
            plate.b += 14.0f;
        }
        // Player center chevron dot.
        const int32_t cx = static_cast<int32_t>((mapX0 + mapX1) / 2);
        const int32_t cy = static_cast<int32_t>((mapY0 + mapY1) / 2);
        if (std::abs(static_cast<int32_t>(x) - cx) <= 2 && std::abs(static_cast<int32_t>(y) - cy) <= 2) {
            return {hudPaperWhiteNits, hudPaperWhiteNits * 0.85f, 12.0f};
        }
        return plate;
    }
    // Moving 'N' cardinal badge orbiting along the top edge of the minimap frame.
    const int32_t northCx = static_cast<int32_t>(mapX0 + mapW / 2) +
        static_cast<int32_t>(std::lround(std::sin(static_cast<double>(frame) * 0.09) * (mapW * 0.34)));
    const int32_t northY0 = static_cast<int32_t>(mapY0) - 6;
    const int glyphScale = std::max(1, static_cast<int>(h / 540));
    if (sampleBitmapText("N", static_cast<int>(x) - (northCx - 3 * glyphScale),
                         static_cast<int>(y) - northY0, glyphScale)) {
        return {hudPaperWhiteNits, hudPaperWhiteNits, hudPaperWhiteNits};
    }

    // (c) Center 1-pixel precision crosshair with 1px dark outline.
    const int32_t midX = static_cast<int32_t>(w / 2);
    const int32_t midY = static_cast<int32_t>(h / 2);
    const int32_t dx = std::abs(static_cast<int32_t>(x) - midX);
    const int32_t dy = std::abs(static_cast<int32_t>(y) - midY);
    const int32_t arm = std::max(8, static_cast<int32_t>(h / 90));
    const int32_t gap = std::max(2, static_cast<int32_t>(h / 360));
    if ((dy == 0 && dx >= gap && dx <= arm) || (dx == 0 && dy >= gap && dy <= arm)) {
        return {hudPaperWhiteNits, hudPaperWhiteNits, hudPaperWhiteNits};
    }
    if ((dy == 1 && dx >= gap && dx <= arm) || (dx == 1 && dy >= gap && dy <= arm)) {
        return {1.0f, 1.0f, 1.0f};
    }

    // (d) Bottom-center crisp HUD / game subtitle glyphs (half over translucent backing, half directly over foliage).
    static constexpr std::string_view kCaption = "RX6700XT M0 | MOTION FOLIAGE HUD GRAD";
    const int textScale = std::max(1, static_cast<int>(h / 360));
    const int textW = static_cast<int>(kCaption.size()) * 6 * textScale;
    const int textH = 7 * textScale;
    const int textX0 = static_cast<int>(w / 2) - textW / 2;
    const int textY0 = static_cast<int>(h * 88 / 100);
    const int rx = static_cast<int>(x) - textX0;
    const int ry = static_cast<int>(y) - textY0;
    if (rx >= -6 && rx < textW + 6 && ry >= -4 && ry < textH + 4) {
        if (sampleBitmapText(kCaption, rx, ry, textScale)) {
            return {hudPaperWhiteNits, hudPaperWhiteNits, hudPaperWhiteNits};
        }
        if (sampleBitmapText(kCaption, rx - 1, ry - 1, textScale)) {
            return {0.8f, 0.8f, 0.8f};
        }
        // Left half sits on a dark subtitle plate; right half floats directly over moving foliage to expose halos.
        if (rx < textW / 2) {
            return {base.r * 0.28f, base.g * 0.28f, base.b * 0.28f};
        }
    }

    return base;
}

// Smooth shoulder roll-off mapping physical linear nits into SDR [0..1] linear Rec.709:
// 1:1 linear match below 80 nits (0.80), smooth hyperbolic shoulder above 80 nits -> asymptotically 1.0.
inline float nitsToSdrLinear01(float nits) {
    const float x = std::max(0.0f, nits) * 0.01f; // 100 nits = 1.0
    if (x <= 0.80f) return x;
    const float excess = x - 0.80f;
    return 0.80f + 0.20f * (excess / (excess + 0.20f));
}

inline float bt709Oetf(float linear01) {
    const float l = std::clamp(linear01, 0.0f, 1.0f);
    if (l < 0.0180539685f) return 4.5f * l;
    return 1.0992968268f * std::pow(l, 0.45f) - 0.0992968268f;
}

// SMPTE ST 2084 (PQ) OETF: linear nits [0..10000] -> non-linear PQ [0..1].
inline float pqOetfFromNits(float nits) {
    const float y = std::clamp(nits / 10000.0f, 0.0f, 1.0f);
    constexpr float m1 = 2610.0f / 16384.0f;
    constexpr float m2 = (2523.0f / 4096.0f) * 128.0f;
    constexpr float c1 = 3424.0f / 4096.0f;
    constexpr float c2 = (2413.0f / 4096.0f) * 32.0f;
    constexpr float c3 = (2392.0f / 4096.0f) * 32.0f;
    const float ym1 = std::pow(y, m1);
    const float num = c1 + c2 * ym1;
    const float den = 1.0f + c3 * ym1;
    return std::pow(num / den, m2);
}

// ITU-R BT.2087 linear gamut conversion from Rec.709 primaries to Rec.2020 primaries.
inline LinearRgbNits rec709ToRec2020Linear(LinearRgbNits c) {
    return {
        std::max(0.0f, 0.6274040f * c.r + 0.3292820f * c.g + 0.0433136f * c.b),
        std::max(0.0f, 0.0690970f * c.r + 0.9195400f * c.g + 0.0113612f * c.b),
        std::max(0.0f, 0.0163916f * c.r + 0.0880132f * c.g + 0.8955950f * c.b),
    };
}

} // namespace detail

inline std::array<SyntheticRoi, 4> syntheticSceneRois(uint32_t width, uint32_t height) {
    return {{
        {"gradients", 0u, 0u, width, height * 36u / 100u},
        {"foliage", 0u, height * 38u / 100u, width, height * 54u / 100u},
        {"motion", 0u, height * 22u / 100u, width, height * 66u / 100u},
        {"hud", 0u, height * 78u / 100u, width, height * 20u / 100u},
    }};
}

// Renders one frame of physical linear Rec.709 scene radiance (width x height) before OETF/YUV encoding.
inline void renderSyntheticLinearFrame(uint32_t width,
                                       uint32_t height,
                                       uint32_t frameIndex,
                                       SyntheticPreset preset,
                                       bool hdrPaperWhite200Nits,
                                       std::vector<LinearRgbNits>& outPixels) {
    outPixels.resize(static_cast<size_t>(width) * height);
    const float hudWhite = hdrPaperWhite200Nits ? 200.0f : 100.0f;

    if (preset == SyntheticPreset::NativeComposite) {
        for (uint32_t y = 0; y < height; ++y) {
            const float v = (static_cast<float>(y) + 0.5f) / static_cast<float>(height);
            auto* row = outPixels.data() + static_cast<size_t>(y) * width;
            for (uint32_t x = 0; x < width; ++x) {
                const float u = (static_cast<float>(x) + 0.5f) / static_cast<float>(width);
                const auto world = detail::evalWorldLinearNits(u, v, width, height, frameIndex);
                row[x] = detail::applyHudOverlayNits(world, x, y, width, height, frameIndex, hudWhite);
            }
        }
        return;
    }

    // Prescaled720WithHud: render world at 2/3 extent (e.g. 1280x720 for 1920x1080),
    // bilinear-upscale world to (width x height), then overlay crisp native-resolution HUD.
    const uint32_t lowW = std::max(2u, (width * 2u / 3u) & ~1u);
    const uint32_t lowH = std::max(2u, (height * 2u / 3u) & ~1u);
    std::vector<LinearRgbNits> lowWorld(static_cast<size_t>(lowW) * lowH);
    for (uint32_t ly = 0; ly < lowH; ++ly) {
        const float v = (static_cast<float>(ly) + 0.5f) / static_cast<float>(lowH);
        auto* lrow = lowWorld.data() + static_cast<size_t>(ly) * lowW;
        for (uint32_t lx = 0; lx < lowW; ++lx) {
            const float u = (static_cast<float>(lx) + 0.5f) / static_cast<float>(lowW);
            lrow[lx] = detail::evalWorldLinearNits(u, v, width, height, frameIndex);
        }
    }

    for (uint32_t y = 0; y < height; ++y) {
        const float sy = ((static_cast<float>(y) + 0.5f) * static_cast<float>(lowH) / static_cast<float>(height)) - 0.5f;
        const int y0 = std::clamp(static_cast<int>(std::floor(sy)), 0, static_cast<int>(lowH) - 1);
        const int y1 = std::min(static_cast<int>(lowH) - 1, y0 + 1);
        const float wy = std::clamp(sy - static_cast<float>(y0), 0.0f, 1.0f);
        auto* row = outPixels.data() + static_cast<size_t>(y) * width;
        for (uint32_t x = 0; x < width; ++x) {
            const float sx = ((static_cast<float>(x) + 0.5f) * static_cast<float>(lowW) / static_cast<float>(width)) - 0.5f;
            const int x0 = std::clamp(static_cast<int>(std::floor(sx)), 0, static_cast<int>(lowW) - 1);
            const int x1 = std::min(static_cast<int>(lowW) - 1, x0 + 1);
            const float wx = std::clamp(sx - static_cast<float>(x0), 0.0f, 1.0f);

            const auto& p00 = lowWorld[static_cast<size_t>(y0) * lowW + static_cast<size_t>(x0)];
            const auto& p10 = lowWorld[static_cast<size_t>(y0) * lowW + static_cast<size_t>(x1)];
            const auto& p01 = lowWorld[static_cast<size_t>(y1) * lowW + static_cast<size_t>(x0)];
            const auto& p11 = lowWorld[static_cast<size_t>(y1) * lowW + static_cast<size_t>(x1)];

            LinearRgbNits world{};
            world.r = (p00.r * (1.0f - wx) + p10.r * wx) * (1.0f - wy) + (p01.r * (1.0f - wx) + p11.r * wx) * wy;
            world.g = (p00.g * (1.0f - wx) + p10.g * wx) * (1.0f - wy) + (p01.g * (1.0f - wx) + p11.g * wx) * wy;
            world.b = (p00.b * (1.0f - wx) + p10.b * wx) * (1.0f - wy) + (p01.b * (1.0f - wx) + p11.b * wx) * wy;
            row[x] = detail::applyHudOverlayNits(world, x, y, width, height, frameIndex, hudWhite);
        }
    }
}

// Encodes one frame into planar 8-bit limited-range BT.709 YUV420P (size = W*H*3/2 bytes).
inline void encodeSyntheticSdrYuv420p(uint32_t width,
                                      uint32_t height,
                                      uint32_t frameIndex,
                                      SyntheticPreset preset,
                                      std::vector<uint8_t>& outPlanarYuv420p) {
    const uint32_t cw = width / 2;
    const uint32_t ch = height / 2;
    const size_t ySize = static_cast<size_t>(width) * height;
    const size_t cSize = static_cast<size_t>(cw) * ch;
    outPlanarYuv420p.resize(ySize + 2 * cSize);

    std::vector<LinearRgbNits> linear;
    renderSyntheticLinearFrame(width, height, frameIndex, preset, false, linear);

    uint8_t* yPlane = outPlanarYuv420p.data();
    uint8_t* uPlane = yPlane + ySize;
    uint8_t* vPlane = uPlane + cSize;

    auto toPrime = [](const LinearRgbNits& px, float& rp, float& gp, float& bp) {
        rp = detail::bt709Oetf(detail::nitsToSdrLinear01(px.r));
        gp = detail::bt709Oetf(detail::nitsToSdrLinear01(px.g));
        bp = detail::bt709Oetf(detail::nitsToSdrLinear01(px.b));
    };

    for (uint32_t by = 0; by < ch; ++by) {
        for (uint32_t bx = 0; bx < cw; ++bx) {
            float sumCb = 0.0f;
            float sumCr = 0.0f;
            for (uint32_t dy = 0; dy < 2; ++dy) {
                for (uint32_t dx = 0; dx < 2; ++dx) {
                    const uint32_t x = bx * 2 + dx;
                    const uint32_t y = by * 2 + dy;
                    float rp = 0.0f, gp = 0.0f, bp = 0.0f;
                    toPrime(linear[static_cast<size_t>(y) * width + x], rp, gp, bp);
                    // ITU-R BT.709 limited-range 8-bit luma & chroma
                    const float yNorm = 0.2126f * rp + 0.7152f * gp + 0.0722f * bp;
                    const float cbNorm = (bp - yNorm) / 1.8556f;
                    const float crNorm = (rp - yNorm) / 1.5748f;
                    const int yCode = std::clamp(static_cast<int>(std::lround(16.0f + 219.0f * yNorm)), 16, 235);
                    yPlane[static_cast<size_t>(y) * width + x] = static_cast<uint8_t>(yCode);
                    sumCb += cbNorm;
                    sumCr += crNorm;
                }
            }
            const int uCode = std::clamp(static_cast<int>(std::lround(128.0f + 224.0f * (sumCb * 0.25f))), 16, 240);
            const int vCode = std::clamp(static_cast<int>(std::lround(128.0f + 224.0f * (sumCr * 0.25f))), 16, 240);
            uPlane[static_cast<size_t>(by) * cw + bx] = static_cast<uint8_t>(uCode);
            vPlane[static_cast<size_t>(by) * cw + bx] = static_cast<uint8_t>(vCode);
        }
    }
}

// Encodes the identical physical scene into planar 10-bit limited-range BT.2020 NCL PQ YUV420P10LE
// (size = W*H*3/2 uint16_t elements, little-endian in memory on x64 Windows).
inline void encodeSyntheticHdr10Yuv420p10le(uint32_t width,
                                            uint32_t height,
                                            uint32_t frameIndex,
                                            SyntheticPreset preset,
                                            std::vector<uint16_t>& outPlanarYuv420p10le) {
    const uint32_t cw = width / 2;
    const uint32_t ch = height / 2;
    const size_t ySize = static_cast<size_t>(width) * height;
    const size_t cSize = static_cast<size_t>(cw) * ch;
    outPlanarYuv420p10le.resize(ySize + 2 * cSize);

    std::vector<LinearRgbNits> linear;
    renderSyntheticLinearFrame(width, height, frameIndex, preset, true, linear);

    uint16_t* yPlane = outPlanarYuv420p10le.data();
    uint16_t* uPlane = yPlane + ySize;
    uint16_t* vPlane = uPlane + cSize;

    auto toPqPrime = [](const LinearRgbNits& px709, float& rp, float& gp, float& bp) {
        const auto px2020 = detail::rec709ToRec2020Linear(px709);
        rp = detail::pqOetfFromNits(px2020.r);
        gp = detail::pqOetfFromNits(px2020.g);
        bp = detail::pqOetfFromNits(px2020.b);
    };

    for (uint32_t by = 0; by < ch; ++by) {
        for (uint32_t bx = 0; bx < cw; ++bx) {
            float sumCb = 0.0f;
            float sumCr = 0.0f;
            for (uint32_t dy = 0; dy < 2; ++dy) {
                for (uint32_t dx = 0; dx < 2; ++dx) {
                    const uint32_t x = bx * 2 + dx;
                    const uint32_t y = by * 2 + dy;
                    float rp = 0.0f, gp = 0.0f, bp = 0.0f;
                    toPqPrime(linear[static_cast<size_t>(y) * width + x], rp, gp, bp);
                    // ITU-R BT.2020 NCL limited-range 10-bit luma & chroma
                    const float yNorm = 0.2627f * rp + 0.6780f * gp + 0.0593f * bp;
                    const float cbNorm = (bp - yNorm) / 1.8814f;
                    const float crNorm = (rp - yNorm) / 1.4746f;
                    const int yCode = std::clamp(static_cast<int>(std::lround(64.0f + 876.0f * yNorm)), 64, 940);
                    yPlane[static_cast<size_t>(y) * width + x] = static_cast<uint16_t>(yCode);
                    sumCb += cbNorm;
                    sumCr += crNorm;
                }
            }
            const int uCode = std::clamp(static_cast<int>(std::lround(512.0f + 896.0f * (sumCb * 0.25f))), 64, 960);
            const int vCode = std::clamp(static_cast<int>(std::lround(512.0f + 896.0f * (sumCr * 0.25f))), 64, 960);
            uPlane[static_cast<size_t>(by) * cw + bx] = static_cast<uint16_t>(uCode);
            vPlane[static_cast<size_t>(by) * cw + bx] = static_cast<uint16_t>(vCode);
        }
    }
}

} // namespace veyra::diagnostics
