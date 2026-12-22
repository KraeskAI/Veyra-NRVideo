// SPDX-License-Identifier: GPL-3.0-only
// Bindings follow NVIDIA Image Scaling SDK v1.0.3 (see third_party/nis).
#define NIS_HLSL 1
#define NIS_SCALER 1
#define NIS_VIEWPORT_SUPPORT 1
#define NIS_BLOCK_WIDTH 32
#define NIS_BLOCK_HEIGHT 24
#define NIS_THREAD_GROUP_SIZE 256

cbuffer NisConstants : register(b0) {
    float kDetectRatio, kDetectThres, kMinContrastRatio, kRatioNorm;
    float kContrastBoost, kEps, kSharpStartY, kSharpScaleY;
    float kSharpStrengthMin, kSharpStrengthScale, kSharpLimitMin, kSharpLimitScale;
    float kScaleX, kScaleY, kDstNormX, kDstNormY;
    float kSrcNormX, kSrcNormY;
    uint kInputViewportOriginX, kInputViewportOriginY, kInputViewportWidth, kInputViewportHeight;
    uint kOutputViewportOriginX, kOutputViewportOriginY, kOutputViewportWidth, kOutputViewportHeight;
    float reserved0, reserved1;
};

SamplerState samplerLinearClamp : register(s1);
Texture2D<float4> in_texture : register(t0);
Texture2D<float4> coef_scaler : register(t1);
Texture2D<float4> coef_usm : register(t2);
RWTexture2D<float4> out_texture : register(u0);

float4 NisToWorking(float4 value) {
#if NIS_HDR_MODE == 0
    // Decode SDR at the store so later effects receive the linear working signal.
    const float3 rgb = max(value.rgb, 0.0);
    value.rgb = select(rgb <= 0.04045, rgb / 12.92, pow((rgb + 0.055) / 1.055, 2.4));
#endif
    return value;
}

// The kernel takes sqrt(luminance) of linear HDR. scRGB holds colours outside BT.709 as negative channels, so
// rounding can leave a texel's luminance a hair below zero; sqrt then returns NaN and the filter taps spread it
// over a block of output pixels. The vendored kernel has no hook there, so its sqrt is clamped from here.
float NisSqrt(float value) { return sqrt(max(value, 0.0)); }
#define sqrt(value) NisSqrt(value)
#define NVTEX_STORE(texture, position, value) texture[position] = NisToWorking(value)

#ifdef VEYRA_NIS_ADAPTIVE
// Research arm, never compiled into the product DXIL (M12, docs/AMD_M12_QUALITY_2026-12-22.md). The sharpening
// gain of each output pixel follows the 6x6 source luma support: weak, incoherent gradients (flat areas and codec
// noise) get the floor, strong or well-oriented detail keeps the configured strength. Never above the baseline.
#ifndef VEYRA_NIS_GAIN_FLOOR
#define VEYRA_NIS_GAIN_FLOOR 0.0
#endif
static float gNisGain = 1.0;
#define kSharpStrengthMin (kSharpStrengthMin * gNisGain)
#define kSharpStrengthScale (kSharpStrengthScale * gNisGain)
#define kSharpLimitMin (kSharpLimitMin * gNisGain)
#define kSharpLimitScale (kSharpLimitScale * gNisGain)

float NisAdaptiveGain(float p[6][6]) {
    float xx = 0.0, yy = 0.0, xy = 0.0, amplitude = 0.0;
    [unroll] for (int i = 1; i < 5; ++i) {
        [unroll] for (int j = 1; j < 5; ++j) {
            const float a = 0.5 * (p[i][j + 1] - p[i][j - 1]);
            const float b = 0.5 * (p[i + 1][j] - p[i - 1][j]);
            xx += a * a;
            yy += b * b;
            xy += a * b;
            amplitude += abs(a) + abs(b);
        }
    }
    amplitude /= 16.0;
    const float coherence = sqrt((xx - yy) * (xx - yy) + 4.0 * xy * xy) / max(xx + yy, 1e-8);
    const float detail = smoothstep(0.006, 0.030, amplitude * (0.6 + 0.8 * coherence));
    return lerp(float(VEYRA_NIS_GAIN_FLOOR), 1.0, detail);
}
#include VEYRA_NIS_KERNEL
#else
#include "../third_party/nis/NIS_Scaler.h"
#endif
#undef sqrt

[numthreads(NIS_THREAD_GROUP_SIZE, 1, 1)]
void main(uint3 groupIndex : SV_GroupID, uint3 threadIndex : SV_GroupThreadID) {
    NVScaler(groupIndex.xy, threadIndex.x);
}
