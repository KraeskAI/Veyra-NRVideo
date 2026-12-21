// SPDX-License-Identifier: GPL-3.0-only
#include "veyra/diagnostics/OfflineBenchMetrics.h"
#include "veyra/diagnostics/SyntheticSceneGenerator.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <string>
#include <vector>

namespace {

using namespace veyra::diagnostics;

int g_passed = 0;
int g_failed = 0;

void check(bool cond, const char* expr, int line) {
    if (cond) {
        ++g_passed;
    } else {
        ++g_failed;
        std::fprintf(stderr, "FAIL line %d: %s\n", line, expr);
    }
}

#define CHECK(expr) check((expr), #expr, __LINE__)
#define CHECK_NEAR(a, b, eps) check(std::fabs(double(a) - double(b)) <= double(eps), #a " ~= " #b, __LINE__)

void testDistributionStats() {
    const auto empty = computeDistribution({});
    CHECK(empty.samples == 0);
    CHECK_NEAR(empty.median, 0.0, 1e-9);

    const auto odd = computeDistribution({9.0, 1.0, 5.0, std::numeric_limits<double>::quiet_NaN(), 3.0, 7.0});
    CHECK(odd.samples == 5);
    CHECK_NEAR(odd.min, 1.0, 1e-9);
    CHECK_NEAR(odd.max, 9.0, 1e-9);
    CHECK_NEAR(odd.median, 5.0, 1e-9);
    CHECK_NEAR(odd.mean, 5.0, 1e-9);
    CHECK(odd.p95 >= 8.5 && odd.p95 <= 9.0);

    const auto even = computeDistribution({10.0, 20.0, 30.0, 40.0});
    CHECK(even.samples == 4);
    CHECK_NEAR(even.median, 25.0, 1e-9);
    CHECK_NEAR(even.mean, 25.0, 1e-9);
}

void testThroughputSeparation() {
    // FG Off: generatedFrames and generatedFps must be strictly 0.
    const auto noFg = computeThroughput(10, 0, 60, 0, 0, 0.5);
    CHECK(noFg.realFrames == 60);
    CHECK(noFg.generatedFrames == 0);
    CHECK(noFg.totalCompletedOutputFrames == 60);
    CHECK_NEAR(noFg.realFps, 120.0, 1e-6);
    CHECK_NEAR(noFg.generatedFps, 0.0, 1e-9);
    CHECK_NEAR(noFg.totalCompletedOutputFps, 120.0, 1e-6);

    // 3X FG (1 real + 2 generated per source frame, e.g. 30 -> 90 target):
    // realFps and generatedFps are separated; holds do not inflate generatedFps.
    const auto fg3x = computeThroughput(12, 24, 60, 120, 0, 2.0);
    CHECK(fg3x.realFrames == 60);
    CHECK(fg3x.generatedFrames == 120);
    CHECK(fg3x.totalCompletedOutputFrames == 180);
    CHECK_NEAR(fg3x.realFps, 30.0, 1e-6);
    CHECK_NEAR(fg3x.generatedFps, 60.0, 1e-6);
    CHECK_NEAR(fg3x.totalCompletedOutputFps, 90.0, 1e-6);
}

void testLimiterAndValidation() {
    ThroughputTelemetry tp = computeThroughput(12, 12, 60, 60, 0, 0.6); // 100 real FPS, 100 gen FPS
    GpuStageTelemetry gpu{};
    gpu.graphSpanMs = computeDistribution({8.2, 8.4, 8.5});
    gpu.colorMs = computeDistribution({0.25, 0.26, 0.27});
    gpu.srMs = computeDistribution({1.8, 1.9, 2.0});
    gpu.fgBatchMs = computeDistribution({6.1, 6.2, 6.3});

    LatencyTelemetry lat{};
    lat.decodeCpuMs = computeDistribution({1.1, 1.2, 1.3});
    lat.submitCpuMs = computeDistribution({0.4, 0.45, 0.5});
    lat.gpuFenceWaitMs = computeDistribution({8.0, 8.1, 8.2});
    lat.frameTurnaroundMs = computeDistribution({9.6, 9.8, 10.0});

    const auto lim = classifyLimiter(lat, gpu);
    CHECK(lim.primaryLimiter == "gpu-fg");
    CHECK(lim.dominantGpuStage == "gpu-fg");

    WorkVerification work{};
    work.verified = true;
    work.outputWidth = 3840;
    work.outputHeight = 2160;
    work.outputFormat = "R10G10B10A2_UNORM";
    work.realFrameSha256 = "AAAABBBB";
    work.generatedFrameSha256 = "CCCCDDDD";
    work.hasGeneratedSample = true;
    work.genVsRealMadNorm = 0.025;
    work.realLumaMinNorm = 0.02;
    work.realLumaMeanNorm = 0.34;
    work.realLumaMaxNorm = 0.88;
    work.srEvaluations = 72;
    work.fgValidFrames = 72;

    const auto okRes = validateBenchRun(true, true, 2, tp, gpu, lat, work);
    CHECK(okRes.passed);
    CHECK(okRes.failures.empty());

    // Duplicate generated == real frame must be rejected (AGENTS.md anti-fake-FG guard).
    WorkVerification dupWork = work;
    dupWork.generatedFrameSha256 = dupWork.realFrameSha256;
    dupWork.genVsRealMadNorm = 0.0;
    const auto dupRes = validateBenchRun(true, true, 2, tp, gpu, lat, dupWork);
    CHECK(!dupRes.passed);

    // Impossible FPS breaking arithmetic bound must be rejected (benchmark-checklist Q3).
    ThroughputTelemetry brokenTp = computeThroughput(12, 12, 6000, 6000, 0, 0.6);
    const auto brokenRes = validateBenchRun(true, true, 2, brokenTp, gpu, lat, work);
    CHECK(!brokenRes.passed);
}

void testSyntheticSdrHdrParityAndRegimes() {
    constexpr uint32_t W = 320;
    constexpr uint32_t H = 180;

    std::vector<uint8_t> sdr0A, sdr0B, sdr1;
    encodeSyntheticSdrYuv420p(W, H, 0, SyntheticPreset::NativeComposite, sdr0A);
    encodeSyntheticSdrYuv420p(W, H, 0, SyntheticPreset::NativeComposite, sdr0B);
    encodeSyntheticSdrYuv420p(W, H, 1, SyntheticPreset::NativeComposite, sdr1);

    CHECK(sdr0A.size() == size_t(W) * H * 3 / 2);
    // Bit-exact determinism across repeated calls.
    CHECK(sdr0A == sdr0B);
    // Motion + wind sway must change frame 1 relative to frame 0.
    CHECK(sdr0A != sdr1);

    // Limited-range 8-bit BT.709 code bounds: Y in [16..235], Cb/Cr in [16..240].
    const size_t yCount = size_t(W) * H;
    bool sdrBoundsOk = true;
    for (size_t i = 0; i < yCount; ++i) {
        if (sdr0A[i] < 16 || sdr0A[i] > 235) { sdrBoundsOk = false; break; }
    }
    for (size_t i = yCount; i < sdr0A.size(); ++i) {
        if (sdr0A[i] < 16 || sdr0A[i] > 240) { sdrBoundsOk = false; break; }
    }
    CHECK(sdrBoundsOk);

    std::vector<uint16_t> hdr0A, hdr0B, hdr1;
    encodeSyntheticHdr10Yuv420p10le(W, H, 0, SyntheticPreset::NativeComposite, hdr0A);
    encodeSyntheticHdr10Yuv420p10le(W, H, 0, SyntheticPreset::NativeComposite, hdr0B);
    encodeSyntheticHdr10Yuv420p10le(W, H, 1, SyntheticPreset::NativeComposite, hdr1);

    CHECK(hdr0A.size() == size_t(W) * H * 3 / 2);
    CHECK(hdr0A == hdr0B);
    CHECK(hdr0A != hdr1);

    // Limited-range 10-bit BT.2020 PQ code bounds: Y in [64..940], Cb/Cr in [64..960].
    bool hdrBoundsOk = true;
    uint16_t maxHdrY = 0;
    for (size_t i = 0; i < yCount; ++i) {
        if (hdr0A[i] < 64 || hdr0A[i] > 940) { hdrBoundsOk = false; break; }
        if (hdr0A[i] > maxHdrY) maxHdrY = hdr0A[i];
    }
    for (size_t i = yCount; i < hdr0A.size(); ++i) {
        if (hdr0A[i] < 64 || hdr0A[i] > 960) { hdrBoundsOk = false; break; }
    }
    CHECK(hdrBoundsOk);
    // Sun specular peak (> 500 nits -> PQ > 0.68 -> 10-bit Y > 650) must exercise true HDR range.
    CHECK(maxHdrY > 650);

    // Verify stationary center crosshair HUD pixel stays crisp and identical across frames 0 and 1,
    // while foliage/motion pixels move across frames 0 and 1.
    const uint32_t crossX = W / 2 + 4;
    const uint32_t crossY = H / 2;
    CHECK(sdr0A[size_t(crossY) * W + crossX] == sdr1[size_t(crossY) * W + crossX]);
    CHECK(hdr0A[size_t(crossY) * W + crossX] == hdr1[size_t(crossY) * W + crossX]);

    // Verify upper-right precision gradient ramp is monotonically non-decreasing in both SDR and HDR10.
    const uint32_t rampY = H * 7 / 100;
    const uint32_t rampX0 = W * 55 / 100;
    const uint32_t rampX1 = W * 92 / 100;
    bool sdrMono = true;
    bool hdrMono = true;
    for (uint32_t x = rampX0 + 1; x <= rampX1; ++x) {
        if (sdr0A[size_t(rampY) * W + x] < sdr0A[size_t(rampY) * W + (x - 1)]) sdrMono = false;
        if (hdr0A[size_t(rampY) * W + x] < hdr0A[size_t(rampY) * W + (x - 1)]) hdrMono = false;
    }
    CHECK(sdrMono);
    CHECK(hdrMono);
    CHECK(hdr0A[size_t(rampY) * W + rampX1] > hdr0A[size_t(rampY) * W + rampX0] + 100);

    // Prescaled 720->1080 preset produces valid distinct world while keeping crisp native HUD.
    std::vector<uint8_t> preSdr;
    encodeSyntheticSdrYuv420p(W, H, 0, SyntheticPreset::Prescaled720WithHud, preSdr);
    CHECK(preSdr.size() == sdr0A.size());
    CHECK(preSdr != sdr0A);
    CHECK(preSdr[size_t(crossY) * W + crossX] == sdr0A[size_t(crossY) * W + crossX]);
}

} // namespace

int main() {
    testDistributionStats();
    testThroughputSeparation();
    testLimiterAndValidation();
    testSyntheticSdrHdrParityAndRegimes();
    std::printf("veyra_offline_bench_tests: passed=%d failed=%d\n", g_passed, g_failed);
    return g_failed == 0 ? 0 : 1;
}
