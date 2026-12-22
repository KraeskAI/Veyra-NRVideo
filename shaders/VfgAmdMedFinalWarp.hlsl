// SPDX-License-Identifier: GPL-3.0-only
// VFG DirectML + HLSL Medium (FGX_Medium) final residual warp & 4-way softmax blend pass.
// Implements NVIDIA model_medium_warp_coarse_kernel:
//   - Bilinearly upsamples stage2_out (1/2-res) and stage1_out (1/4-res)
//   - Scales each stage's flows to output-pixel units and SUMS flows + SUMS logits
//   - 4-way softmax blends prevTex/currTex bilinearly (SDR RGBA8 & HDR10 RGB10A2)
//   - On a detected scene cut (cutFlags[parity] != 0) or reset, passes currTex through.
//   - Frame edges: the warp is held a few pixels inside the source edge (makeWarpUv) so the thin
//     screen-locked dark rim is never dragged inward, and an off-frame tap is dropped only when its
//     colour clearly disagrees with the on-frame taps (offFrameKeep: content entering the frame).
//     Dropping every off-frame/rim tap (2.2.4) or a border clamp band measured worse against
//     dropped-frame ground truth (bright bottom/side seam, 2026-12-07).

cbuffer Params : register(b0)
{
    uint srcW;
    uint srcH;
    uint flowW;
    uint flowH;
    uint padW;
    uint padH;
    uint padL;
    uint padT;
    uint parity;
    uint resetFlag;
#ifdef VEYRA_VFG_MOTION_RESEARCH
    uint mrMode;     // bits 0-1 arm (1 search, 2 prior), bit 3 wrong-prior control, bits 4-7 dump view
    float mrPhase;   // output time between the two endpoints
    uint mrPass;     // 0 search, 1..4 regularise, 5 merge
    uint mrHistory;  // bit 0 previous pair's motion is valid, bit 1 record this pair's motion
    uint mrGridW;
    uint mrGridH;
#endif
};

Texture2D<float4> prevTex     : register(t0);
Texture2D<float4> currTex     : register(t1);
ByteAddressBuffer stage2Out   : register(t2); // [1, 12, padH/2, padW/2] FP16
ByteAddressBuffer stage1Out   : register(t3); // [1, 12, padH/4, padW/4] FP16
ByteAddressBuffer cutFlags    : register(t4);
RWTexture2D<float4> outTex    : register(u0);
SamplerState linearClamp      : register(s0);

float loadF16(ByteAddressBuffer buf, uint elemIdx)
{
    uint word = buf.Load((elemIdx >> 1u) << 2u);
    uint h = ((elemIdx & 1u) == 0u) ? (word & 0xFFFFu) : (word >> 16u);
    return f16tof32(h);
}

float samplePlane(ByteAddressBuffer buf, uint planeIdx, uint bw, uint bh,
                  uint x0, uint x1, uint y0, uint y1, float wx, float wy)
{
    uint base = planeIdx * bh * bw;
    uint r0 = base + y0 * bw + x0;
    uint r1 = base + y1 * bw + x0;
    float v00, v10, v01, v11;
    if (x1 == x0 + 1u) {
        if ((r0 & 1u) == 0u) {
            uint w0 = buf.Load(r0 * 2u);
            uint w1 = buf.Load(r1 * 2u);
            v00 = f16tof32(w0 & 0xFFFFu);
            v10 = f16tof32(w0 >> 16u);
            v01 = f16tof32(w1 & 0xFFFFu);
            v11 = f16tof32(w1 >> 16u);
        } else {
            uint2 w0 = buf.Load2((r0 - 1u) * 2u);
            uint2 w1 = buf.Load2((r1 - 1u) * 2u);
            v00 = f16tof32(w0.x >> 16u);
            v10 = f16tof32(w0.y & 0xFFFFu);
            v01 = f16tof32(w1.x >> 16u);
            v11 = f16tof32(w1.y & 0xFFFFu);
        }
    } else {
        v00 = loadF16(buf, r0);
        v10 = v00;
        v01 = loadF16(buf, r1);
        v11 = v01;
    }
    return lerp(lerp(v00, v10, wx), lerp(v01, v11, wx), wy);
}

// Real frames often carry a thin dark rim (capture scaler / overscan edge, about 2-3 px) that stays
// put while the picture moves. A warp never samples closer to the source edge than its own output
// pixel, nor inside the outer kRimInset px unless that pixel is itself there, so fast motion cannot
// pull the rim into the picture; rim pixels still sample the rim, where the real frames have it too.
// Same rule as VfgAmdFinalMerge.
static const float kRimInset = 3.0f;

float2 makeWarpUv(float ox, float oy, float dx, float dy)
{
    float maxX = float(srcW - 1u);
    float maxY = float(srcH - 1u);
    float loX = min(ox, kRimInset);
    float hiX = max(ox, maxX - kRimInset);
    float loY = min(oy, kRimInset);
    float hiY = max(oy, maxY - kRimInset);
    float sx = clamp(ox + dx, loX, hiX);
    float sy = clamp(oy + dy, loY, hiY);
    return float2((sx + 0.5f) / float(srcW), (sy + 0.5f) / float(srcH));
}

// How far (px) a warp target lies outside the source frame; 0 when it is inside.
float oobDist(float sx, float sy)
{
    float maxX = float(srcW - 1u);
    float maxY = float(srcH - 1u);
    return max(0.0f, -sx) + max(0.0f, sx - maxX)
         + max(0.0f, -sy) + max(0.0f, sy - maxY);
}

// Off-frame tap weight factor. The Medium model often points a tap off-frame for content that is
// entering the picture; its edge-clamped colour is then wrong and is dropped. It is dropped only
// when that colour clearly disagrees with what the on-frame taps show (largest channel difference
// fades in over 0.06-0.15), never when it only differs by edge shading such as a vignette, which
// would brighten the edge band the way 2.2.4 did. Without this the 12-02 bottom edge measured worse
// than 2.2.4 against dropped-frame ground truth (2026-12-07).
static const float kOffFrameDiffLo = 0.06f;
static const float kOffFrameDiffHi = 0.15f;

float offFrameKeep(float oob, float3 c, float3 ref)
{
    if (oob <= 0.5f) return 1.0f;
    float3 d = abs(c - ref);
    float g = smoothstep(kOffFrameDiffLo, kOffFrameDiffHi, max(d.r, max(d.g, d.b)));
    return exp(-g * min((oob - 0.5f) * 0.75f, 16.0f));
}

#ifdef VEYRA_VFG_CONFIDENCE
// Research arm, never compiled into the product DXIL (M12, docs/AMD_M12_QUALITY_2026-12-22.md).
// Suspicion is the disagreement between what the previous-frame taps and the current-frame taps show
// around this output pixel. It cannot see a match that is wrong by a whole texture period.
static const float kSuspectLo = 0.04f;
static const float kSuspectHi = 0.12f;

float sideDisagreement(float2 uv0A, float2 uv1A, float2 uv0B, float2 uv1B, float4 w)
{
    static const float2 kOffsets[5] = {float2(0, 0), float2(3, 0), float2(-3, 0), float2(0, 3), float2(0, -3)};
    float2 texel = float2(1.0f / float(srcW), 1.0f / float(srcH));
    float sum = 0.0f;
    [unroll] for (uint i = 0u; i < 5u; ++i) {
        float2 o = kOffsets[i] * texel;
        float3 a = (w.x * prevTex.SampleLevel(linearClamp, uv0A + o, 0.0f).rgb +
                    w.z * prevTex.SampleLevel(linearClamp, uv0B + o, 0.0f).rgb) / max(w.x + w.z, 1e-6f);
        float3 b = (w.y * currTex.SampleLevel(linearClamp, uv1A + o, 0.0f).rgb +
                    w.w * currTex.SampleLevel(linearClamp, uv1B + o, 0.0f).rgb) / max(w.y + w.w, 1e-6f);
        float3 d = abs(a - b);
        sum += max(d.r, max(d.g, d.b));
    }
    return sum * 0.2f;
}
#endif

groupshared float s2Tile[12][64]; // Up to 8x8 coarse stage2 texels * 12 channels (3072 B)
groupshared float s1Tile[12][36]; // Up to 6x6 coarse stage1 texels * 12 channels (1728 B)

float sampleTile64(const bool isS2, uint ch, uint wTile, uint x0, uint x1, uint y0, uint y1, float wx, float wy)
{
    uint r0 = y0 * wTile + x0;
    uint r1 = y1 * wTile + x0;
    uint dx = x1 - x0;
    float v00, v10, v01, v11;
    if (isS2) {
        v00 = s2Tile[ch][r0];
        v10 = s2Tile[ch][r0 + dx];
        v01 = s2Tile[ch][r1];
        v11 = s2Tile[ch][r1 + dx];
    } else {
        v00 = s1Tile[ch][r0];
        v10 = s1Tile[ch][r0 + dx];
        v01 = s1Tile[ch][r1];
        v11 = s1Tile[ch][r1 + dx];
    }
    return lerp(lerp(v00, v10, wx), lerp(v01, v11, wx), wy);
}

[numthreads(16, 16, 1)]
void main(uint3 gid : SV_GroupID, uint3 gtid : SV_GroupThreadID, uint3 dtid : SV_DispatchThreadID)
{
    uint ox = dtid.x;
    uint oy = dtid.y;

    if (resetFlag != 0u || cutFlags.Load(parity * 8u) != 0u) {
        if (ox < srcW && oy < srcH) {
            outTex[uint2(ox, oy)] = float4(currTex.Load(int3(ox, oy, 0)).rgb, 1.0f);
        }
        return;
    }

    uint s1WUnpad = (flowW + 3u) >> 2u;
    uint s1HUnpad = (flowH + 3u) >> 2u;
    uint s2WUnpad = s1WUnpad << 1u;
    uint s2HUnpad = s1HUnpad << 1u;

    uint s1WPad = padW >> 2u;
    uint s1HPad = padH >> 2u;
    uint s2WPad = padW >> 1u;
    uint s2HPad = padH >> 1u;

    float xOffS2 = 0.5f * float(s2WPad - s2WUnpad);
    float yOffS2 = 0.5f * float(s2HPad - s2HUnpad);
    float xOffS1 = 0.5f * float(s1WPad - s1WUnpad);
    float yOffS1 = 0.5f * float(s1HPad - s1HUnpad);

    float invSrcW = 1.0f / float(srcW);
    float invSrcH = 1.0f / float(srcH);
    float r2X = float(s2WUnpad) * invSrcW;
    float r2Y = float(s2HUnpad) * invSrcH;
    float r1X = float(s1WUnpad) * invSrcW;
    float r1Y = float(s1HUnpad) * invSrcH;

    // Uniform coarse tile footprint across the 16x16 group
    uint oxMin = gid.x * 16u;
    uint oyMin = gid.y * 16u;
    uint oxMax = min(oxMin + 15u, srcW - 1u);
    uint oyMax = min(oyMin + 15u, srcH - 1u);

    uint x2Base = uint(floor(clamp((float(oxMin) + 0.5f) * r2X - 0.5f + xOffS2, 0.0f, float(s2WPad - 1u))));
    uint y2Base = uint(floor(clamp((float(oyMin) + 0.5f) * r2Y - 0.5f + yOffS2, 0.0f, float(s2HPad - 1u))));
    uint x2End  = min(uint(floor(clamp((float(oxMax) + 0.5f) * r2X - 0.5f + xOffS2, 0.0f, float(s2WPad - 1u)))) + 1u, s2WPad - 1u);
    uint y2End  = min(uint(floor(clamp((float(oyMax) + 0.5f) * r2Y - 0.5f + yOffS2, 0.0f, float(s2HPad - 1u)))) + 1u, s2HPad - 1u);
    uint w2Tile = x2End - x2Base + 1u;
    uint h2Tile = y2End - y2Base + 1u;

    uint x1Base = uint(floor(clamp((float(oxMin) + 0.5f) * r1X - 0.5f + xOffS1, 0.0f, float(s1WPad - 1u))));
    uint y1Base = uint(floor(clamp((float(oyMin) + 0.5f) * r1Y - 0.5f + yOffS1, 0.0f, float(s1HPad - 1u))));
    uint x1End  = min(uint(floor(clamp((float(oxMax) + 0.5f) * r1X - 0.5f + xOffS1, 0.0f, float(s1WPad - 1u)))) + 1u, s1WPad - 1u);
    uint y1End  = min(uint(floor(clamp((float(oyMax) + 0.5f) * r1Y - 0.5f + yOffS1, 0.0f, float(s1HPad - 1u)))) + 1u, s1HPad - 1u);
    uint w1Tile = x1End - x1Base + 1u;
    uint h1Tile = y1End - y1Base + 1u;

    bool useLds = (w2Tile <= 8u && h2Tile <= 8u && w1Tile <= 6u && h1Tile <= 6u);
    if (useLds) {
        uint tid = gtid.y * 16u + gtid.x;
        uint n2Pix = w2Tile * h2Tile;
        uint n2Total = 12u * n2Pix;
        uint n1Pix = w1Tile * h1Tile;
        uint nTotal = n2Total + 12u * n1Pix;
        [loop] for (uint k = tid; k < nTotal; k += 256u) {
            if (k < n2Total) {
                uint ch = k / n2Pix;
                uint rem = k - ch * n2Pix;
                uint ly = rem / w2Tile;
                uint lx = rem - ly * w2Tile;
                s2Tile[ch][rem] = loadF16(stage2Out, (ch * s2HPad + (y2Base + ly)) * s2WPad + (x2Base + lx));
            } else {
                uint kk = k - n2Total;
                uint ch = kk / n1Pix;
                uint rem = kk - ch * n1Pix;
                uint ly = rem / w1Tile;
                uint lx = rem - ly * w1Tile;
                s1Tile[ch][rem] = loadF16(stage1Out, (ch * s1HPad + (y1Base + ly)) * s1WPad + (x1Base + lx));
            }
        }
        GroupMemoryBarrierWithGroupSync();
    }

    if (ox >= srcW || oy >= srcH) return;

    // Stage 2 (1/2-res) bilinear coordinates
    float x2 = clamp((float(ox) + 0.5f) * r2X - 0.5f + xOffS2, 0.0f, float(s2WPad - 1u));
    float y2 = clamp((float(oy) + 0.5f) * r2Y - 0.5f + yOffS2, 0.0f, float(s2HPad - 1u));
    uint x20 = uint(floor(x2));
    uint y20 = uint(floor(y2));
    uint x21 = min(x20 + 1u, s2WPad - 1u);
    uint y21 = min(y20 + 1u, s2HPad - 1u);
    float wx2 = x2 - float(x20);
    float wy2 = y2 - float(y20);

    // Stage 1 (1/4-res) bilinear coordinates
    float x1 = clamp((float(ox) + 0.5f) * r1X - 0.5f + xOffS1, 0.0f, float(s1WPad - 1u));
    float y1 = clamp((float(oy) + 0.5f) * r1Y - 0.5f + yOffS1, 0.0f, float(s1HPad - 1u));
    uint x10 = uint(floor(x1));
    uint y10 = uint(floor(y1));
    uint x11 = min(x10 + 1u, s1WPad - 1u);
    uint y11 = min(y10 + 1u, s1HPad - 1u);
    float wx1 = x1 - float(x10);
    float wy1 = y1 - float(y10);

    float scale2X = float(srcW) / float(s2WUnpad);
    float scale2Y = float(srcH) / float(s2HUnpad);
    float scale1X = float(srcW) / float(s1WUnpad);
    float scale1Y = float(srcH) / float(s1HUnpad);

    float c2[12];
    float c1[12];
    if (useLds) {
        uint lx20 = x20 - x2Base, lx21 = x21 - x2Base;
        uint ly20 = y20 - y2Base, ly21 = y21 - y2Base;
        uint lx10 = x10 - x1Base, lx11 = x11 - x1Base;
        uint ly10 = y10 - y1Base, ly11 = y11 - y1Base;
        [unroll] for (uint ch = 0u; ch < 12u; ++ch) {
            c2[ch] = sampleTile64(true, ch, w2Tile, lx20, lx21, ly20, ly21, wx2, wy2);
            c1[ch] = sampleTile64(false, ch, w1Tile, lx10, lx11, ly10, ly11, wx1, wy1);
        }
    } else {
        [unroll] for (uint ch = 0u; ch < 12u; ++ch) {
            c2[ch] = samplePlane(stage2Out, ch, s2WPad, s2HPad, x20, x21, y20, y21, wx2, wy2);
            c1[ch] = samplePlane(stage1Out, ch, s1WPad, s1HPad, x10, x11, y10, y11, wx1, wy1);
        }
    }

    float dx0A = c2[0] * scale2X + c1[0] * scale1X;
    float dy0A = c2[1] * scale2Y + c1[1] * scale1Y;
    float dx1A = c2[2] * scale2X + c1[2] * scale1X;
    float dy1A = c2[3] * scale2Y + c1[3] * scale1Y;
    float dx0B = c2[4] * scale2X + c1[4] * scale1X;
    float dy0B = c2[5] * scale2Y + c1[5] * scale1Y;
    float dx1B = c2[6] * scale2X + c1[6] * scale1X;
    float dy1B = c2[7] * scale2Y + c1[7] * scale1Y;

    float l0A = c2[8]  + c1[8];
    float l1A = c2[9]  + c1[9];
    float l0B = c2[10] + c1[10];
    float l1B = c2[11] + c1[11];

    float fOx = float(ox);
    float fOy = float(oy);

    float lMax = max(max(l0A, l1A), max(l0B, l1B));
    float w0A = exp(l0A - lMax);
    float w1A = exp(l1A - lMax);
    float w0B = exp(l0B - lMax);
    float w1B = exp(l1B - lMax);

    float3 c0A = prevTex.SampleLevel(linearClamp, makeWarpUv(fOx, fOy, dx0A, dy0A), 0.0f).rgb;
    float3 c1A = currTex.SampleLevel(linearClamp, makeWarpUv(fOx, fOy, dx1A, dy1A), 0.0f).rgb;
    float3 c0B = prevTex.SampleLevel(linearClamp, makeWarpUv(fOx, fOy, dx0B, dy0B), 0.0f).rgb;
    float3 c1B = currTex.SampleLevel(linearClamp, makeWarpUv(fOx, fOy, dx1B, dy1B), 0.0f).rgb;

    // Compare each off-frame tap with the weighted colour of the on-frame taps (skipped when all
    // taps are on-frame, or none is).
    float o0A = oobDist(fOx + dx0A, fOy + dy0A);
    float o1A = oobDist(fOx + dx1A, fOy + dy1A);
    float o0B = oobDist(fOx + dx0B, fOy + dy0B);
    float o1B = oobDist(fOx + dx1B, fOy + dy1B);
    float i0A = (o0A <= 0.5f) ? w0A : 0.0f;
    float i1A = (o1A <= 0.5f) ? w1A : 0.0f;
    float i0B = (o0B <= 0.5f) ? w0B : 0.0f;
    float i1B = (o1B <= 0.5f) ? w1B : 0.0f;
    float wIn = i0A + i1A + i0B + i1B;
    if (wIn > 1e-6f && wIn < (w0A + w1A + w0B + w1B)) {
        float3 ref = (i0A * c0A + i1A * c1A + i0B * c0B + i1B * c1B) / wIn;
        w0A *= offFrameKeep(o0A, c0A, ref);
        w1A *= offFrameKeep(o1A, c1A, ref);
        w0B *= offFrameKeep(o0B, c0B, ref);
        w1B *= offFrameKeep(o1B, c1B, ref);
    }
    float invSum = 1.0f / (w0A + w1A + w0B + w1B);

    float3 rgb = (w0A * c0A + w1A * c1A + w0B * c0B + w1B * c1B) * invSum;

#ifdef VEYRA_VFG_CONFIDENCE
    float suspect = smoothstep(kSuspectLo, kSuspectHi,
        sideDisagreement(makeWarpUv(fOx, fOy, dx0A, dy0A), makeWarpUv(fOx, fOy, dx1A, dy1A),
                         makeWarpUv(fOx, fOy, dx0B, dy0B), makeWarpUv(fOx, fOy, dx1B, dy1B),
                         float4(w0A, w1A, w0B, w1B)));
    float side0 = w0A + w0B;
    float side1 = w1A + w1B;
#if VEYRA_VFG_CONFIDENCE == 1
    // One motion-compensated side (the one the model favours) instead of a mix of misaligned sides.
    float p0 = pow(side0 * invSum, 4.0f);
    float p1 = pow(side1 * invSum, 4.0f);
    float3 prevSide = (w0A * c0A + w0B * c0B) / max(side0, 1e-6f);
    float3 currSide = (w1A * c1A + w1B * c1B) / max(side1, 1e-6f);
    float3 fallback = (p0 * prevSide + p1 * currSide) / max(p0 + p1, 1e-6f);
#else
    // Unwarped nearer real picture. The pass has no phase constant, so the phase is read from how far
    // each side reaches: the previous frame is nearer when its offsets are the shorter ones.
    float reach0 = w0A * length(float2(dx0A, dy0A)) + w0B * length(float2(dx0B, dy0B));
    float reach1 = w1A * length(float2(dx1A, dy1A)) + w1B * length(float2(dx1B, dy1B));
    float3 fallback = (reach0 * side1 <= reach1 * side0) ? prevTex.Load(int3(ox, oy, 0)).rgb
                                                         : currTex.Load(int3(ox, oy, 0)).rgb;
#endif
    rgb = lerp(rgb, fallback, suspect);
#ifdef VEYRA_VFG_CONFIDENCE_DEBUG
    rgb = lerp(rgb, float3(0.6f, 0.0f, 0.0f), suspect);
#endif
#endif

    outTex[uint2(ox, oy)] = float4(rgb, 1.0f);
}
