// SPDX-License-Identifier: GPL-3.0-only
// Content-aware compression artifact restoration (M3):
// Combines 8x8/16x16 DCT block-boundary deblocking, edge mosquito-noise deringing,
// and isotropic codec-grain preservation in linear working space (SDR & HDR10 scRGB).
Texture2D<float4> Input : register(t0);
RWTexture2D<float4> Output : register(u0);

cbuffer Params : register(b0)
{
    uint2 extent;
    float strength;
    float hdrWorking;
    uint priorScaled;   // 1 when SmartSr/contentAwareDescale already descaled to render extent
    float grainRatio;   // isotropic HF energy ratio from probe (0 if unknown)
    uint2 pad;
};

static const uint Block = 16;
static const int Radius = 2;
static const uint Tile = Block + 2 * Radius;
static const float3 Luma709 = float3(0.2126, 0.7152, 0.0722);
static const float Spatial[5] = {0.13533528, 0.60653066, 1.0, 0.60653066, 0.13533528};

groupshared float4 pixels[Tile][Tile];

float4 LoadTile(int2 localPos, int ox, int oy)
{
    return pixels[localPos.y + Radius + oy][localPos.x + Radius + ox];
}

[numthreads(16, 16, 1)]
void main(uint3 group : SV_GroupID, uint3 local : SV_GroupThreadID, uint thread : SV_GroupIndex)
{
    const uint2 origin = group.xy * Block;
    for (uint i = thread; i < Tile * Tile; i += Block * Block) {
        const int2 at = clamp(int2(origin) + int2(i % Tile, i / Tile) - Radius,
                              int2(0, 0), int2(extent) - 1);
        const float3 rgb = Input.Load(int3(at, 0)).rgb;
        pixels[i / Tile][i % Tile] = float4(rgb, dot(rgb, Luma709));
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

    const int2 lp = int2(local.xy);
    const float4 center = LoadTile(lp, 0, 0);
    const float light = abs(center.w);
    const bool hdr = hdrWorking > 0.5;
    const float lumaUnit = hdr ? (0.004 + 0.022 * light) : (0.008 + 0.036 * light);
    const float chromaUnit = hdr ? (0.008 + 0.042 * light) : (0.016 + 0.048 * light);

    // 1. 8x8 / 16x16 DCT block-boundary discontinuity detector.
    // True HUD/text edges have large steps (> 8 * lumaUnit) and are protected.
    float blockWeight = 0.0;
    const float lC = center.w;
    const float lL1 = LoadTile(lp, -1, 0).w;
    const float lR1 = LoadTile(lp, 1, 0).w;
    const float lU1 = LoadTile(lp, 0, -1).w;
    const float lD1 = LoadTile(lp, 0, 1).w;

    if (priorScaled == 0u) {
        if ((at.x & 7u) == 0u) {
            const float stepX = abs(lC - lL1);
            const float inGrad = max(abs(lR1 - lC), abs(lL1 - LoadTile(lp, -2, 0).w));
            if (stepX > 1.35 * inGrad && stepX < 8.0 * lumaUnit) {
                const float macroBoost = ((at.x & 15u) == 0u) ? 1.15 : 1.0;
                blockWeight = max(blockWeight, saturate((stepX - inGrad) / (2.5 * lumaUnit)) * macroBoost);
            }
        } else if (((at.x + 1u) & 7u) == 0u) {
            const float stepX = abs(lR1 - lC);
            const float inGrad = max(abs(lC - lL1), abs(LoadTile(lp, 2, 0).w - lR1));
            if (stepX > 1.35 * inGrad && stepX < 8.0 * lumaUnit) {
                const float macroBoost = (((at.x + 1u) & 15u) == 0u) ? 1.15 : 1.0;
                blockWeight = max(blockWeight, saturate((stepX - inGrad) / (2.5 * lumaUnit)) * macroBoost);
            }
        }
        if ((at.y & 7u) == 0u) {
            const float stepY = abs(lC - lU1);
            const float inGrad = max(abs(lD1 - lC), abs(lU1 - LoadTile(lp, 0, -2).w));
            if (stepY > 1.35 * inGrad && stepY < 8.0 * lumaUnit) {
                const float macroBoost = ((at.y & 15u) == 0u) ? 1.15 : 1.0;
                blockWeight = max(blockWeight, saturate((stepY - inGrad) / (2.5 * lumaUnit)) * macroBoost);
            }
        } else if (((at.y + 1u) & 7u) == 0u) {
            const float stepY = abs(lD1 - lC);
            const float inGrad = max(abs(lC - lU1), abs(LoadTile(lp, 0, 2).w - lD1));
            if (stepY > 1.35 * inGrad && stepY < 8.0 * lumaUnit) {
                const float macroBoost = (((at.y + 1u) & 15u) == 0u) ? 1.15 : 1.0;
                blockWeight = max(blockWeight, saturate((stepY - inGrad) / (2.5 * lumaUnit)) * macroBoost);
            }
        }
    }
    blockWeight = saturate(blockWeight);

    // 2. Local isotropic grain vs mosquito ringing near edges.
    const float lap = abs(lC - 0.25 * (lL1 + lR1 + lU1 + lD1));
    const float localEdge = max(abs(lR1 - lL1), abs(lD1 - lU1));
    const float outerEdge = max(
        max(abs(LoadTile(lp, 2, 0).w - LoadTile(lp, -2, 0).w),
            abs(LoadTile(lp, 0, 2).w - LoadTile(lp, 0, -2).w)),
        localEdge);
    // Mosquito ringing: strong outer edge nearby, small local oscillation.
    const float ringWeight = saturate((outerEdge - 2.0 * localEdge) / (4.0 * lumaUnit));
    // Sharp native HUD/text edge protection: high local gradient that is monotonic.
    const float hudProtect = saturate((localEdge - 4.0 * lumaUnit) / (4.0 * lumaUnit));

    // Codec grain protection: when unscaled and isotropic HF energy is present
    // without strong blockiness or ringing, preserve luma grain while still cleaning 4:2:0 chroma.
    float grainProtect = 0.0;
    if (priorScaled == 0u) {
        const float globalGrain = saturate((grainRatio - 0.010) / 0.025);
        const float localGrain = saturate(lap / (1.8 * lumaUnit)) * (1.0 - ringWeight) * (1.0 - blockWeight);
        grainProtect = saturate(max(globalGrain * (1.0 - blockWeight), localGrain * 0.85));
    }

    // 3. Content-aware bilateral deblocking & deringing.
    const float lumaRange = lumaUnit * (0.85 + 1.15 * blockWeight + 0.45 * ringWeight);
    const float chromaRange = chromaUnit * (1.0 + 0.80 * blockWeight + 0.40 * ringWeight);
    const float lumaScale = rcp(lumaRange);
    const float chromaScale = rcp(chromaRange);

    float3 sum = 0.0;
    float weights = 0.0;
    [unroll]
    for (uint y = 0; y < 5; ++y) {
        [unroll]
        for (uint x = 0; x < 5; ++x) {
            const float4 delta = pixels[local.y + y][local.x + x] - center;
            const float dy = delta.w * lumaScale;
            const float3 dc = (delta.rgb - delta.w) * chromaScale;
            const float w = Spatial[y] * Spatial[x] * exp2(-0.7213475 * (dy * dy + dot(dc, dc)));
            sum += w * delta.rgb;
            weights += w;
        }
    }
    const float3 change = sum / max(weights, 1e-6);
    const float changeY = dot(change, Luma709);

    const float baseLuma = strength * (0.55 + 0.45 * max(blockWeight, ringWeight)) * (1.0 - 0.75 * grainProtect) * (1.0 - 0.85 * hudProtect);
    const float baseChroma = strength * (0.75 + 0.25 * max(blockWeight, ringWeight)) * (1.0 - 0.50 * hudProtect);
    const float3 restored = source.rgb + saturate(baseChroma) * (change - changeY) + saturate(baseLuma) * changeY;
    Output[at] = float4(restored, source.a);
}
