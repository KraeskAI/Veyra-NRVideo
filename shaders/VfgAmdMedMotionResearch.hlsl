// SPDX-License-Identifier: GPL-3.0-only
// M13 research arm, never compiled into the default product (VEYRA_ENABLE_VFG_MOTION_RESEARCH).
// Replaces the VFG Medium final warp with a short motion search around it:
//   pass 0     per 16x16 block: independent endpoint block matching (multi arm) and/or the previous
//              pair's motion checked against the current endpoints (prior arm)
//   passes 1-4 block choice with agreement between neighbouring blocks
//   pass 5     per pixel: the model result, replaced only where another displacement matches the two real
//              pictures better
// Everything is causal: only the current endpoints and motion chosen for the pair before are read.
#define VEYRA_VFG_MOTION_RESEARCH 1
#define main vfgMedFinalWarpUnused
#include "VfgAmdMedFinalWarp.hlsl"
#undef main

RWByteAddressBuffer motion : register(u1);

// Regions of the motion buffer, in float4 entries per block.
static const uint kCand = 0u;   // 4 per block: model, search A, search B, prior
static const uint kMeta = 4u;   // model cost, block activity, prior v
static const uint kSelA = 5u;
static const uint kSelB = 6u;
static const uint kHist = 7u;   // 2 per block, one per pair parity

static const uint kArmSearch = 1u;
static const uint kArmPrior = 2u;
static const uint kWrongPrior = 8u;
// Strict search: a hypothesis replaces the model only if it is a good match, the model is a bad one and no
// second displacement matches about as well (unless the prior picks between them).
static const uint kStrict = 256u;

static const int kRadius = 16;          // search grid is (2*kRadius+1)^2
static const float kStep = 3.0f;        // pixels, so +-48 px of displacement
static const uint kGrid = 33u * 33u;
static const uint kRefine = 3u * 25u;
static const uint kPriorRefine = 81u;
static const float kFlat = 0.01f;       // blocks with less luma variation than this carry no motion evidence

groupshared float gGrid[33 * 33];
groupshared float gRef[3 * 25 + 81];
groupshared float2 gBest[3];
groupshared float gBestValid[3];

float4 load4(uint region, uint block)
{
    return asfloat(motion.Load4((region * mrGridW * mrGridH + block) * 16u));
}

void store4(uint region, uint block, float4 v)
{
    motion.Store4((region * mrGridW * mrGridH + block) * 16u, asuint(v));
}

float4 loadCand(uint block, uint i) { return asfloat(motion.Load4((block * 4u + i) * 16u)); }
void storeCand(uint block, uint i, float4 v) { motion.Store4((block * 4u + i) * 16u, asuint(v)); }

float lumaOf(float3 c) { return dot(c, float3(0.2627f, 0.6780f, 0.0593f)); }

float2 toUv(float2 p) { return (p + 0.5f) / float2(srcW, srcH); }

bool inFrame(float2 p) { return all(p >= 0.0f) && all(p <= float2(srcW - 1u, srcH - 1u)); }

// Mean luma disagreement of the two real pictures along displacement v (previous -> current) through c.
float matchCost(float2 c, float2 v, int taps, float spacing)
{
    float sum = 0.0f;
    float count = 0.0f;
    [loop] for (int j = 0; j < taps; ++j) {
        [loop] for (int i = 0; i < taps; ++i) {
            float2 o = (float2(i, j) - 0.5f * float(taps - 1)) * spacing;
            float2 a = c + o - mrPhase * v;
            float2 b = c + o + (1.0f - mrPhase) * v;
            if (!inFrame(a) || !inFrame(b)) continue;
            sum += abs(lumaOf(prevTex.SampleLevel(linearClamp, toUv(a), 0.0f).rgb) -
                       lumaOf(currTex.SampleLevel(linearClamp, toUv(b), 0.0f).rgb));
            count += 1.0f;
        }
    }
    return count * 3.0f >= float(taps * taps) ? sum / count : 1.0f;
}

struct ModelTaps {
    float2 d0A, d1A, d0B, d1B;
    float4 w;   // softmax weights 0A, 1A, 0B, 1B
};

// The stage tensors at one output pixel, combined exactly as in VfgAmdMedFinalWarp.
ModelTaps modelAt(float2 p)
{
    uint s1WUnpad = (flowW + 3u) >> 2u, s1HUnpad = (flowH + 3u) >> 2u;
    uint s2WUnpad = s1WUnpad << 1u, s2HUnpad = s1HUnpad << 1u;
    uint s1WPad = padW >> 2u, s1HPad = padH >> 2u, s2WPad = padW >> 1u, s2HPad = padH >> 1u;
    float2 off2 = 0.5f * float2(s2WPad - s2WUnpad, s2HPad - s2HUnpad);
    float2 off1 = 0.5f * float2(s1WPad - s1WUnpad, s1HPad - s1HUnpad);
    float2 r2 = float2(s2WUnpad, s2HUnpad) / float2(srcW, srcH);
    float2 r1 = float2(s1WUnpad, s1HUnpad) / float2(srcW, srcH);
    float2 q2 = clamp((p + 0.5f) * r2 - 0.5f + off2, 0.0f, float2(s2WPad - 1u, s2HPad - 1u));
    float2 q1 = clamp((p + 0.5f) * r1 - 0.5f + off1, 0.0f, float2(s1WPad - 1u, s1HPad - 1u));
    uint2 a2 = uint2(floor(q2)), b2 = min(a2 + 1u, uint2(s2WPad - 1u, s2HPad - 1u));
    uint2 a1 = uint2(floor(q1)), b1 = min(a1 + 1u, uint2(s1WPad - 1u, s1HPad - 1u));
    float2 f2 = q2 - float2(a2), f1 = q1 - float2(a1);
    float2 scale2 = float2(srcW, srcH) / float2(s2WUnpad, s2HUnpad);
    float2 scale1 = float2(srcW, srcH) / float2(s1WUnpad, s1HUnpad);
    float c2[12], c1[12];
    [unroll] for (uint ch = 0u; ch < 12u; ++ch) {
        c2[ch] = samplePlane(stage2Out, ch, s2WPad, s2HPad, a2.x, b2.x, a2.y, b2.y, f2.x, f2.y);
        c1[ch] = samplePlane(stage1Out, ch, s1WPad, s1HPad, a1.x, b1.x, a1.y, b1.y, f1.x, f1.y);
    }
    ModelTaps m;
    m.d0A = float2(c2[0], c2[1]) * scale2 + float2(c1[0], c1[1]) * scale1;
    m.d1A = float2(c2[2], c2[3]) * scale2 + float2(c1[2], c1[3]) * scale1;
    m.d0B = float2(c2[4], c2[5]) * scale2 + float2(c1[4], c1[5]) * scale1;
    m.d1B = float2(c2[6], c2[7]) * scale2 + float2(c1[6], c1[7]) * scale1;
    float4 l = float4(c2[8] + c1[8], c2[9] + c1[9], c2[10] + c1[10], c2[11] + c1[11]);
    m.w = exp(l - max(max(l.x, l.y), max(l.z, l.w)));
    return m;
}

// One displacement standing for the model's two offset pairs.
float2 modelMotion(ModelTaps m)
{
    float a = m.w.x + m.w.y, b = m.w.z + m.w.w;
    return (a * (m.d1A - m.d0A) + b * (m.d1B - m.d0B)) / max(a + b, 1e-6f);
}

// Endpoint disagreement along the offsets the model actually uses, over a small neighbourhood.
float modelDisagreement(float2 p, ModelTaps m, int taps, float spacing)
{
    float sum = 0.0f;
    [loop] for (int j = 0; j < taps; ++j) {
        [loop] for (int i = 0; i < taps; ++i) {
            float2 o = p + (float2(i, j) - 0.5f * float(taps - 1)) * spacing;
            float prevL = (m.w.x * lumaOf(prevTex.SampleLevel(linearClamp, toUv(o + m.d0A), 0.0f).rgb) +
                           m.w.z * lumaOf(prevTex.SampleLevel(linearClamp, toUv(o + m.d0B), 0.0f).rgb)) /
                          max(m.w.x + m.w.z, 1e-6f);
            float currL = (m.w.y * lumaOf(currTex.SampleLevel(linearClamp, toUv(o + m.d1A), 0.0f).rgb) +
                           m.w.w * lumaOf(currTex.SampleLevel(linearClamp, toUv(o + m.d1B), 0.0f).rgb)) /
                          max(m.w.y + m.w.w, 1e-6f);
            sum += abs(prevL - currL);
        }
    }
    return sum / float(taps * taps);
}

float activityAt(float2 c)
{
    float v[36];
    float mean = 0.0f;
    [unroll] for (int i = 0; i < 36; ++i) {
        float2 o = (float2(i % 6, i / 6) - 2.5f) * 4.0f;
        v[i] = lumaOf(currTex.SampleLevel(linearClamp, toUv(c + o), 0.0f).rgb);
        mean += v[i] / 36.0f;
    }
    float dev = 0.0f;
    [unroll] for (int k = 0; k < 36; ++k) dev += abs(v[k] - mean) / 36.0f;
    return dev;
}

uint blockOf(float2 p)
{
    int2 b = clamp(int2(floor(p / 16.0f)), int2(0, 0), int2(mrGridW - 1u, mrGridH - 1u));
    return uint(b.y) * mrGridW + uint(b.x);
}

// The previous pair's chosen motion, looked up where this content was one source picture earlier.
float4 causalPrior(float2 c)
{
    if ((mrHistory & 1u) == 0u) return float4(0, 0, 0, 0);
    uint region = kHist + (1u - parity);
    float4 here = load4(region, blockOf(c));
    float4 there = load4(region, blockOf(c - here.xy));
    float4 h = there.z > 0.3f ? there : here;
    if (h.z <= 0.3f) return float4(0, 0, 0, 0);
    if ((mrMode & kWrongPrior) != 0u) h.x += 16.0f;
    return float4(h.xy, h.z, 1.0f);
}

void searchPass(uint3 gid, uint tid)
{
    uint block = gid.y * mrGridW + gid.x;
    float2 c = min(float2(gid.xy) * 16.0f + 7.5f, float2(srcW - 1u, srcH - 1u));
    float4 prior = causalPrior(c);
    bool search = (mrMode & kArmSearch) != 0u;
    bool usePrior = (mrMode & kArmPrior) != 0u && prior.w > 0.0f;

    if (search) {
        for (uint k = tid; k < kGrid; k += 256u) {
            float2 v = (float2(k % 33u, k / 33u) - float(kRadius)) * kStep;
            gGrid[k] = matchCost(c, v, 8, 3.0f) + 2e-5f * length(v);
        }
    }
    GroupMemoryBarrierWithGroupSync();
    if (tid == 0u) {
        // Three lowest costs that are more than 6 px apart: distinct hypotheses, not one minimum thrice.
        for (uint n = 0u; n < 3u; ++n) {
            float best = 0.9f;
            float2 bestV = float2(0, 0);
            float found = 0.0f;
            if (search) {
                [loop] for (uint k = 0u; k < kGrid; ++k) {
                    if (gGrid[k] >= best) continue;
                    float2 v = (float2(k % 33u, k / 33u) - float(kRadius)) * kStep;
                    bool distinct = true;
                    for (uint m = 0u; m < n; ++m)
                        if (gBestValid[m] > 0.0f && distance(v, gBest[m]) <= 6.0f) distinct = false;
                    if (!distinct) continue;
                    best = gGrid[k];
                    bestV = v;
                    found = 1.0f;
                }
            }
            gBest[n] = bestV;
            gBestValid[n] = found;
        }
    }
    GroupMemoryBarrierWithGroupSync();
    for (uint k = tid; k < kRefine + kPriorRefine; k += 256u) {
        if (k < kRefine) {
            uint n = k / 25u, i = k % 25u;
            gRef[k] = gBestValid[n] > 0.0f
                ? matchCost(c, gBest[n] + float2(i % 5u, i / 5u) - 2.0f, 8, 3.0f) : 1.0f;
        } else {
            uint i = k - kRefine;
            gRef[k] = usePrior ? matchCost(c, prior.xy + float2(i % 9u, i / 9u) - 4.0f, 8, 3.0f) : 1.0f;
        }
    }
    GroupMemoryBarrierWithGroupSync();
    if (tid != 0u) return;

    ModelTaps m = modelAt(c);
    float2 vm = modelMotion(m);
    float modelCost = modelDisagreement(c, m, 8, 3.0f);
    float activity = activityAt(c);

    float4 cand[3];
    for (uint n = 0u; n < 3u; ++n) {
        float best = 1.0f;
        float2 bestV = float2(0, 0);
        for (uint i = 0u; i < 25u; ++i) {
            if (gRef[n * 25u + i] >= best) continue;
            best = gRef[n * 25u + i];
            bestV = gBest[n] + float2(i % 5u, i / 5u) - 2.0f;
        }
        cand[n] = float4(bestV, best, best < 0.9f ? 1.0f : 0.0f);
    }
    float4 priorCand = float4(0, 0, 1, 0);
    if (usePrior) {
        // Stay at the predicted displacement unless a neighbour of it matches clearly better.
        float best = gRef[kRefine + 40u] - 0.002f;
        float2 bestV = prior.xy;
        for (uint i = 0u; i < kPriorRefine; ++i) {
            if (gRef[kRefine + i] >= best) continue;
            best = gRef[kRefine + i];
            bestV = prior.xy + float2(i % 9u, i / 9u) - 4.0f;
        }
        priorCand = float4(bestV, max(best, 0.0f), 1.0f);
    }
    storeCand(block, 0u, float4(vm, matchCost(c, vm, 8, 3.0f), 1.0f));
    storeCand(block, 1u, cand[0]);
    storeCand(block, 2u, cand[1]);
    storeCand(block, 3u, priorCand);
    store4(kMeta, block, float4(modelCost, activity, prior.xy));
    float conf = activity > kFlat ? saturate(1.0f - modelCost / 0.08f) : 0.0f;
    store4(kSelA, block, float4(vm, conf, 0.0f));
}

void regularisePass(uint3 gid)
{
    uint block = gid.y * mrGridW + gid.x;
    uint source = ((mrPass & 1u) != 0u) ? kSelA : kSelB;
    uint target = ((mrPass & 1u) != 0u) ? kSelB : kSelA;
    if (resetFlag != 0u || cutFlags.Load(parity * 8u) != 0u) {
        store4(target, block, float4(0, 0, 0, 0));
        if ((mrHistory & 2u) != 0u) store4(kHist + parity, block, float4(0, 0, 0, 0));
        return;
    }
    float4 meta = load4(kMeta, block);
    float4 model = loadCand(block, 0u);
    float4 priorCand = loadCand(block, 3u);
    float modelCost = meta.x;
    bool textured = meta.y > kFlat;

    float4 neighbour[8];
    uint count = 0u;
    for (int y = -1; y <= 1; ++y) {
        for (int x = -1; x <= 1; ++x) {
            int2 q = int2(gid.xy) + int2(x, y);
            if ((x == 0 && y == 0) || q.x < 0 || q.y < 0 || q.x >= int(mrGridW) || q.y >= int(mrGridH)) continue;
            neighbour[count++] = load4(source, uint(q.y) * mrGridW + uint(q.x));
        }
    }

    float bestE = 1e9f;
    float4 chosen = float4(model.xy, textured ? saturate(1.0f - modelCost / 0.08f) : 0.0f, 0.0f);
    // index 0 = keep the model, 1..2 = search hypotheses, 3 = prior
    for (uint i = 0u; i < 4u; ++i) {
        float4 cand = loadCand(block, i);
        float cost = (i == 0u) ? modelCost : cand.z;
        float type = 0.0f;
        if (i != 0u) {
            if (cand.w <= 0.0f || !textured) continue;
            if (i < 3u) {
                // an independent hypothesis must explain the endpoints clearly better than the model does
                if (cost >= 0.6f * modelCost - 0.004f) continue;
                if ((mrMode & kStrict) != 0u) {
                    float4 first = loadCand(block, 1u), second = loadCand(block, 2u);
                    bool ambiguous = second.w > 0.0f && second.z < 1.5f * first.z + 0.015f;
                    bool priorPicks = priorCand.w > 0.0f && distance(cand.xy, meta.zw) <= 4.0f;
                    if (cost > 0.03f || modelCost < 0.04f) continue;
                    if (!priorPicks && (ambiguous || i != 1u)) continue;
                }
                type = 1.0f;
            } else {
                // the prior may settle between equally good matches, never override a better model match
                if (distance(cand.xy, model.xy) <= 4.0f || cost > modelCost + 0.01f || cost > 0.08f) continue;
                type = 2.0f;
            }
        }
        float2 v = cand.xy;
        float disagree = 0.0f, weight = 0.0f;
        for (uint n = 0u; n < count; ++n) {
            disagree += neighbour[n].z * min(distance(v, neighbour[n].xy), 12.0f) / 12.0f;
            weight += neighbour[n].z;
        }
        float e = cost + (weight > 0.5f ? 0.05f * disagree / weight : 0.0f);
        if (priorCand.w > 0.0f) e += 0.04f * min(distance(v, meta.zw), 12.0f) / 12.0f;
        if (e < bestE) {
            bestE = e;
            chosen = float4(v, textured ? saturate(1.0f - cost / 0.08f) : 0.0f, type);
        }
    }
    store4(target, block, chosen);
    if (mrPass == 4u && (mrHistory & 2u) != 0u) store4(kHist + parity, block, float4(chosen.xyz, 1.0f));
}

float3 encodeSigned(float3 v) { return saturate((512.0f + 4.0f * v) / 1023.0f); }

void mergePixel(uint2 xy)
{
    if (xy.x >= srcW || xy.y >= srcH) return;
    if (resetFlag != 0u || cutFlags.Load(parity * 8u) != 0u) {
        outTex[xy] = float4(currTex.Load(int3(xy, 0)).rgb, 1.0f);
        return;
    }
    float2 p = float2(xy);
    ModelTaps m = modelAt(p);
    float3 c0A = prevTex.SampleLevel(linearClamp, makeWarpUv(p.x, p.y, m.d0A.x, m.d0A.y), 0.0f).rgb;
    float3 c1A = currTex.SampleLevel(linearClamp, makeWarpUv(p.x, p.y, m.d1A.x, m.d1A.y), 0.0f).rgb;
    float3 c0B = prevTex.SampleLevel(linearClamp, makeWarpUv(p.x, p.y, m.d0B.x, m.d0B.y), 0.0f).rgb;
    float3 c1B = currTex.SampleLevel(linearClamp, makeWarpUv(p.x, p.y, m.d1B.x, m.d1B.y), 0.0f).rgb;
    float4 w = m.w;
    float4 oob = float4(oobDist(p.x + m.d0A.x, p.y + m.d0A.y), oobDist(p.x + m.d1A.x, p.y + m.d1A.y),
                        oobDist(p.x + m.d0B.x, p.y + m.d0B.y), oobDist(p.x + m.d1B.x, p.y + m.d1B.y));
    float4 inside = float4(oob.x <= 0.5f ? w.x : 0.0f, oob.y <= 0.5f ? w.y : 0.0f,
                           oob.z <= 0.5f ? w.z : 0.0f, oob.w <= 0.5f ? w.w : 0.0f);
    float wIn = dot(inside, 1.0f);
    if (wIn > 1e-6f && wIn < dot(w, 1.0f)) {
        float3 ref = (inside.x * c0A + inside.y * c1A + inside.z * c0B + inside.w * c1B) / wIn;
        w *= float4(offFrameKeep(oob.x, c0A, ref), offFrameKeep(oob.y, c1A, ref),
                    offFrameKeep(oob.z, c0B, ref), offFrameKeep(oob.w, c1B, ref));
    }
    float3 rgb = (w.x * c0A + w.y * c1A + w.z * c0B + w.w * c1B) / dot(w, 1.0f);

    uint view = (mrMode >> 4u) & 15u;
    if (view == 1u) {  // the model's offsets to each endpoint and its vertical displacement
        float2 d0 = (w.x * m.d0A + w.z * m.d0B) / max(w.x + w.z, 1e-6f);
        float2 d1 = (w.y * m.d1A + w.w * m.d1B) / max(w.y + w.w, 1e-6f);
        outTex[xy] = float4(encodeSigned(float3(d0.x, d1.x, d1.y - d0.y)), 1.0f);
        return;
    }
    if (view == 2u) {  // chosen block displacement and override type (0 model, 1 search, 2 prior)
        float4 s = load4(kSelA, blockOf(p));
        outTex[xy] = float4(encodeSigned(float3(s.x, s.y, s.w * 50.0f)), 1.0f);
        return;
    }
    if (view == 3u) {  // model cost, best search hypothesis cost, prior hypothesis cost
        uint b = blockOf(p);
        outTex[xy] = float4(saturate(float3(load4(kMeta, b).x, loadCand(b, 1u).z, loadCand(b, 3u).z)), 1.0f);
        return;
    }

    if ((mrMode & (kArmSearch | kArmPrior)) != 0u) {
        // Per pixel choice among the choices of the four nearest blocks.
        float2 g = (p - 7.5f) / 16.0f;
        int2 base = int2(floor(g));
        float bestE = 1e9f, bestType = 0.0f;
        float3 bestRgb = rgb;
        for (int j = 0; j < 2; ++j) {
            for (int i = 0; i < 2; ++i) {
                int2 q = clamp(base + int2(i, j), int2(0, 0), int2(mrGridW - 1u, mrGridH - 1u));
                float4 s = load4(kSelA, uint(q.y) * mrGridW + uint(q.x));
                if (s.w <= 0.0f) continue;
                float e = matchCost(p, s.xy, 3, 2.0f);
                if (e >= bestE) continue;
                float2 a = p - mrPhase * s.xy, b = p + (1.0f - mrPhase) * s.xy;
                float3 ca = prevTex.SampleLevel(linearClamp, toUv(a), 0.0f).rgb;
                float3 cb = currTex.SampleLevel(linearClamp, toUv(b), 0.0f).rgb;
                bool ia = inFrame(a), ib = inFrame(b);
                bestRgb = (ia && !ib) ? ca : (ib && !ia) ? cb : lerp(ca, cb, mrPhase);
                bestE = e;
                bestType = s.w;
            }
        }
        if (bestType > 0.0f) {
            float modelE = modelDisagreement(p, m, 3, 2.0f);
            float gain = bestType > 1.5f
                ? smoothstep(-0.02f, 0.005f, modelE - bestE) * (1.0f - smoothstep(0.04f, 0.12f, bestE))
                : smoothstep(0.01f, 0.05f, modelE - bestE);
            if ((mrMode & kStrict) != 0u && bestType < 1.5f) gain *= 1.0f - smoothstep(0.02f, 0.05f, bestE);
            rgb = lerp(rgb, bestRgb, gain);
        }
    }
    outTex[xy] = float4(rgb, 1.0f);
}

[numthreads(16, 16, 1)]
void main(uint3 gid : SV_GroupID, uint3 gtid : SV_GroupThreadID, uint3 dtid : SV_DispatchThreadID)
{
    uint tid = gtid.y * 16u + gtid.x;
    if (mrPass == 0u) {
        searchPass(gid, tid);
    } else if (mrPass < 5u) {
        if (tid == 0u) regularisePass(gid);
    } else {
        mergePixel(dtid.xy);
    }
}
