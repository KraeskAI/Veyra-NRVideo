// SPDX-License-Identifier: GPL-3.0-only
// Opt-in HDR-aware perceptual detail restoration (M4):
// Operates on linear working RGBA16F (BT.709 scRGB where 1.0 = 80 cd/m2 for HDR,
// linear BT.709 [0..1] for SDR) using exact perceptual transfer luminance
// (ST.2084 PQ BT.2020 in HDR, sRGB BT.709 in SDR).
//
// Preserves:
// - PQ/SDR transfer curve (zero-DC Laplacian -> 0 delta on smooth gradients)
// - HUD & text legibility (high local contrast / step-edge attenuation + strict clamping)
// - Wide-gamut chromaticity & highlight/shadow headroom (scalar ratio + gamut ceiling)
#include "HdrColor.hlsli"

Texture2D<float4> Input : register(t0);
RWTexture2D<float4> Output : register(u0);

cbuffer Params : register(b0)
{
    uint2 extent;
    float strength;
    float hdrWorking;
    uint4 pad;
};

static const uint Block = 16;
static const int Radius = 1;
static const uint Tile = Block + 2 * Radius;
static const float3 Luma709 = float3(0.2126, 0.7152, 0.0722);
static const float3 Luma2020 = float3(0.2627, 0.6780, 0.0593);

groupshared float lumaTile[Tile][Tile];

float PqOetfScalar(float yNorm)
{
    const float p = pow(saturate(yNorm), 2610.0 / 16384.0);
    return pow((3424.0 / 4096.0 + (2413.0 / 128.0) * p) / (1.0 + (2392.0 / 128.0) * p), 2523.0 / 32.0);
}

float PqEotfScalar(float pq)
{
    const float p = pow(saturate(pq), 32.0 / 2523.0);
    return pow(max(p - 3424.0 / 4096.0, 0.0) / max(2413.0 / 128.0 - (2392.0 / 128.0) * p, 1e-6), 16384.0 / 2610.0);
}

float SrgbOetfScalar(float y)
{
    const float c = saturate(y);
    return (c <= 0.0031308) ? (12.92 * c) : (1.055 * pow(c, 1.0 / 2.4) - 0.055);
}

float SrgbEotfScalar(float s)
{
    const float c = saturate(s);
    return (c <= 0.04045) ? (c / 12.92) : pow((c + 0.055) / 1.055, 2.4);
}

float ComputeLinearLuma(float3 rgb, bool hdr)
{
    if (hdr) {
        return dot(max(HdrTo2020(rgb), 0.0), Luma2020);
    }
    return dot(max(rgb, 0.0), Luma709);
}

float EncodePerceptual(float y, bool hdr)
{
    return hdr ? PqOetfScalar(y * 0.008) : SrgbOetfScalar(y);
}

float DecodePerceptual(float p, bool hdr)
{
    return hdr ? (PqEotfScalar(p) * 125.0) : SrgbEotfScalar(p);
}

[numthreads(16, 16, 1)]
void main(uint3 group : SV_GroupID, uint3 local : SV_GroupThreadID, uint thread : SV_GroupIndex)
{
    const bool hdr = hdrWorking > 0.5;
    const uint2 origin = group.xy * Block;

    for (uint i = thread; i < Tile * Tile; i += Block * Block) {
        const int2 at = clamp(int2(origin) + int2(i % Tile, i / Tile) - Radius,
                              int2(0, 0), int2(extent) - 1);
        const float3 rgb = Input.Load(int3(at, 0)).rgb;
        lumaTile[i / Tile][i % Tile] = EncodePerceptual(ComputeLinearLuma(rgb, hdr), hdr);
    }
    GroupMemoryBarrierWithGroupSync();

    const uint2 at = origin + local.xy;
    if (any(at >= extent)) {
        return;
    }

    const float4 source = Input.Load(int3(at, 0));
    if (strength <= 0.0) {
        Output[at] = source;
        return;
    }

    const float yC = ComputeLinearLuma(source.rgb, hdr);
    if (yC <= 1e-6) {
        Output[at] = source;
        return;
    }

    const uint lx = local.x + Radius;
    const uint ly = local.y + Radius;

    const float pUL = lumaTile[ly - 1][lx - 1];
    const float pU  = lumaTile[ly - 1][lx];
    const float pUR = lumaTile[ly - 1][lx + 1];
    const float pL  = lumaTile[ly][lx - 1];
    const float pC  = lumaTile[ly][lx];
    const float pR  = lumaTile[ly][lx + 1];
    const float pDL = lumaTile[ly + 1][lx - 1];
    const float pD  = lumaTile[ly + 1][lx];
    const float pDR = lumaTile[ly + 1][lx + 1];

    // Zero-DC Gaussian high-pass detail (identically 0 on linear/planar gradients).
    const float meanBlur = (2.0 * (pL + pR + pU + pD) + (pUL + pUR + pDL + pDR)) * (1.0 / 12.0);
    const float detail = pC - meanBlur;

    const float min3 = min(min(min(pUL, pU), min(pUR, pL)), min(min(pC, pR), min(min(pDL, pD), pDR)));
    const float max3 = max(max(max(pUL, pU), max(pUR, pL)), max(max(pC, pR), max(max(pDL, pD), pDR)));
    const float localContrast = max3 - min3;

    // Quantization / smooth-gradient noise-floor coring.
    const float coring = hdr ? 0.0025 : 0.0040;
    const float detailMag = abs(detail);
    if (detailMag <= coring) {
        Output[at] = source;
        return;
    }
    const float coredDetail = ((detail >= 0.0) ? 1.0 : -1.0) * (detailMag - coring);

    // HUD & sharp step-edge legibility protection.
    const float contrastGate = smoothstep(hdr ? 0.18 : 0.24, hdr ? 0.36 : 0.48, localContrast);
    const float edgeSpan = max(abs(pR - pL), abs(pD - pU));
    const float stepGate = smoothstep(hdr ? 0.16 : 0.22, hdr ? 0.34 : 0.44, edgeSpan);
    const float hudProtect = saturate(max(contrastGate, stepGate));

    // Transfer-boundary roll-off (protects deep shadows and per-channel highlights from clipping).
    const float3 c2020 = hdr ? HdrTo2020(source.rgb) : source.rgb;
    const float maxChannel = max(c2020.r, max(c2020.g, c2020.b));
    const float pHighlight = max(pC, EncodePerceptual(max(maxChannel, 0.0), hdr));
    const float shadowGate = hdr ? smoothstep(0.05, 0.15, pC) : smoothstep(0.03, 0.12, pC);
    const float highlightGate = hdr ? (1.0 - smoothstep(0.68, 0.88, pHighlight)) : (1.0 - smoothstep(0.82, 0.96, pHighlight));

    const float maxGain = hdr ? 0.85 : 0.75;
    const float gain = saturate(strength) * maxGain * shadowGate * highlightGate * (1.0 - 0.90 * hudProtect);
    if (gain <= 1e-6) {
        Output[at] = source;
        return;
    }

    // Anti-halo clamping: strict local [min3, max3] on high-contrast/HUD edges,
    // small bounded margin on soft mid-contrast textures.
    const float maxMargin = hdr ? 0.012 : 0.016;
    const float margin = min(0.08 * localContrast * (1.0 - hudProtect) * shadowGate * highlightGate, maxMargin);
    const float maxDeltaP = hdr ? 0.045 : 0.055;
    const float loP = max(0.0, max(min3 - margin, pC - maxDeltaP));
    const float hiP = min(1.0, min(max3 + margin, pC + maxDeltaP));
    const float pTarget = clamp(pC + gain * coredDetail, loP, hiP);
    if (abs(pTarget - pC) <= 1e-6) {
        Output[at] = source;
        return;
    }

    const float yTarget = DecodePerceptual(pTarget, hdr);
    float scale = clamp(yTarget / yC, 0.5, 2.0);

    // Hard gamut & clipping guard (preserves BT.2020 chromaticity and negative BT.709 components).
    if (maxChannel > 1e-6) {
        scale = min(scale, (hdr ? 125.0 : 1.0) / maxChannel);
    }

    Output[at] = float4(source.rgb * scale, source.a);
}
