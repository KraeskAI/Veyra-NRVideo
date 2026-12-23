// SPDX-License-Identifier: GPL-3.0-only
// Research helpers (M13/M14): the VFG Medium stage tensors at one output pixel, as VfgAmdMedFinalWarp combines them.

float lumaOf(float3 c) { return dot(c, float3(0.2627f, 0.6780f, 0.0593f)); }

float2 toUv(float2 p) { return (p + 0.5f) / float2(srcW, srcH); }

bool inFrame(float2 p) { return all(p >= 0.0f) && all(p <= float2(srcW - 1u, srcH - 1u)); }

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
