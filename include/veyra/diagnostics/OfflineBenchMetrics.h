// SPDX-License-Identifier: GPL-3.0-only
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <numeric>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace veyra::diagnostics {

struct DistributionStats {
    uint64_t samples = 0;
    double mean = 0.0;
    double median = 0.0;
    double p95 = 0.0;
    double p99 = 0.0;
    double min = 0.0;
    double max = 0.0;
};

inline double percentileSorted(const std::vector<double>& sorted, double q) {
    if (sorted.empty()) return 0.0;
    if (sorted.size() == 1) return sorted.front();
    const double clamped = std::clamp(q, 0.0, 1.0);
    const double pos = clamped * static_cast<double>(sorted.size() - 1);
    const size_t lo = static_cast<size_t>(std::floor(pos));
    const size_t hi = std::min(sorted.size() - 1, lo + 1);
    const double frac = pos - static_cast<double>(lo);
    return sorted[lo] * (1.0 - frac) + sorted[hi] * frac;
}

inline DistributionStats computeDistribution(const std::vector<double>& rawValues) {
    std::vector<double> clean;
    clean.reserve(rawValues.size());
    for (const double v : rawValues) {
        if (std::isfinite(v)) clean.push_back(v);
    }
    DistributionStats out{};
    if (clean.empty()) return out;
    std::sort(clean.begin(), clean.end());
    out.samples = static_cast<uint64_t>(clean.size());
    double sum = 0.0;
    for (const double v : clean) sum += v;
    out.mean = sum / static_cast<double>(clean.size());
    out.min = clean.front();
    out.max = clean.back();
    const size_t mid = clean.size() / 2;
    out.median = (clean.size() % 2 == 1)
        ? clean[mid]
        : 0.5 * (clean[mid - 1] + clean[mid]);
    out.p95 = percentileSorted(clean, 0.95);
    out.p99 = percentileSorted(clean, 0.99);
    return out;
}

// Offline throughput strictly separates real source frames from generated frames.
// Holds (fallback repeats when interpolation is unavailable) are tracked separately
// and never counted as generated frames. None of these rates represent physical
// display refresh or scanout FPS.
struct ThroughputTelemetry {
    uint64_t warmupRealFrames = 0;
    uint64_t warmupGeneratedFrames = 0;
    uint64_t realFrames = 0;
    uint64_t generatedFrames = 0;
    uint64_t holdFrames = 0;
    uint64_t totalCompletedOutputFrames = 0;
    double timedWallSeconds = 0.0;
    double realFps = 0.0;
    double generatedFps = 0.0;
    double totalCompletedOutputFps = 0.0;
};

inline ThroughputTelemetry computeThroughput(uint64_t warmupReal,
                                             uint64_t warmupGenerated,
                                             uint64_t timedReal,
                                             uint64_t timedGenerated,
                                             uint64_t timedHold,
                                             double timedWallSeconds) {
    ThroughputTelemetry t{};
    t.warmupRealFrames = warmupReal;
    t.warmupGeneratedFrames = warmupGenerated;
    t.realFrames = timedReal;
    t.generatedFrames = timedGenerated;
    t.holdFrames = timedHold;
    t.totalCompletedOutputFrames = timedReal + timedGenerated;
    t.timedWallSeconds = (std::isfinite(timedWallSeconds) && timedWallSeconds > 0.0) ? timedWallSeconds : 0.0;
    if (t.timedWallSeconds > 0.0) {
        t.realFps = static_cast<double>(timedReal) / t.timedWallSeconds;
        t.generatedFps = static_cast<double>(timedGenerated) / t.timedWallSeconds;
        t.totalCompletedOutputFps = static_cast<double>(t.totalCompletedOutputFrames) / t.timedWallSeconds;
    }
    return t;
}

struct GpuStageTelemetry {
    DistributionStats graphSpanMs;
    DistributionStats colorMs;
    DistributionStats srMs;
    DistributionStats flowMs;
    DistributionStats nrMs;
    DistributionStats residualMs;
    DistributionStats fgBatchMs;
    std::array<DistributionStats, 7> fgSubframeMs{};
    DistributionStats videoDenoiseMs;
    DistributionStats antiAliasMs;
    DistributionStats hudMs;
    DistributionStats borderGuardMs;
    DistributionStats fgAntiFlickerMs;
    double amortizedPerOutputFrameMedianMs = 0.0;
    uint64_t timerSkipped = 0;
    uint64_t timerOverflow = 0;
};

struct VramTelemetry {
    uint64_t dedicatedAdapterBytes = 0;
    uint64_t localBudgetBytes = 0;
    uint64_t localBaselineBytes = 0;
    uint64_t localPostInitBytes = 0;
    uint64_t localSteadyMedianBytes = 0;
    uint64_t localPeakBytes = 0;
    uint64_t localDeltaPeakBytes = 0;
    uint64_t nonLocalBaselineBytes = 0;
    uint64_t nonLocalPeakBytes = 0;
    uint64_t processWorkingSetPeakBytes = 0;
    uint64_t processPrivateBytesPeak = 0;
};

inline uint64_t computeMedianBytes(std::vector<uint64_t> samples) {
    if (samples.empty()) return 0;
    std::sort(samples.begin(), samples.end());
    const size_t mid = samples.size() / 2;
    if (samples.size() % 2 == 1) return samples[mid];
    return samples[mid - 1] + (samples[mid] - samples[mid - 1]) / 2;
}

// Headless offline pipeline latency per source frame / pair.
// Explicitly separated from physical display scanout / HDMI-to-photon latency.
struct LatencyTelemetry {
    DistributionStats decodeCpuMs;
    DistributionStats submitCpuMs;
    DistributionStats gpuFenceWaitMs;
    DistributionStats frameTurnaroundMs;
    DistributionStats fgPairTurnaroundMs;
    bool fits30RealBudget33_3ms = false;
    bool fits60RealBudget16_7ms = false;
    bool fits30To90PairBudget33_3ms = false;
};

struct LimiterSummary {
    std::string primaryLimiter = "unknown";
    double decodeSharePct = 0.0;
    double submitSharePct = 0.0;
    double gpuWaitSharePct = 0.0;
    double dominantGpuStageMs = 0.0;
    std::string dominantGpuStage = "none";
};

inline LimiterSummary classifyLimiter(const LatencyTelemetry& latency,
                                      const GpuStageTelemetry& gpu) {
    LimiterSummary out{};
    const double total = std::max(1e-6,
        latency.decodeCpuMs.median + latency.submitCpuMs.median + latency.gpuFenceWaitMs.median);
    out.decodeSharePct = 100.0 * latency.decodeCpuMs.median / total;
    out.submitSharePct = 100.0 * latency.submitCpuMs.median / total;
    out.gpuWaitSharePct = 100.0 * latency.gpuFenceWaitMs.median / total;

    struct StageCandidate {
        const char* name;
        double ms;
    };
    const std::array<StageCandidate, 8> stages{{
        {"gpu-fg", gpu.fgBatchMs.median},
        {"gpu-sr", gpu.srMs.median},
        {"gpu-flow", gpu.flowMs.median},
        {"gpu-nr", gpu.nrMs.median + gpu.residualMs.median},
        {"gpu-denoise", gpu.videoDenoiseMs.median},
        {"gpu-aa", gpu.antiAliasMs.median},
        {"gpu-hud", gpu.hudMs.median + gpu.borderGuardMs.median + gpu.fgAntiFlickerMs.median},
        {"gpu-color-ingest", gpu.colorMs.median},
    }};
    for (const auto& s : stages) {
        if (s.ms > out.dominantGpuStageMs) {
            out.dominantGpuStageMs = s.ms;
            out.dominantGpuStage = s.name;
        }
    }

    const double gpuEffectiveMs = std::max(latency.gpuFenceWaitMs.median + latency.submitCpuMs.median * 0.5,
                                           gpu.graphSpanMs.median);
    if (latency.decodeCpuMs.median > gpuEffectiveMs &&
        latency.decodeCpuMs.median >= latency.submitCpuMs.median) {
        out.primaryLimiter = "cpu-decode";
    } else if (out.dominantGpuStageMs > 0.0) {
        out.primaryLimiter = out.dominantGpuStage;
    } else if (latency.gpuFenceWaitMs.median >= latency.submitCpuMs.median) {
        out.primaryLimiter = "gpu-queue";
    } else {
        out.primaryLimiter = "cpu-submit";
    }
    return out;
}

struct WorkVerification {
    bool verified = false;
    uint32_t outputWidth = 0;
    uint32_t outputHeight = 0;
    std::string outputFormat;
    std::string realFrameSha256;
    double realLumaMeanNorm = 0.0;
    double realLumaMinNorm = 0.0;
    double realLumaMaxNorm = 0.0;
    bool hasGeneratedSample = false;
    std::string generatedFrameSha256;
    double genVsRealMadNorm = 0.0;
    uint64_t srEvaluations = 0;
    uint64_t flowExecutions = 0;
    uint64_t nrEvaluations = 0;
    uint64_t fgCandidates = 0;
    uint64_t fgValidFrames = 0;
    uint64_t fgInvalidFrames = 0;
    uint64_t fgDisabledFrames = 0;
    uint64_t processErrors = 0;
    uint32_t deviceRemovedReason = 0;
};

struct BenchValidationResult {
    bool passed = true;
    std::vector<std::string> failures;
};

// Enforces benchmark-checklist Q3 (arithmetic bounds), Q4 (errors/invalid outputs),
// and Q7 (confirming requested work actually executed inside the timed region).
inline BenchValidationResult validateBenchRun(bool srRequested,
                                              bool fgRequested,
                                              uint32_t fgMultiplier,
                                              const ThroughputTelemetry& throughput,
                                              const GpuStageTelemetry& gpu,
                                              const LatencyTelemetry& latency,
                                              const WorkVerification& work) {
    BenchValidationResult res{};
    auto fail = [&](std::string msg) {
        res.passed = false;
        res.failures.push_back(std::move(msg));
    };

    if (work.processErrors != 0) fail("non-zero graph process error count");
    if (work.deviceRemovedReason != 0) fail("D3D12 device removed during benchmark");
    if (throughput.realFrames == 0) fail("zero timed real frames processed");
    if (throughput.timedWallSeconds <= 0.0) fail("non-positive timed wall duration");

    if (!fgRequested) {
        if (throughput.generatedFrames != 0 || throughput.generatedFps != 0.0) {
            fail("FG disabled but non-zero generated frames reported");
        }
    } else {
        const uint64_t expectedGen = throughput.realFrames * static_cast<uint64_t>(fgMultiplier > 1 ? fgMultiplier - 1 : 0);
        if (throughput.generatedFrames == 0) {
            fail("FG enabled but zero generated frames produced in timed window");
        }
        if (throughput.holdFrames != 0) {
            fail("FG produced fallback hold frames inside timed window");
        }
        if (throughput.generatedFrames != expectedGen) {
            fail("FG generated frame count does not match realFrames * (multiplier - 1)");
        }
        if (work.fgInvalidFrames != 0) {
            fail("FG reported invalid generated frames");
        }
        if (!work.hasGeneratedSample || work.generatedFrameSha256.empty()) {
            fail("FG post-run generated texture verification missing");
        }
        if (work.generatedFrameSha256 == work.realFrameSha256 || work.genVsRealMadNorm <= 1e-6) {
            fail("FG generated frame is identical to real frame (duplicate/no-op suspect)");
        }
    }

    if (srRequested && work.srEvaluations == 0) {
        fail("SR requested but srEvaluations counter remained zero");
    }

    if (!work.verified || work.realFrameSha256.empty()) {
        fail("post-run output texture readback verification did not complete");
    }
    if ((work.realLumaMaxNorm - work.realLumaMinNorm) <= 1e-4) {
        fail("verified output frame has flat/blank dynamic range");
    }

    // Arithmetic limit check (Q3): in synchronous depth-1 mode, realFps cannot exceed
    // 1000 / mean(frameTurnaroundMs) by more than measurement boundary tolerance (5%).
    if (latency.frameTurnaroundMs.mean > 0.0) {
        const double upperBoundRealFps = (1000.0 / latency.frameTurnaroundMs.mean) * 1.05;
        if (throughput.realFps > upperBoundRealFps) {
            fail("realFps exceeds arithmetic upper bound from mean frameTurnaroundMs");
        }
    }
    // Likewise, if GPU queue timestamps span median G ms on a single direct queue,
    // realFps cannot exceed 1000 / mean(graphSpanMs) * 1.10 unless empty.
    if (gpu.graphSpanMs.mean > 0.1) {
        const double gpuBoundRealFps = (1000.0 / gpu.graphSpanMs.mean) * 1.10;
        if (throughput.realFps > gpuBoundRealFps) {
            fail("realFps exceeds arithmetic upper bound from D3D12 GPU queue execution span");
        }
    }

    return res;
}

struct MetricRange {
    uint64_t runs = 0;
    double median = 0.0;
    double min = 0.0;
    double max = 0.0;
    double mean = 0.0;
};

inline MetricRange summarizeAcrossRuns(const std::vector<double>& values) {
    const auto d = computeDistribution(values);
    return MetricRange{d.samples, d.median, d.min, d.max, d.mean};
}

} // namespace veyra::diagnostics
