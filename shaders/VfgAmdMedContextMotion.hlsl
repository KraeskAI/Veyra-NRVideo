// SPDX-License-Identifier: GPL-3.0-only
// M14 research arm, never compiled into the default product (VEYRA_ENABLE_VFG_MOTION_RESEARCH).
// Context-aware coarse-to-fine motion around the VFG Medium final warp. Two motion grids are estimated,
// one anchored on the previous real picture and one on the current one (the same pair, both as
// previous -> current displacement):
//   pass 0    quarter-resolution luma of both real pictures
//   pass 1    cost of 33x17 displacements (+-64 x +-32 px, 4 px steps) per 16x16 block, 64x64 px support
//   pass 2    anchors: blocks whose best displacement is unique and good
//   pass 3    semi-global propagation in four directions: neighbours prefer one motion unless data objects
//             or the picture changes (surface edge)
//   pass 4    coarse vector per block
//   pass 5    support: which blocks are connected to an anchor through coherent motion (else: keep model)
//   pass 6    fine vector per 8x8 cell, searched only within +-4 px of nearby coarse vectors
//   pass 7    at the output time: which vector and which real picture(s) each output cell uses
//   pass 8    majority / medoid clean-up of the cell choice
//   pass 9    per pixel: model result, replaced where an anchored estimate differs and matches
// Passes 0-6 run once per real pair (first generated picture); 7-9 per generated picture. Only the two
// current real pictures and the model tensors are read.
#define VEYRA_VFG_MOTION_RESEARCH 1
#define main vfgMedFinalWarpUnused
#include "VfgAmdMedFinalWarp.hlsl"
#undef main
#include "VfgAmdMedModelTaps.hlsli"

RWByteAddressBuffer motion : register(u1);

// mrMode low bits
static const uint kRefineFine = 1u;   // +-4 px refinement around the coarse vectors
static const uint kNoPropagate = 2u;  // control: independent large-window matching, no propagation
static const uint kWrongAnchor = 4u;  // control: anchor blocks' costs shifted by +16 px
static const uint kNoPixelGuard = 8u; // ablation: per-cell guard only (static thin text then follows the background)
static const uint kTwoSidedOnly = 256u; // variant: an estimate only one real picture supports keeps the model
// mrMode bits 4-7: 0 picture, 2 vector used per pixel, 4 estimate per pixel before the guard

static const int kRx = 16;            // labels: (2*kRx+1) x (2*kRy+1), one label = 4 px
static const int kRy = 8;
static const uint kNx = 33u;
static const uint kNy = 17u;
static const uint kNL = 561u;
static const float kP1 = 0.008f;      // propagation: penalty for a one-label (4 px) change
static const float kP2 = 0.04f;       // penalty for any larger change, lowered at surface edges
static const float kTie = 0.004f;     // costs this close to the block minimum are equally good

groupshared float gShared[1200];
groupshared float gRef[256];
groupshared float gL[2][561];
groupshared float gMin[2];

uint nb() { return mrGridW * mrGridH; }
uint2 qSize() { return uint2(srcW >> 2u, srcH >> 2u); }
uint2 cellSize() { return uint2((srcW + 7u) >> 3u, (srcH + 7u) >> 3u); }
uint nc() { return cellSize().x * cellSize().y; }

// Offsets in floats. VfgAmdDmlBackend.cpp sizes the buffer with the same sum.
uint offLuma(uint g) { return g * qSize().x * qSize().y; }
uint offCost(uint g) { return 2u * qSize().x * qSize().y + g * nb() * kNL; }
uint offSgm(uint g) { return offCost(2u) + g * nb() * kNL; }
uint offBlock(uint g) { return offSgm(2u) + g * nb() * 4u; }
uint offCoarse(uint g) { return offBlock(2u) + g * nb() * 4u; }
uint offSup(uint g, uint ping) { return offCoarse(2u) + (g * 2u + ping) * nb(); }
uint offFine(uint g) { return offSup(2u, 0u) + g * nc() * 4u; }
uint offCell(uint stage) { return offFine(2u) + stage * nc() * 4u; }

float load1(uint at) { return asfloat(motion.Load(at * 4u)); }
void store1(uint at, float v) { motion.Store(at * 4u, asuint(v)); }
float4 load4(uint at) { return asfloat(motion.Load4(at * 4u)); }
void store4(uint at, float4 v) { motion.Store4(at * 4u, asuint(v)); }

bool skipPair() { return resetFlag != 0u || cutFlags.Load(parity * 8u) != 0u; }

float fullLuma(uint g, float2 p)
{
    return lumaOf((g == 0u ? prevTex.SampleLevel(linearClamp, toUv(p), 0.0f)
                           : currTex.SampleLevel(linearClamp, toUv(p), 0.0f)).rgb);
}

// ---- pass 0 ------------------------------------------------------------------------------------------
void lumaPass(uint2 q)
{
    if (any(q >= qSize())) return;
    for (uint g = 0u; g < 2u; ++g) {
        float2 p = float2(q * 4u) + 0.5f;   // centre of the upper left 2x2 of the 4x4 cell
        float v = 0.25f * (fullLuma(g, p) + fullLuma(g, p + float2(2, 0)) +
                           fullLuma(g, p + float2(0, 2)) + fullLuma(g, p + float2(2, 2)));
        store1(offLuma(g) + q.y * qSize().x + q.x, v);
    }
}

float qLuma(uint g, int2 q) { return load1(offLuma(g) + uint(q.y) * qSize().x + uint(q.x)); }

bool qInside(int2 q) { return all(q >= 0) && all(q < int2(qSize())); }

// ---- pass 1 ------------------------------------------------------------------------------------------
int2 labelOffset(uint k) { return int2(int(k % kNx) - kRx, int(k / kNx) - kRy); }

void costPass(uint3 gid, uint tid)
{
    uint g = mrHistory;                       // which grid
    uint block = gid.y * mrGridW + gid.x;
    int2 origin = int2(gid.xy) * 4 - 6;       // 16x16 quarter-res window around the block
    int2 at = origin + int2(tid % 16u, tid / 16u);
    gRef[tid] = qInside(at) ? qLuma(g, at) : -1.0f;
    GroupMemoryBarrierWithGroupSync();
    if (tid == 0u) {
        float mean = 0.0f, dev = 0.0f, count = 0.0f;
        for (uint i = 0u; i < 256u; ++i)
            if (gRef[i] >= 0.0f) { mean += gRef[i]; count += 1.0f; }
        mean /= max(count, 1.0f);
        for (uint j = 0u; j < 256u; ++j)
            if (gRef[j] >= 0.0f) dev += abs(gRef[j] - mean);
        store4(offBlock(g) + block * 4u, float4(mean, dev / max(count, 1.0f), 0.0f, 0.0f));
    }
    // previous-anchored: the content is at +v in the current picture; current-anchored: at -v before
    int direction = g == 0u ? 1 : -1;
    for (uint k = tid; k < kNL; k += 256u) {
        int2 d = labelOffset(k) * direction;
        float sum = 0.0f, count = 0.0f;
        for (uint i = 0u; i < 256u; ++i) {
            if (gRef[i] < 0.0f) continue;
            int2 q = origin + int2(i % 16u, i / 16u) + d;
            if (!qInside(q)) continue;
            sum += min(abs(gRef[i] - qLuma(1u - g, q)), 0.25f);
            count += 1.0f;
        }
        // out-of-frame taps do not count: they must not make short displacements look better at the border
        store1(offCost(g) + block * kNL + k, count >= 64.0f ? sum / count : 0.05f);
    }
}

// ---- pass 2 ------------------------------------------------------------------------------------------
void anchorPass(uint2 xy, uint tid)
{
    uint g = mrHistory;
    uint block = xy.y * mrGridW + xy.x;
    uint base = offCost(g) + block * kNL;
    for (uint k = tid; k < kNL; k += 256u) gShared[k] = load1(base + k);
    GroupMemoryBarrierWithGroupSync();
    if (tid != 0u) return;
    float m1 = 1.0f;
    uint best = 0u;
    for (uint k = 0u; k < kNL; ++k)
        if (gShared[k] < m1) { m1 = gShared[k]; best = k; }
    float m2 = 1.0f;
    for (uint j = 0u; j < kNL; ++j) {
        int2 d = abs(labelOffset(j) - labelOffset(best));
        if (max(d.x, d.y) > 2) m2 = min(m2, gShared[j]);
    }
    float4 info = load4(offBlock(g) + block * 4u);
    // blocks whose search range leaves the picture cannot prove uniqueness
    bool interior = xy.x >= 6u && xy.x + 6u < mrGridW && xy.y >= 4u && xy.y + 4u < mrGridH;
    bool anchor = interior && info.y > 0.02f && m1 < 0.06f && m2 - m1 > max(0.012f, 0.6f * m1);
    store4(offBlock(g) + block * 4u, float4(info.xy, anchor ? 1.0f : 0.0f, m1));
}

// ---- pass 3 ------------------------------------------------------------------------------------------
// One thread group walks one row or column; all labels of a position are updated in parallel.
void sgmPass(uint3 gid, uint tid)
{
    uint g = mrHistory & 1u;
    uint dir = mrHistory >> 1u;             // 0 right, 1 left, 2 down, 3 up
    bool horizontal = dir < 2u;
    uint line_ = gid.x;
    uint length_ = horizontal ? mrGridW : mrGridH;
    bool propagate = (mrMode & kNoPropagate) == 0u;
    float previousMean = 0.0f;
    [loop] for (uint step = 0u; step < length_; ++step) {
        uint along = (dir & 1u) != 0u ? length_ - 1u - step : step;
        uint block = horizontal ? line_ * mrGridW + along : along * mrGridW + line_;
        float4 info = load4(offBlock(g) + block * 4u);
        uint now = step & 1u, was = 1u - now;
        float p2 = max(kP1 * 1.5f, kP2 / (1.0f + 6.0f * abs(info.x - previousMean)));
        previousMean = info.x;
        bool anchor = info.z > 0.0f;
        for (uint k = tid; k < kNL; k += 256u) {
            int2 d = labelOffset(k);
            uint source = k;
            if (anchor && (mrMode & kWrongAnchor) != 0u)
                source = uint(d.y + kRy) * kNx + uint(clamp(d.x - 4 + kRx, 0, int(kNx) - 1));
            // only the part above the block minimum matters; aliases that match equally well stay equal
            float data = max(load1(offCost(g) + block * kNL + source) - info.w - kTie, 0.0f);
            if (anchor) data *= 2.0f;
            float prior = 0.0f;
            if (step != 0u && propagate) {
                float m = gMin[was];
                prior = min(gL[was][k], m + p2);
                if (d.x > -kRx) prior = min(prior, gL[was][k - 1u] + kP1);
                if (d.x < kRx) prior = min(prior, gL[was][k + 1u] + kP1);
                if (d.y > -kRy) prior = min(prior, gL[was][k - kNx] + kP1);
                if (d.y < kRy) prior = min(prior, gL[was][k + kNx] + kP1);
                prior -= m;
            }
            gL[now][k] = data + prior;
        }
        GroupMemoryBarrierWithGroupSync();
        if (tid == 0u) {
            float low = 1e9f;
            for (uint k = 0u; k < kNL; ++k) low = min(low, gL[now][k]);
            gMin[now] = low;
        }
        for (uint k = tid; k < kNL; k += 256u) {
            uint at = offSgm(g) + block * kNL + k;
            store1(at, dir == 0u ? gL[now][k] : load1(at) + gL[now][k]);
        }
        GroupMemoryBarrierWithGroupSync();
    }
}

// ---- pass 4 ------------------------------------------------------------------------------------------
float parabola(float left, float mid, float right)
{
    float curve = left + right - 2.0f * mid;
    return curve > 1e-6f ? clamp(0.5f * (left - right) / curve, -0.5f, 0.5f) : 0.0f;
}

void coarsePass(uint2 xy, uint tid)
{
    uint g = mrHistory;
    uint block = xy.y * mrGridW + xy.x;
    for (uint k = tid; k < kNL; k += 256u) {
        gShared[k] = load1(offSgm(g) + block * kNL + k);
        gShared[600u + k] = load1(offCost(g) + block * kNL + k);
    }
    GroupMemoryBarrierWithGroupSync();
    if (tid != 0u) return;
    float low = 1e9f;
    uint best = uint(kRy) * kNx + uint(kRx);
    for (uint k = 0u; k < kNL; ++k)
        if (gShared[k] < low) { low = gShared[k]; best = k; }
    int2 d = labelOffset(best);
    // sub-label position from the block's own matching cost, when that cost has its minimum here
    float2 sub = 0.0f;
    if (abs(d.x) < kRx) sub.x = parabola(gShared[599u + best], gShared[600u + best], gShared[601u + best]);
    if (abs(d.y) < kRy)
        sub.y = parabola(gShared[600u + best - kNx], gShared[600u + best], gShared[600u + best + kNx]);
    float4 info = load4(offBlock(g) + block * 4u);
    int2 dataLabel = d;
    if ((mrMode & kWrongAnchor) != 0u && info.z > 0.0f) dataLabel.x = clamp(d.x - 4, -kRx, kRx);
    float excess = load1(offCost(g) + block * kNL + uint(dataLabel.y + kRy) * kNx + uint(dataLabel.x + kRx)) - info.w;
    store4(offCoarse(g) + block * 4u, float4((float2(d) + sub) * 4.0f, excess, info.z));
    store1(offSup(g, 0u) + block, 0.0f);
    store1(offSup(g, 1u) + block, 0.0f);
}

// ---- pass 5 ------------------------------------------------------------------------------------------
// An anchor keeps its own motion, or a block touching a supported block moves like it. Either way the
// block's own data must not clearly contradict the vector.
void supportPass(uint2 xy)
{
    uint ping = mrHistory & 1u;
    for (uint g = 0u; g < 2u; ++g) {
        uint block = xy.y * mrGridW + xy.x;
        float4 mine = load4(offCoarse(g) + block * 4u);
        bool consistent = mine.z < 0.035f;
        bool supported = consistent && mine.w > 0.0f;
        static const int2 kNext[4] = {int2(1, 0), int2(-1, 0), int2(0, 1), int2(0, -1)};
        for (uint i = 0u; i < 4u && !supported && consistent; ++i) {
            int2 q = int2(xy) + kNext[i];
            if (any(q < 0) || q.x >= int(mrGridW) || q.y >= int(mrGridH)) continue;
            uint other = uint(q.y) * mrGridW + uint(q.x);
            if (load1(offSup(g, ping) + other) <= 0.0f) continue;
            supported = distance(load4(offCoarse(g) + other * 4u).xy, mine.xy) <= 6.0f;
        }
        store1(offSup(g, 1u - ping) + block, supported ? 1.0f : 0.0f);
    }
}

// ---- pass 6 ------------------------------------------------------------------------------------------
float pairTap(uint g, float2 at, float2 v)
{
    float2 other = at + (g == 0u ? v : -v);
    if (!inFrame(other)) return -1.0f;
    return min(abs(fullLuma(g, at) - fullLuma(1u - g, other)), 0.25f);
}

// 16x16 px window of one grid, at 2 px spacing
float cellCost(uint g, float2 c, float2 v)
{
    float sum = 0.0f, count = 0.0f;
    [loop] for (int j = 0; j < 8; ++j) {
        [loop] for (int i = 0; i < 8; ++i) {
            float e = pairTap(g, c + float2(i, j) * 2.0f - 7.0f, v);
            if (e >= 0.0f) { sum += e; count += 1.0f; }
        }
    }
    return count >= 16.0f ? sum / count : 0.2f;
}

void finePass(uint3 gid, uint tid)
{
    uint g = mrHistory;
    uint2 cell = gid.xy;
    float2 c = float2(cell * 8u) + 3.5f;
    int2 base = int2(floor((c - 7.5f) / 16.0f));
    float2 candidate[4];
    float supported[4];
    for (uint i = 0u; i < 4u; ++i) {
        int2 q = clamp(base + int2(i & 1u, i >> 1u), int2(0, 0), int2(mrGridW - 1u, mrGridH - 1u));
        uint block = uint(q.y) * mrGridW + uint(q.x);
        candidate[i] = load4(offCoarse(g) + block * 4u).xy;
        supported[i] = load1(offSup(g, 0u) + block);  // an even number of support passes ends in buffer 0
    }
    int radius = (mrMode & kRefineFine) != 0u ? 4 : 0;
    uint side = uint(2 * radius + 1);
    uint count = 4u * side * side;
    for (uint k = tid; k < count; k += 256u) {
        uint i = k / (side * side), rest = k % (side * side);
        float2 delta = float2(int(rest % side) - radius, int(rest / side) - radius);
        gShared[k] = cellCost(g, c, candidate[i] + delta);
    }
    GroupMemoryBarrierWithGroupSync();
    if (tid != 0u) return;
    float low = 1e9f;
    uint best = 0u;
    for (uint k = 0u; k < count; ++k) {
        uint i = k / (side * side), rest = k % (side * side);
        float2 delta = float2(int(rest % side) - radius, int(rest / side) - radius);
        // stay near the coarse prediction; prefer a candidate an anchor vouches for
        float e = gShared[k] + 0.0015f * length(delta) + (supported[i] > 0.0f ? 0.0f : 0.008f);
        if (e < low) { low = e; best = k; }
    }
    uint i = best / (side * side), rest = best % (side * side);
    int2 delta = int2(int(rest % side) - radius, int(rest / side) - radius);
    float2 sub = 0.0f;
    if (radius > 0 && abs(delta.x) < radius) sub.x = parabola(gShared[best - 1u], gShared[best], gShared[best + 1u]);
    if (radius > 0 && abs(delta.y) < radius)
        sub.y = parabola(gShared[best - side], gShared[best], gShared[best + side]);
    store4(offFine(g) + (cell.y * cellSize().x + cell.x) * 4u,
           float4(candidate[i] + float2(delta) + sub, gShared[best], supported[i]));
}

// ---- pass 7 ------------------------------------------------------------------------------------------
float4 fineAt(uint g, float2 p)
{
    int2 q = clamp(int2(floor(p / 8.0f)), int2(0, 0), int2(cellSize()) - 1);
    return load4(offFine(g) + (uint(q.y) * cellSize().x + uint(q.x)) * 4u);
}

// Disagreement of the two real pictures along v through output position p at time mrPhase.
float phaseCost(float2 p, float2 v, int taps, float spacing)
{
    float sum = 0.0f, count = 0.0f;
    [loop] for (int j = 0; j < taps; ++j) {
        [loop] for (int i = 0; i < taps; ++i) {
            float2 o = p + (float2(i, j) - 0.5f * float(taps - 1)) * spacing;
            float2 a = o - mrPhase * v, b = o + (1.0f - mrPhase) * v;
            if (!inFrame(a) || !inFrame(b)) continue;
            sum += min(abs(fullLuma(0u, a) - fullLuma(1u, b)), 0.25f);
            count += 1.0f;
        }
    }
    return count * 3.0f >= float(taps * taps) ? sum / count : 0.2f;
}

void projectPass(uint2 cell)
{
    if (any(cell >= cellSize())) return;
    float2 p = float2(cell * 8u) + 3.5f;
    float low = 1e9f;
    float4 chosen = 0.0f;   // vx, vy, photometric cost, code: 0 none, 1 both, 2 previous only, 3 current only
    float anchored = 0.0f;
    for (uint g = 0u; g < 2u; ++g) {
        for (int j = -1; j <= 1; ++j) {
            for (int i = -1; i <= 1; ++i) {
                // motion seen near the output position, then re-read where that motion says the content is
                float2 v = fineAt(g, p + float2(i, j) * 24.0f).xy;
                float2 s = g == 0u ? p - mrPhase * v : p + (1.0f - mrPhase) * v;
                v = fineAt(g, s).xy;
                float2 s0 = p - mrPhase * v, s1 = p + (1.0f - mrPhase) * v;
                float4 f0 = fineAt(0u, s0), f1 = fineAt(1u, s1);
                bool see0 = inFrame(s0) && distance(f0.xy, v) < 3.0f;
                bool see1 = inFrame(s1) && distance(f1.xy, v) < 3.0f;
                if (!see0 && !see1) continue;
                float cost = phaseCost(p, v, 5, 3.0f);
                // hidden in one picture: nothing to compare, so a moderate fixed score
                float e = (see0 && see1) ? cost : 0.035f + 0.002f * cost;
                float support = max(see0 ? f0.w : 0.0f, see1 ? f1.w : 0.0f);
                if (support <= 0.0f) e += 0.02f;
                if (e < low) {
                    low = e;
                    chosen = float4(v, cost, (see0 && see1) ? 1.0f : see0 ? 2.0f : 3.0f);
                    anchored = support;
                }
            }
        }
    }
    bool use = false;
    if (chosen.w > 0.0f && anchored > 0.0f) {
        ModelTaps m = modelAt(p);
        float2 vm = modelMotion(m);
        float modelCost = modelDisagreement(p, m, 5, 3.0f);
        bool fits = chosen.w == 1.0f ? (chosen.z < 0.07f && chosen.z <= modelCost + 0.01f)
                                     : (mrMode & kTwoSidedOnly) == 0u && modelCost > 0.04f;
        use = fits && distance(vm, chosen.xy) > 1.5f;
    }
    uint at = (cell.y * cellSize().x + cell.x) * 4u;
    store4(offCell(0u) + at, chosen);
    // bit 8 of the code: the guard lets this cell replace the model; bit 16: anchored
    store4(offCell(1u) + at, float4(chosen.xy, chosen.z,
                                    chosen.w + (use ? 8.0f : 0.0f) + (anchored > 0.0f ? 16.0f : 0.0f)));
}

// ---- pass 8 ------------------------------------------------------------------------------------------
// Majority of the guard over 3x3 and the medoid of the replacing vectors: no isolated switched cells.
void cleanPass(uint2 cell)
{
    if (any(cell >= cellSize())) return;
    float4 list[9];
    uint n = 0u;
    bool mine = false;
    float4 self = load4(offCell(1u) + (cell.y * cellSize().x + cell.x) * 4u);
    for (int y = -1; y <= 1; ++y) {
        for (int x = -1; x <= 1; ++x) {
            int2 q = int2(cell) + int2(x, y);
            if (any(q < 0) || any(q >= int2(cellSize()))) continue;
            float4 v = load4(offCell(1u) + (uint(q.y) * cellSize().x + uint(q.x)) * 4u);
            if ((uint(v.w) & 8u) == 0u) continue;
            if (x == 0 && y == 0) mine = true;
            list[n++] = v;
        }
    }
    float4 result = float4(self.xy, self.z, 0.0f);
    if (n >= (mine ? 4u : 6u)) {
        float low = 1e9f;
        uint medoid = 0u;
        for (uint i = 0u; i < n; ++i) {
            float e = 0.0f;
            for (uint j = 0u; j < n; ++j) e += min(distance(list[i].xy, list[j].xy), 16.0f);
            if (e < low) { low = e; medoid = i; }
        }
        float4 pick = (mine && distance(self.xy, list[medoid].xy) <= 3.0f) ? self : list[medoid];
        result = float4(pick.xy, pick.z, float(uint(pick.w) & 3u));
    }
    store4(offCell(0u) + (cell.y * cellSize().x + cell.x) * 4u, result);
}

// ---- pass 9 ------------------------------------------------------------------------------------------
float3 encodeSigned(float3 v) { return saturate((512.0f + 4.0f * v) / 1023.0f); }

void mergePixel(uint2 xy)
{
    if (xy.x >= srcW || xy.y >= srcH) return;
    if (skipPair()) {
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

    // the four nearest output cells; the best matching replacing one decides, agreeing ones are averaged
    float2 grid = (p - 3.5f) / 8.0f;
    int2 base = int2(floor(grid));
    float2 f = grid - float2(base);
    float4 cell[4];
    float weight[4];
    float total = 0.0f, low = 1e9f;
    uint best = 0u;
    for (uint i = 0u; i < 4u; ++i) {
        int2 q = clamp(base + int2(i & 1u, i >> 1u), int2(0, 0), int2(cellSize()) - 1);
        cell[i] = load4(offCell(0u) + (uint(q.y) * cellSize().x + uint(q.x)) * 4u);
        weight[i] = ((i & 1u) != 0u ? f.x : 1.0f - f.x) * ((i >> 1u) != 0u ? f.y : 1.0f - f.y);
        if (cell[i].w <= 0.0f) continue;
        total += weight[i];
        float e = phaseCost(p, cell[i].xy, 3, 2.0f) - 0.004f * weight[i];
        if (e < low) { low = e; best = i; }
    }
    float gain = smoothstep(0.25f, 0.75f, total);
    float2 v = 0.0f;
    uint code = 0u;
    if (gain > 0.0f) {
        float sum = 0.0f;
        for (uint i = 0u; i < 4u; ++i) {
            if (cell[i].w <= 0.0f || distance(cell[i].xy, cell[best].xy) > 2.0f) continue;
            v += cell[i].xy * (weight[i] + 1e-3f);
            sum += weight[i] + 1e-3f;
        }
        v /= sum;
        code = uint(cell[best].w);
    }
    // A cell can be right for its surface and wrong for a thin thing inside it, so each pixel may veto.
    if (gain > 0.0f && (mrMode & kNoPixelGuard) == 0u) {
        if (code == 1u)
            gain *= 1.0f - smoothstep(0.01f, 0.04f,
                                      phaseCost(p, v, 3, 1.5f) - modelDisagreement(p, m, 3, 1.5f));
        float still = 0.0f;   // how much the two real pictures differ right here, without any motion
        [unroll] for (uint k = 0u; k < 9u; ++k) {
            float2 o = p + (float2(k % 3u, k / 3u) - 1.0f) * 1.5f;
            still += abs(fullLuma(0u, o) - fullLuma(1u, o)) / 9.0f;
        }
        if (length(v) > 2.0f) gain *= smoothstep(0.008f, 0.025f, still);
    }

    uint view = (mrMode >> 4u) & 15u;
    if (view == 2u) {  // vector the output pixel uses: the estimate where it replaces, else the model's
        bool used = gain > 0.5f;
        outTex[xy] = float4(encodeSigned(float3(used ? v : modelMotion(m), used ? 50.0f : 0.0f)), 1.0f);
        return;
    }
    if (view == 4u) {  // the estimate before the guard; third channel 50 where an anchor supports it
        float4 raw = load4(offCell(1u) + (min(xy.y >> 3u, cellSize().y - 1u) * cellSize().x +
                                          min(xy.x >> 3u, cellSize().x - 1u)) * 4u);
        outTex[xy] = float4(encodeSigned(float3(raw.xy, (uint(raw.w) & 16u) != 0u ? 50.0f : 0.0f)), 1.0f);
        return;
    }

    if (gain > 0.0f) {
        float2 a = p - mrPhase * v, b = p + (1.0f - mrPhase) * v;
        float3 ca = prevTex.SampleLevel(linearClamp, toUv(a), 0.0f).rgb;
        float3 cb = currTex.SampleLevel(linearClamp, toUv(b), 0.0f).rgb;
        bool useA = code != 3u && inFrame(a), useB = code != 2u && inFrame(b);
        if (useA || useB) {
            float3 est = (useA && useB) ? lerp(ca, cb, mrPhase) : useA ? ca : cb;
            rgb = lerp(rgb, est, gain);
        }
    }
    outTex[xy] = float4(rgb, 1.0f);
}

[numthreads(16, 16, 1)]
void main(uint3 gid : SV_GroupID, uint3 gtid : SV_GroupThreadID, uint3 dtid : SV_DispatchThreadID)
{
    uint tid = gtid.y * 16u + gtid.x;
    if (mrPass == 9u) {
        mergePixel(dtid.xy);
        return;
    }
    if (skipPair()) return;
    switch (mrPass) {
    case 0u: lumaPass(dtid.xy); break;
    case 1u: costPass(gid, tid); break;
    case 2u: anchorPass(gid.xy, tid); break;
    case 3u: sgmPass(gid, tid); break;
    case 4u: coarsePass(gid.xy, tid); break;
    case 5u: if (tid == 0u) supportPass(gid.xy); break;
    case 6u: finePass(gid, tid); break;
    case 7u: projectPass(dtid.xy); break;
    default: cleanPass(dtid.xy); break;
    }
}
