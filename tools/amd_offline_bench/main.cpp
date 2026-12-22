// SPDX-License-Identifier: GPL-3.0-only
// veyra_amd_offline_bench - Reproducible headless offline benchmark probe & synthetic
// SDR/HDR10 corpus generator for AMD RX 6700 XT enhancement research (Milestone M0+).
//
// Design guarantees:
//   - Zero UI windows, swapchains, audio devices, capture card access, or controller hooks.
//   - Never interrupts Daily, Tester, Remote Play, or desktop display state.
//   - Exercises the production MediaFileSource + describeStages + EnhanceGraph D3D12 path.
//   - Records real FPS and generated FPS, D3D12 hardware GPU stage timestamps, DXGI VRAM
//     (baseline / post-init / steady / peak / delta + process memory), and per-frame/pair
//     pipeline latency separately.
//   - Performs zero pixel readbacks inside the timed window; verifies actual GPU output
//     once after the timed window drains (SHA-256 digest, dynamic range, gen != real MAD).

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <psapi.h>
#include <d3d12.h>
#include <d3d12sdklayers.h>
#include <dxgi1_6.h>
#include <wrl/client.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <format>
#include <fstream>
#include <iostream>
#include <memory>
#include <optional>
#include <sstream>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

extern "C" {
#include <libavutil/frame.h>
}

#include "veyra/FileIdentity.h"
#include "veyra/Log.h"
#include "veyra/RuntimePaths.h"
#include "veyra/diagnostics/FrameMetrics.h"
#include "veyra/diagnostics/OfflineBenchMetrics.h"
#include "veyra/diagnostics/SyntheticSceneGenerator.h"
#include "veyra/engine/EnhancementSettings.h"
#include "veyra/engine/GraphDescription.h"
#include "veyra/gfx/CommandSlotRing.h"
#include "veyra/gfx/D3D12DeviceContext.h"
#include "veyra/pipeline/EnhanceGraph.h"
#include "veyra/pipeline/FrameBatch.h"
#include "veyra/source/MediaFileSource.h"

namespace {

namespace fs = std::filesystem;
using Microsoft::WRL::ComPtr;
using namespace veyra;

std::string wideToUtf8(std::wstring_view w) {
    if (w.empty()) return {};
    const int n = WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), nullptr, 0, nullptr, nullptr);
    if (n <= 0) return {};
    std::string out(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), out.data(), n, nullptr, nullptr);
    return out;
}

std::wstring utf8ToWide(std::string_view s) {
    if (s.empty()) return {};
    const int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), nullptr, 0);
    if (n <= 0) return {};
    std::wstring out(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), out.data(), n);
    return out;
}

std::string jsonEscape(std::string_view s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (const unsigned char c : s) {
        switch (c) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\b': out += "\\b"; break;
        case '\f': out += "\\f"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        default:
            if (c < 0x20) out += std::format("\\u{:04x}", static_cast<unsigned>(c));
            else out.push_back(static_cast<char>(c));
            break;
        }
    }
    return out;
}

std::string formatStatsJson(const diagnostics::DistributionStats& d) {
    return std::format(
        "{{\"samples\":{},\"mean\":{:.4f},\"median\":{:.4f},\"p95\":{:.4f},\"p99\":{:.4f},\"min\":{:.4f},\"max\":{:.4f}}}",
        d.samples, d.mean, d.median, d.p95, d.p99, d.min, d.max);
}

const char* dxgiFormatName(DXGI_FORMAT fmt) {
    switch (fmt) {
    case DXGI_FORMAT_R8G8B8A8_UNORM: return "R8G8B8A8_UNORM";
    case DXGI_FORMAT_R10G10B10A2_UNORM: return "R10G10B10A2_UNORM";
    case DXGI_FORMAT_R16G16B16A16_FLOAT: return "R16G16B16A16_FLOAT";
    case DXGI_FORMAT_B8G8R8A8_UNORM: return "B8G8R8A8_UNORM";
    default: return "OTHER";
    }
}

struct ProcessMemSnapshot {
    uint64_t workingSetBytes = 0;
    uint64_t peakWorkingSetBytes = 0;
    uint64_t privateBytes = 0;
};

ProcessMemSnapshot queryProcessMem() {
    PROCESS_MEMORY_COUNTERS_EX pmc{};
    pmc.cb = sizeof(pmc);
    ProcessMemSnapshot out{};
    if (GetProcessMemoryInfo(GetCurrentProcess(), reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&pmc), sizeof(pmc))) {
        out.workingSetBytes = pmc.WorkingSetSize;
        out.peakWorkingSetBytes = pmc.PeakWorkingSetSize;
        out.privateBytes = pmc.PrivateUsage;
    }
    return out;
}

struct DxgiVramQuery {
    ComPtr<IDXGIAdapter3> adapter3;

    bool bindByLuid(uint64_t luid64) {
        adapter3.Reset();
        ComPtr<IDXGIFactory4> factory4;
        if (FAILED(CreateDXGIFactory2(0, IID_PPV_ARGS(&factory4)))) return false;
        LUID luid{};
        luid.LowPart = static_cast<DWORD>(luid64 & 0xFFFFFFFFull);
        luid.HighPart = static_cast<LONG>((luid64 >> 32) & 0xFFFFFFFFull);
        ComPtr<IDXGIAdapter1> ad1;
        if (FAILED(factory4->EnumAdapterByLuid(luid, IID_PPV_ARGS(&ad1)))) return false;
        return SUCCEEDED(ad1.As(&adapter3));
    }

    void sample(uint64_t& localBudget, uint64_t& localUsage, uint64_t& nonLocalUsage) const {
        localBudget = 0;
        localUsage = 0;
        nonLocalUsage = 0;
        if (!adapter3) return;
        DXGI_QUERY_VIDEO_MEMORY_INFO localInfo{};
        if (SUCCEEDED(adapter3->QueryVideoMemoryInfo(0, DXGI_MEMORY_SEGMENT_GROUP_LOCAL, &localInfo))) {
            localBudget = localInfo.Budget;
            localUsage = localInfo.CurrentUsage;
        }
        DXGI_QUERY_VIDEO_MEMORY_INFO nonLocalInfo{};
        if (SUCCEEDED(adapter3->QueryVideoMemoryInfo(0, DXGI_MEMORY_SEGMENT_GROUP_NON_LOCAL, &nonLocalInfo))) {
            nonLocalUsage = nonLocalInfo.CurrentUsage;
        }
    }
};

struct AutoHandle {
    HANDLE h = nullptr;
    ~AutoHandle() {
        if (h && h != INVALID_HANDLE_VALUE) CloseHandle(h);
    }
};

bool waitForFencePrecise(gfx::D3D12DeviceContext& ctx,
                         ID3D12Fence* fence,
                         uint64_t targetValue,
                         HANDLE eventHandle,
                         uint32_t timeoutMs,
                         uint32_t& outRemovedReason) {
    outRemovedReason = 0;
    if (!fence || targetValue == 0) return true;
    if (pipeline::fenceComplete(fence, targetValue)) return true;

    if (eventHandle) {
        if (SUCCEEDED(fence->SetEventOnCompletion(targetValue, eventHandle))) {
            const auto start = std::chrono::steady_clock::now();
            while (!pipeline::fenceComplete(fence, targetValue)) {
                const DWORD res = WaitForSingleObject(eventHandle, 50);
                if (res == WAIT_OBJECT_0 && pipeline::fenceComplete(fence, targetValue)) {
                    return true;
                }
                if (!ctx.checkDeviceAlive(outRemovedReason)) {
                    return false;
                }
                const auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
                    std::chrono::steady_clock::now() - start).count();
                if (elapsedMs > static_cast<long long>(timeoutMs)) {
                    return false;
                }
            }
            return true;
        }
    }

    // Fallback spin-yield if event registration was refused.
    const auto start = std::chrono::steady_clock::now();
    while (!pipeline::fenceComplete(fence, targetValue)) {
        if (!ctx.checkDeviceAlive(outRemovedReason)) return false;
        const auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - start).count();
        if (elapsedMs > static_cast<long long>(timeoutMs)) return false;
        SwitchToThread();
    }
    return true;
}

struct ReadbackStats {
    bool ok = false;
    uint32_t width = 0;
    uint32_t height = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    std::string sha256;
    double lumaMeanNorm = 0.0;
    double lumaMinNorm = 0.0;
    double lumaMaxNorm = 0.0;
    std::vector<uint8_t> rawBytes;
};

uint16_t halfToFloatBitsApprox(uint16_t h, float& outVal) {
    const uint32_t sign = (static_cast<uint32_t>(h & 0x8000u)) << 16;
    const uint32_t exp = (h >> 10) & 0x1Fu;
    const uint32_t mant = h & 0x03FFu;
    uint32_t bits = 0;
    if (exp == 0) {
        if (mant == 0) {
            bits = sign;
        } else {
            uint32_t m = mant;
            int32_t e = -14;
            while ((m & 0x0400u) == 0) { m <<= 1; --e; }
            m &= 0x03FFu;
            bits = sign | (static_cast<uint32_t>(e + 127) << 23) | (m << 13);
        }
    } else if (exp == 31) {
        bits = sign | 0x7F800000u | (mant << 13);
    } else {
        bits = sign | ((exp + 112u) << 23) | (mant << 13);
    }
    std::memcpy(&outVal, &bits, sizeof(float));
    return h;
}

ReadbackStats readbackOutputTexturePostRun(gfx::D3D12DeviceContext& ctx,
                                           gfx::CommandSlotRing& ring,
                                           ID3D12Resource* tex,
                                           D3D12_RESOURCE_STATES currentState = D3D12_RESOURCE_STATE_COMMON) {
    ReadbackStats out{};
    if (!tex) return out;
    const D3D12_RESOURCE_DESC desc = tex->GetDesc();
    if (desc.Dimension != D3D12_RESOURCE_DIMENSION_TEXTURE2D) return out;

    const uint32_t w = static_cast<uint32_t>(desc.Width);
    const uint32_t h = desc.Height;
    const uint32_t bpp = (desc.Format == DXGI_FORMAT_R16G16B16A16_FLOAT) ? 8u : 4u;
    const uint32_t tightPitch = w * bpp;
    const uint32_t alignedPitch = (tightPitch + 255u) & ~255u;
    const uint64_t readbackSize = static_cast<uint64_t>(alignedPitch) * h;

    D3D12_HEAP_PROPERTIES hp{};
    hp.Type = D3D12_HEAP_TYPE_READBACK;
    D3D12_RESOURCE_DESC rd{};
    rd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    rd.Width = readbackSize;
    rd.Height = 1;
    rd.DepthOrArraySize = 1;
    rd.MipLevels = 1;
    rd.Format = DXGI_FORMAT_UNKNOWN;
    rd.SampleDesc.Count = 1;
    rd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;

    ComPtr<ID3D12Resource> rb;
    if (FAILED(ctx.device()->CreateCommittedResource(
            &hp, D3D12_HEAP_FLAG_NONE, &rd, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&rb)))) {
        return out;
    }

    Status st = Status::Ok;
    uint32_t slot = 0;
    auto* list = ring.acquireNext(slot, st);
    if (!list) return out;

    if (currentState != D3D12_RESOURCE_STATE_COPY_SOURCE) {
        D3D12_RESOURCE_BARRIER b1{};
        b1.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b1.Transition = {tex, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,
                         currentState, D3D12_RESOURCE_STATE_COPY_SOURCE};
        list->ResourceBarrier(1, &b1);
    }

    D3D12_TEXTURE_COPY_LOCATION srcLoc{};
    srcLoc.pResource = tex;
    srcLoc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    srcLoc.SubresourceIndex = 0;

    D3D12_TEXTURE_COPY_LOCATION dstLoc{};
    dstLoc.pResource = rb.Get();
    dstLoc.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    dstLoc.PlacedFootprint.Offset = 0;
    dstLoc.PlacedFootprint.Footprint = {desc.Format, w, h, 1, alignedPitch};

    list->CopyTextureRegion(&dstLoc, 0, 0, 0, &srcLoc, nullptr);

    if (currentState != D3D12_RESOURCE_STATE_COPY_SOURCE) {
        D3D12_RESOURCE_BARRIER b2{};
        b2.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b2.Transition = {tex, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,
                         D3D12_RESOURCE_STATE_COPY_SOURCE, currentState};
        list->ResourceBarrier(1, &b2);
    }

    if (!ring.submitAndSignal(slot) || !ring.drainQueue()) return out;

    void* mapped = nullptr;
    D3D12_RANGE readRange{0, static_cast<SIZE_T>(readbackSize)};
    if (FAILED(rb->Map(0, &readRange, &mapped)) || !mapped) return out;

    out.rawBytes.resize(static_cast<size_t>(tightPitch) * h);
    for (uint32_t y = 0; y < h; ++y) {
        std::memcpy(out.rawBytes.data() + static_cast<size_t>(y) * tightPitch,
                    static_cast<const uint8_t*>(mapped) + static_cast<size_t>(y) * alignedPitch,
                    tightPitch);
    }
    D3D12_RANGE emptyWrite{0, 0};
    rb->Unmap(0, &emptyWrite);

    out.width = w;
    out.height = h;
    out.format = desc.Format;
    out.sha256 = sha256Hex(out.rawBytes.data(), out.rawBytes.size());

    double sumL = 0.0;
    double minL = 1e9;
    double maxL = -1e9;
    const size_t pixels = static_cast<size_t>(w) * h;

    if (desc.Format == DXGI_FORMAT_R10G10B10A2_UNORM) {
        const auto* px = reinterpret_cast<const uint32_t*>(out.rawBytes.data());
        for (size_t i = 0; i < pixels; ++i) {
            const uint32_t p = px[i];
            const double r = static_cast<double>(p & 1023u) / 1023.0;
            const double g = static_cast<double>((p >> 10) & 1023u) / 1023.0;
            const double b = static_cast<double>((p >> 20) & 1023u) / 1023.0;
            const double l = 0.2627 * r + 0.6780 * g + 0.0593 * b;
            sumL += l;
            minL = std::min(minL, l);
            maxL = std::max(maxL, l);
        }
    } else if (desc.Format == DXGI_FORMAT_R16G16B16A16_FLOAT) {
        const auto* px = reinterpret_cast<const uint16_t*>(out.rawBytes.data());
        for (size_t i = 0; i < pixels; ++i) {
            float rf = 0.0f, gf = 0.0f, bf = 0.0f;
            halfToFloatBitsApprox(px[i * 4 + 0], rf);
            halfToFloatBitsApprox(px[i * 4 + 1], gf);
            halfToFloatBitsApprox(px[i * 4 + 2], bf);
            const double l = 0.2126 * std::clamp<double>(rf, 0.0, 100.0) +
                             0.7152 * std::clamp<double>(gf, 0.0, 100.0) +
                             0.0722 * std::clamp<double>(bf, 0.0, 100.0);
            sumL += l;
            minL = std::min(minL, l);
            maxL = std::max(maxL, l);
        }
    } else {
        const bool bgra = (desc.Format == DXGI_FORMAT_B8G8R8A8_UNORM);
        for (size_t i = 0; i < pixels; ++i) {
            const uint8_t c0 = out.rawBytes[i * 4 + 0];
            const uint8_t c1 = out.rawBytes[i * 4 + 1];
            const uint8_t c2 = out.rawBytes[i * 4 + 2];
            const double r = static_cast<double>(bgra ? c2 : c0) / 255.0;
            const double g = static_cast<double>(c1) / 255.0;
            const double b = static_cast<double>(bgra ? c0 : c2) / 255.0;
            const double l = 0.2126 * r + 0.7152 * g + 0.0722 * b;
            sumL += l;
            minL = std::min(minL, l);
            maxL = std::max(maxL, l);
        }
    }

    if (pixels > 0) {
        out.lumaMeanNorm = sumL / static_cast<double>(pixels);
        out.lumaMinNorm = minL;
        out.lumaMaxNorm = maxL;
    }
    out.ok = true;
    return out;
}

double computeNormalizedMad(const ReadbackStats& a, const ReadbackStats& b) {
    if (!a.ok || !b.ok || a.width != b.width || a.height != b.height ||
        a.format != b.format || a.rawBytes.size() != b.rawBytes.size() || a.rawBytes.empty()) {
        return 0.0;
    }
    const size_t pixels = static_cast<size_t>(a.width) * a.height;
    if (a.format == DXGI_FORMAT_R10G10B10A2_UNORM) {
        const auto* pa = reinterpret_cast<const uint32_t*>(a.rawBytes.data());
        const auto* pb = reinterpret_cast<const uint32_t*>(b.rawBytes.data());
        uint64_t diffSum = 0;
        for (size_t i = 0; i < pixels; ++i) {
            const uint32_t va = pa[i], vb = pb[i];
            if (va == vb) continue;
            diffSum += static_cast<uint64_t>(std::abs(int(va & 1023u) - int(vb & 1023u)));
            diffSum += static_cast<uint64_t>(std::abs(int((va >> 10) & 1023u) - int((vb >> 10) & 1023u)));
            diffSum += static_cast<uint64_t>(std::abs(int((va >> 20) & 1023u) - int((vb >> 20) & 1023u)));
        }
        return static_cast<double>(diffSum) / (static_cast<double>(pixels) * 3.0 * 1023.0);
    }
    uint64_t diffSum = 0;
    for (size_t i = 0; i < pixels; ++i) {
        diffSum += static_cast<uint64_t>(std::abs(int(a.rawBytes[i * 4 + 0]) - int(b.rawBytes[i * 4 + 0])));
        diffSum += static_cast<uint64_t>(std::abs(int(a.rawBytes[i * 4 + 1]) - int(b.rawBytes[i * 4 + 1])));
        diffSum += static_cast<uint64_t>(std::abs(int(a.rawBytes[i * 4 + 2]) - int(b.rawBytes[i * 4 + 2])));
    }
    return static_cast<double>(diffSum) / (static_cast<double>(pixels) * 3.0 * 255.0);
}

// Opt-in frame sequence dump (--dump-seq) for offline visual review. Every output frame of the measured
// window, real and generated, in presentation order: tightly packed texels appended to frames.raw and one
// JSON line per frame in frames.jsonl. The readbacks stall the queue between frames, so a run that dumps
// reports no usable throughput. A frame the graph did not produce is listed without data, never invented.
struct SequenceDump {
    std::ofstream raw;
    std::ofstream index;
    uint64_t maxBytes = 0;
    uint64_t bytes = 0;
    uint64_t frames = 0;
    bool failed = false;

    bool open(const fs::path& dir, uint64_t cap) {
        std::error_code ec;
        fs::create_directories(dir, ec);
        raw.open(dir / L"frames.raw", std::ios::binary | std::ios::trunc);
        index.open(dir / L"frames.jsonl", std::ios::binary | std::ios::trunc);
        maxBytes = cap;
        return raw.good() && index.good();
    }

    bool add(gfx::D3D12DeviceContext& ctx, gfx::CommandSlotRing& ring, pipeline::EnhanceGraph& graph,
             const pipeline::BatchFrame& frame, uint32_t sourceIndex) {
        const bool generated = frame.kind == pipeline::FrameKind::Generated;
        const char* kind = generated ? "generated" : frame.kind == pipeline::FrameKind::Real ? "real" : "hold";
        const bool usable = frame.lease && frame.lease->texture &&
            (!generated || frame.validity == pipeline::GenerationValidity::Valid);
        ReadbackStats rb{};
        if (usable) {
            uint32_t removed = 0;
            if (frame.lease->readyFenceObject &&
                !waitForFencePrecise(ctx, frame.lease->readyFenceObject.Get(), frame.lease->readyFence, nullptr, 30000, removed)) {
                std::fprintf(stderr, "[bench] frame dump stopped: output never became ready\n");
                failed = true;
                return false;
            }
            auto* tex = frame.lease->texture.Get();
            rb = readbackOutputTexturePostRun(ctx, ring, tex, graph.diagnosticResourceState(tex));
            if (!rb.ok || bytes + rb.rawBytes.size() > maxBytes) {
                std::fprintf(stderr, "[bench] frame dump stopped: %s\n", rb.ok ? "byte limit reached" : "readback failed");
                failed = true;
                return false;
            }
            raw.write(reinterpret_cast<const char*>(rb.rawBytes.data()), static_cast<std::streamsize>(rb.rawBytes.size()));
        }
        index << "{\"index\":" << frames << ",\"sourceIndex\":" << sourceIndex << ",\"kind\":\"" << kind
              << "\",\"subframe\":" << frame.subframe << ",\"pts100ns\":" << frame.pts100ns
              << ",\"data\":" << (usable ? "true" : "false");
        if (usable) {
            index << ",\"offset\":" << bytes << ",\"bytes\":" << rb.rawBytes.size()
                  << ",\"width\":" << rb.width << ",\"height\":" << rb.height
                  << ",\"format\":\"" << dxgiFormatName(rb.format) << "\",\"sha256\":\"" << rb.sha256 << "\"";
            bytes += rb.rawBytes.size();
        }
        index << "}\n";
        ++frames;
        failed = !raw.good() || !index.good();
        return !failed;
    }
};

bool runExternalProcess(const std::wstring& cmdLine) {
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    std::wstring mutableCmd = cmdLine;
    if (!CreateProcessW(nullptr, mutableCmd.data(), nullptr, nullptr, FALSE,
                        CREATE_NO_WINDOW, nullptr, nullptr, &si, &pi)) {
        std::fwprintf(stderr, L"[corpus] CreateProcessW failed err=%lu cmd=%ls\n",
                      GetLastError(), cmdLine.c_str());
        return false;
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exitCode = 1;
    GetExitCodeProcess(pi.hProcess, &exitCode);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return exitCode == 0;
}

int runGenerateCorpus(int argc, wchar_t** argv) {
    fs::path outDir;
    std::wstring ffmpegExe = L"ffmpeg.exe";
    uint32_t width = 1920;
    uint32_t height = 1080;
    uint32_t frames = 90;
    uint32_t fps = 30;
    int crf = 14;

    for (int i = 2; i < argc; ++i) {
        const std::wstring arg = argv[i];
        if (i == 2 && !arg.starts_with(L"--")) {
            outDir = arg;
        } else if (arg == L"--out-dir" && i + 1 < argc) {
            outDir = argv[++i];
        } else if (arg == L"--ffmpeg" && i + 1 < argc) {
            ffmpegExe = argv[++i];
        } else if (arg == L"--width" && i + 1 < argc) {
            width = static_cast<uint32_t>(std::wcstoul(argv[++i], nullptr, 10));
        } else if (arg == L"--height" && i + 1 < argc) {
            height = static_cast<uint32_t>(std::wcstoul(argv[++i], nullptr, 10));
        } else if (arg == L"--frames" && i + 1 < argc) {
            frames = static_cast<uint32_t>(std::wcstoul(argv[++i], nullptr, 10));
        } else if (arg == L"--fps" && i + 1 < argc) {
            fps = static_cast<uint32_t>(std::wcstoul(argv[++i], nullptr, 10));
        } else if (arg == L"--crf" && i + 1 < argc) {
            crf = static_cast<int>(std::wcstol(argv[++i], nullptr, 10));
        } else {
            std::fwprintf(stderr, L"[corpus] unknown arg: %ls\n", arg.c_str());
            return 2;
        }
    }

    if (outDir.empty() || width < 64 || (width % 2) != 0 || height < 64 || (height % 2) != 0 || frames < 4 || fps == 0) {
        std::fwprintf(stderr, L"usage: veyra_amd_offline_bench --generate-corpus <out-dir> [--ffmpeg path] [--width 1920] [--height 1080] [--frames 90] [--fps 30] [--crf 14]\n");
        return 2;
    }

    fs::create_directories(outDir);

    struct Spec {
        const char* id;
        const wchar_t* filename;
        diagnostics::SyntheticPreset preset;
        bool hdr10;
    };
    const std::array<Spec, 4> specs{{
        {"synth_native_sdr", L"synth_native_1080p30_sdr.mp4", diagnostics::SyntheticPreset::NativeComposite, false},
        {"synth_native_hdr10", L"synth_native_1080p30_hdr10.mp4", diagnostics::SyntheticPreset::NativeComposite, true},
        {"synth_prescaled_sdr", L"synth_prescaled_1080p30_sdr.mp4", diagnostics::SyntheticPreset::Prescaled720WithHud, false},
        {"synth_prescaled_hdr10", L"synth_prescaled_1080p30_hdr10.mp4", diagnostics::SyntheticPreset::Prescaled720WithHud, true},
    }};

    struct GeneratedItem {
        std::string id;
        std::string filename;
        bool hdr10 = false;
        std::string preset;
        uint64_t sizeBytes = 0;
        std::string sha256;
        std::string rawFrame0Sha256;
    };
    std::vector<GeneratedItem> items;

    const unsigned hwThreads = std::clamp(std::thread::hardware_concurrency(), 2u, 8u);

    for (const auto& sp : specs) {
        const fs::path rawPath = outDir / (std::wstring(sp.filename) + L".raw.yuv");
        const fs::path mp4Path = outDir / sp.filename;
        if (fs::exists(mp4Path)) fs::remove(mp4Path);

        std::string frame0Hash;
        {
            std::ofstream rawOut(rawPath, std::ios::binary | std::ios::trunc);
            if (!rawOut) {
                std::fwprintf(stderr, L"[corpus] failed to open %ls\n", rawPath.c_str());
                return 1;
            }
            for (uint32_t baseFrame = 0; baseFrame < frames; baseFrame += hwThreads) {
                const uint32_t batchCount = std::min(hwThreads, frames - baseFrame);
                std::vector<std::vector<uint8_t>> sdrBatch(batchCount);
                std::vector<std::vector<uint16_t>> hdrBatch(batchCount);
                std::vector<std::thread> workers;
                workers.reserve(batchCount);
                for (uint32_t k = 0; k < batchCount; ++k) {
                    const uint32_t fIdx = baseFrame + k;
                    workers.emplace_back([&, k, fIdx]() {
                        if (sp.hdr10) {
                            diagnostics::encodeSyntheticHdr10Yuv420p10le(width, height, fIdx, sp.preset, hdrBatch[k]);
                        } else {
                            diagnostics::encodeSyntheticSdrYuv420p(width, height, fIdx, sp.preset, sdrBatch[k]);
                        }
                    });
                }
                for (auto& th : workers) th.join();

                for (uint32_t k = 0; k < batchCount; ++k) {
                    if (sp.hdr10) {
                        const auto* bytes = reinterpret_cast<const uint8_t*>(hdrBatch[k].data());
                        const size_t byteCount = hdrBatch[k].size() * sizeof(uint16_t);
                        if (baseFrame + k == 0) frame0Hash = sha256Hex(bytes, byteCount);
                        rawOut.write(reinterpret_cast<const char*>(bytes), static_cast<std::streamsize>(byteCount));
                    } else {
                        const auto* bytes = sdrBatch[k].data();
                        const size_t byteCount = sdrBatch[k].size();
                        if (baseFrame + k == 0) frame0Hash = sha256Hex(bytes, byteCount);
                        rawOut.write(reinterpret_cast<const char*>(bytes), static_cast<std::streamsize>(byteCount));
                    }
                }
            }
        }

        std::wstring cmd;
        if (sp.hdr10) {
            cmd = std::format(
                L"\"{}\" -v error -y -f rawvideo -pix_fmt yuv420p10le -s {}x{} -r {} "
                L"-color_range tv -colorspace bt2020nc -color_primaries bt2020 -color_trc smpte2084 "
                L"-i \"{}\" -c:v libx265 -preset fast -crf {} -pix_fmt yuv420p10le -tag:v hvc1 "
                L"-color_range tv -colorspace bt2020nc -color_primaries bt2020 -color_trc smpte2084 "
                L"-x265-params \"log-level=error:frame-threads=1:pools=none:no-info=1:repeat-headers=1:"
                L"keyint={}:min-keyint={}:bframes=2:hdr10=1:hdr10-opt=1:colorprim=bt2020:transfer=smpte2084:"
                L"colormatrix=bt2020nc:range=limited:"
                L"master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):"
                L"max-cll=1000,200\" \"{}\"",
                ffmpegExe, width, height, fps, rawPath.wstring(), crf, fps, fps, mp4Path.wstring());
        } else {
            cmd = std::format(
                L"\"{}\" -v error -y -f rawvideo -pix_fmt yuv420p -s {}x{} -r {} "
                L"-color_range tv -colorspace bt709 -color_primaries bt709 -color_trc bt709 "
                L"-i \"{}\" -c:v libx265 -preset fast -crf {} -pix_fmt yuv420p -tag:v hvc1 "
                L"-color_range tv -colorspace bt709 -color_primaries bt709 -color_trc bt709 "
                L"-x265-params \"log-level=error:frame-threads=1:pools=none:no-info=1:repeat-headers=1:"
                L"keyint={}:min-keyint={}:bframes=2:colorprim=bt709:transfer=bt709:"
                L"colormatrix=bt709:range=limited\" \"{}\"",
                ffmpegExe, width, height, fps, rawPath.wstring(), crf, fps, fps, mp4Path.wstring());
        }

        const bool encoded = runExternalProcess(cmd);
        std::error_code rmEc;
        fs::remove(rawPath, rmEc);
        if (!encoded || !fs::exists(mp4Path)) {
            std::fwprintf(stderr, L"[corpus] ffmpeg encode failed for %ls\n", mp4Path.c_str());
            return 1;
        }

        std::string mp4Sha;
        uint64_t mp4Bytes = 0;
        if (!computeFileSha256(mp4Path.wstring(), mp4Sha, mp4Bytes)) {
            std::fwprintf(stderr, L"[corpus] sha256 failed for %ls\n", mp4Path.c_str());
            return 1;
        }

        items.push_back({
            sp.id,
            wideToUtf8(sp.filename),
            sp.hdr10,
            sp.preset == diagnostics::SyntheticPreset::NativeComposite ? "native_composite" : "prescaled_720_with_native_hud",
            mp4Bytes,
            mp4Sha,
            frame0Hash,
        });
        std::printf("[corpus] generated %s (%llu bytes, sha256=%s)\n",
                    sp.id, static_cast<unsigned long long>(mp4Bytes), mp4Sha.c_str());
    }

    const auto rois = diagnostics::syntheticSceneRois(width, height);
    std::ostringstream js;
    js << "{\n"
       << "  \"schemaVersion\": \"SyntheticBenchCorpus/1\",\n"
       << "  \"width\": " << width << ",\n"
       << "  \"height\": " << height << ",\n"
       << "  \"frames\": " << frames << ",\n"
       << "  \"fps\": " << fps << ",\n"
       << "  \"crf\": " << crf << ",\n"
       << "  \"regimes\": [\n";
    for (size_t i = 0; i < rois.size(); ++i) {
        const auto& r = rois[i];
        js << "    {\"name\": \"" << r.name << "\", \"x\": " << r.x << ", \"y\": " << r.y
           << ", \"width\": " << r.width << ", \"height\": " << r.height << "}"
           << (i + 1 < rois.size() ? "," : "") << "\n";
    }
    js << "  ],\n  \"clips\": [\n";
    for (size_t i = 0; i < items.size(); ++i) {
        const auto& it = items[i];
        js << "    {\n"
           << "      \"id\": \"" << jsonEscape(it.id) << "\",\n"
           << "      \"filename\": \"" << jsonEscape(it.filename) << "\",\n"
           << "      \"transfer\": \"" << (it.hdr10 ? "HDR10_BT2020_PQ_10BIT" : "SDR_BT709_8BIT") << "\",\n"
           << "      \"preset\": \"" << jsonEscape(it.preset) << "\",\n"
           << "      \"sizeBytes\": " << it.sizeBytes << ",\n"
           << "      \"sha256\": \"" << it.sha256 << "\",\n"
           << "      \"rawFrame0Sha256\": \"" << it.rawFrame0Sha256 << "\"\n"
           << "    }" << (i + 1 < items.size() ? "," : "") << "\n";
    }
    js << "  ]\n}\n";

    std::ofstream mf(outDir / L"synthetic-manifest.json", std::ios::binary | std::ios::trunc);
    mf << js.str();
    return 0;
}

struct PreloadedFrame {
    pipeline::FramePacket packet;
    AVFrame* frame = nullptr;
    double decodeMs = 0.0;
};

struct PreloadedClipGuard {
    std::vector<PreloadedFrame> items;
    ~PreloadedClipGuard() {
        for (auto& it : items) {
            if (it.frame) av_frame_free(&it.frame);
        }
    }
};

// Live-settings contract of the opt-in restore stages (M6), measured on the built graph: an edit
// that leaves the set of running stages alone must be applied in place, one that starts or stops a
// stage must be refused so the controller rebuilds. Runs outside every timed window.
int runApplySettingsCheck(pipeline::EnhanceGraph& graph, const engine::EnhancementSettings& built) {
    struct Case { const char* name; engine::EnhancementSettings next; bool inPlace; };
    std::vector<Case> cases;
    const auto add = [&](const char* name, auto&& edit) {
        auto next = built;
        edit(next);
        const bool inPlace = next.contentAwareDescale == built.contentAwareDescale &&
            next.compressionRestoreRuns() == built.compressionRestoreRuns() &&
            next.hdrDetailRestoreRuns() == built.hdrDetailRestoreRuns();
        cases.push_back({name, next, inPlace});
    };
    add("identical", [](engine::EnhancementSettings&) {});
    add("hdr_strength_0.9", [](engine::EnhancementSettings& e) { e.hdrDetailRestoreStrength = 0.9f; });
    add("hdr_strength_0", [](engine::EnhancementSettings& e) { e.hdrDetailRestoreStrength = 0.0f; });
    add("hdr_toggle", [](engine::EnhancementSettings& e) { e.hdrDetailRestore = !e.hdrDetailRestore; });
    add("compression_strength_0.9", [](engine::EnhancementSettings& e) { e.compressionRestoreStrength = 0.9f; });
    add("compression_strength_0", [](engine::EnhancementSettings& e) { e.compressionRestoreStrength = 0.0f; });
    add("compression_toggle", [](engine::EnhancementSettings& e) { e.compressionRestore = !e.compressionRestore; });
    add("descale_toggle", [](engine::EnhancementSettings& e) { e.contentAwareDescale = !e.contentAwareDescale; });
    int mismatches = 0;
    for (const auto& c : cases) {
        const bool accepted = graph.applySettings(c.next);
        const bool match = accepted == c.inPlace;
        mismatches += match ? 0 : 1;
        std::printf("applySettingsCheck case=%s accepted=%d expectedInPlace=%d %s\n",
                    c.name, accepted ? 1 : 0, c.inPlace ? 1 : 0, match ? "ok" : "MISMATCH");
    }
    const bool restored = graph.applySettings(built);
    std::printf("applySettingsCheck case=restore_built accepted=%d expectedInPlace=1 %s\n",
                restored ? 1 : 0, restored ? "ok" : "MISMATCH");
    mismatches += restored ? 0 : 1;
    std::printf("applySettingsCheck mismatches=%d\n", mismatches);
    return mismatches == 0 ? 0 : 7;
}

int runBench(int argc, wchar_t** argv) {
    std::wstring inputPath;
    std::wstring jsonOutPath;
    std::wstring logFilePath;
    std::wstring dumpRealPath;
    std::wstring dumpGenPath;
    std::wstring dumpSeqDir;
    uint64_t dumpMaxBytes = 8ull * 1024ull * 1024ull * 1024ull;
    bool liveGraph = false;
    std::string runLabel = "rx6700xt-m0";
    uint32_t requiredVendor = 0x1002u;
    uint64_t requiredLuid = 0;
    bool d3d12Debug = false;
    bool belowNormalPriority = true;
    bool preloadDecode = false;
    bool hwDecode = false;
    double startSeconds = 0.0;
    uint32_t warmupFrames = 12;
    uint32_t measureFrames = 60;

    bool srRequested = false;
    std::string srMode = "off";
    uint32_t videoSrQuality = engine::kVideoSrFsr;
    engine::FsrSrVersion fsrSrVersion = engine::FsrSrVersion::Fsr31;
    uint32_t fsrSharpness = 0;
    uint32_t nisSharpness = 25;
    pipeline::SrTarget srTarget = pipeline::SrTarget::Uhd4K;
    engine::MotionSource srMotion = engine::MotionSource::OpticalFlow;
    engine::OpticalFlowBackend flowBackend = engine::OpticalFlowBackend::AmdFidelityFx;
    bool amdFlowHalfRes = false;

    bool fgRequested = false;
    std::string fgMode = "off";
    engine::FrameGenerationBackend fgBackend = engine::FrameGenerationBackend::Vfg;
    uint32_t fgMultiplier = 1;
    uint32_t vfgQuality = 1;
    uint32_t vfgFlowRes = 540;
    bool hudLock = false;
    bool subtitleHold = false;
    bool borderGuard = false;
    bool fgAntiFlicker = false;
    engine::HudProtectMode hudProtect = engine::HudProtectMode::Off;

    std::string aaMode = "off";
    engine::AntiAliasSettings aaSettings{};
    bool denoiseEnabled = false;
    float denoiseStrength = 0.35f;
    bool contentAwareDescale = false;
    bool compressionRestore = false;
    float compressionRestoreStrength = 0.5f;
    bool hdrDetailRestore = false;
    float hdrDetailRestoreStrength = 0.5f;
    bool applySettingsCheck = false;

    for (int i = 2; i < argc; ++i) {
        const std::wstring arg = argv[i];
        auto nextW = [&]() -> std::wstring { return (i + 1 < argc) ? std::wstring(argv[++i]) : std::wstring{}; };
        auto nextU = [&]() -> std::string { return wideToUtf8(nextW()); };

        if (arg == L"--input") inputPath = nextW();
        else if (arg == L"--json-out") jsonOutPath = nextW();
        else if (arg == L"--log-file") logFilePath = nextW();
        else if (arg == L"--dump-real") dumpRealPath = nextW();
        else if (arg == L"--dump-gen") dumpGenPath = nextW();
        else if (arg == L"--dump-seq") dumpSeqDir = nextW();
        else if (arg == L"--dump-max-bytes") dumpMaxBytes = std::wcstoull(nextW().c_str(), nullptr, 10);
        else if (arg == L"--live-graph") liveGraph = true;
        else if (arg == L"--label") runLabel = nextU();
        else if (arg == L"--vendor") requiredVendor = static_cast<uint32_t>(std::wcstoul(nextW().c_str(), nullptr, 0));
        else if (arg == L"--any-vendor") requiredVendor = 0;
        else if (arg == L"--adapter-luid") requiredLuid = std::wcstoull(nextW().c_str(), nullptr, 0);
        else if (arg == L"--d3d12-debug") d3d12Debug = true;
        else if (arg == L"--normal-priority") belowNormalPriority = false;
        else if (arg == L"--below-normal") belowNormalPriority = true;
        else if (arg == L"--preload") preloadDecode = true;
        else if (arg == L"--hw-decode") hwDecode = true;
        else if (arg == L"--start-seconds") startSeconds = std::wcstod(nextW().c_str(), nullptr);
        else if (arg == L"--warmup-frames") warmupFrames = static_cast<uint32_t>(std::wcstoul(nextW().c_str(), nullptr, 10));
        else if (arg == L"--measure-frames") measureFrames = static_cast<uint32_t>(std::wcstoul(nextW().c_str(), nullptr, 10));
        else if (arg == L"--sr") {
            srMode = nextU();
            if (srMode == "off") {
                srRequested = false;
            } else if (srMode == "fsr31") {
                srRequested = true;
                videoSrQuality = engine::kVideoSrFsr;
                fsrSrVersion = engine::FsrSrVersion::Fsr31;
            } else if (srMode == "fsr-auto") {
                srRequested = true;
                videoSrQuality = engine::kVideoSrFsr;
                fsrSrVersion = engine::FsrSrVersion::Auto;
            } else if (srMode == "fsr4") {
                srRequested = true;
                videoSrQuality = engine::kVideoSrFsr;
                fsrSrVersion = engine::FsrSrVersion::Fsr4;
            } else if (srMode == "xess") {
                srRequested = true;
                videoSrQuality = engine::kVideoSrXess;
            } else if (srMode == "amf10") {
                srRequested = true;
                videoSrQuality = engine::kVideoSrAmf10;
            } else if (srMode == "nis") {
                srRequested = true;
                videoSrQuality = engine::kVideoSrNis;
            } else {
                std::fwprintf(stderr, L"unknown --sr mode: %hs\n", srMode.c_str());
                return 2;
            }
        } else if (arg == L"--sr-target") {
            const auto t = nextU();
            if (t == "1440p" || t == "qhd") srTarget = pipeline::SrTarget::Qhd;
            else if (t == "4k" || t == "uhd") srTarget = pipeline::SrTarget::Uhd4K;
            else if (t == "8k") srTarget = pipeline::SrTarget::Uhd8K;
            else {
                std::fwprintf(stderr, L"unknown --sr-target: %hs\n", t.c_str());
                return 2;
            }
        } else if (arg == L"--fsr-sharpness") {
            fsrSharpness = std::min(100u, static_cast<uint32_t>(std::wcstoul(nextW().c_str(), nullptr, 10)));
        } else if (arg == L"--nis-sharpness") {
            nisSharpness = std::min(100u, static_cast<uint32_t>(std::wcstoul(nextW().c_str(), nullptr, 10)));
        } else if (arg == L"--sr-motion") {
            const auto m = nextU();
            if (m == "flow") srMotion = engine::MotionSource::OpticalFlow;
            else if (m == "zero") srMotion = engine::MotionSource::Zero;
            else {
                std::fwprintf(stderr, L"unknown --sr-motion: %hs\n", m.c_str());
                return 2;
            }
        } else if (arg == L"--flow-backend") {
            const auto fb = nextU();
            if (fb == "ffx") flowBackend = engine::OpticalFlowBackend::AmdFidelityFx;
            else if (fb == "gpudis") flowBackend = engine::OpticalFlowBackend::GpuDis;
            else {
                std::fwprintf(stderr, L"unknown --flow-backend: %hs\n", fb.c_str());
                return 2;
            }
        } else if (arg == L"--amd-flow-half") {
            amdFlowHalfRes = true;
        } else if (arg == L"--fg") {
            fgMode = nextU();
            if (fgMode == "off") {
                fgRequested = false;
                fgMultiplier = 1;
            } else if (fgMode == "vfg-med") {
                fgRequested = true;
                fgBackend = engine::FrameGenerationBackend::Vfg;
                vfgQuality = 1;
                if (fgMultiplier < 2) fgMultiplier = 2;
            } else if (fgMode == "vfg-high") {
                fgRequested = true;
                fgBackend = engine::FrameGenerationBackend::Vfg;
                vfgQuality = 2;
                if (fgMultiplier < 2) fgMultiplier = 2;
            } else if (fgMode == "fsr31") {
                fgRequested = true;
                fgBackend = engine::FrameGenerationBackend::Fsr;
                fgMultiplier = 2;
            } else if (fgMode == "amf-frc") {
                fgRequested = true;
                fgBackend = engine::FrameGenerationBackend::AmdFrc;
                fgMultiplier = 2;
            } else {
                std::fwprintf(stderr, L"unknown --fg mode: %hs\n", fgMode.c_str());
                return 2;
            }
        } else if (arg == L"--fg-mult") {
            fgMultiplier = static_cast<uint32_t>(std::wcstoul(nextW().c_str(), nullptr, 10));
        } else if (arg == L"--vfg-flow") {
            vfgFlowRes = static_cast<uint32_t>(std::wcstoul(nextW().c_str(), nullptr, 10));
        } else if (arg == L"--hud-lock") {
            hudLock = true;
        } else if (arg == L"--hud-center") {
            hudProtect = engine::HudProtectMode::Center;
        } else if (arg == L"--subtitle-hold") {
            subtitleHold = true;
        } else if (arg == L"--border-guard") {
            borderGuard = true;
        } else if (arg == L"--fg-antiflicker") {
            fgAntiFlicker = true;
        } else if (arg == L"--aa") {
            aaMode = nextU();
            if (aaMode == "off") {
                aaSettings.enabled = false;
            } else if (aaMode == "fxaa") {
                aaSettings.enabled = true;
                aaSettings.method = engine::AntiAliasMethod::Fxaa;
            } else if (aaMode == "smaa-med") {
                aaSettings.enabled = true;
                aaSettings.method = engine::AntiAliasMethod::Smaa;
                aaSettings.quality = 1;
            } else if (aaMode == "smaa-high") {
                aaSettings.enabled = true;
                aaSettings.method = engine::AntiAliasMethod::Smaa;
                aaSettings.quality = 2;
            } else if (aaMode == "mlaa") {
                aaSettings.enabled = true;
                aaSettings.method = engine::AntiAliasMethod::Mlaa;
            } else {
                std::fwprintf(stderr, L"unknown --aa: %hs\n", aaMode.c_str());
                return 2;
            }
        } else if (arg == L"--denoise") {
            denoiseEnabled = true;
            denoiseStrength = static_cast<float>(std::wcstod(nextW().c_str(), nullptr));
        } else if (arg == L"--content-aware-descale") {
            contentAwareDescale = true;
        } else if (arg == L"--compression-restore") {
            compressionRestore = true;
        } else if (arg == L"--compression-restore-strength") {
            compressionRestore = true;
            compressionRestoreStrength = static_cast<float>(std::wcstod(nextW().c_str(), nullptr));
        } else if (arg == L"--apply-settings-check") {
            applySettingsCheck = true;
        } else if (arg == L"--hdr-detail-restore") {
            hdrDetailRestore = true;
        } else if (arg == L"--hdr-detail-restore-strength") {
            hdrDetailRestore = true;
            hdrDetailRestoreStrength = static_cast<float>(std::wcstod(nextW().c_str(), nullptr));
        } else {
            std::fwprintf(stderr, L"unknown argument: %ls\n", arg.c_str());
            return 2;
        }
    }

    if (inputPath.empty() || measureFrames == 0) {
        std::fwprintf(stderr, L"usage: veyra_amd_offline_bench --bench --input <video> [--json-out <file>] [--warmup-frames 12] [--measure-frames 60] [--sr off|fsr31|fsr-auto|fsr4|xess|amf10|nis] [--dump-real <raw>] [--dump-seq <dir>] [--dump-max-bytes n] [--live-graph] [--fg off|vfg-med|vfg-high|fsr31|amf-frc] [--fg-mult 2|3]\n");
        return 2;
    }

    if (belowNormalPriority) {
        SetPriorityClass(GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS);
    }
    if (!logFilePath.empty()) {
        (void)Logger::instance().openFile(logFilePath);
    }

    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    struct ComUninit { ~ComUninit() { CoUninitialize(); } } comGuard;

    std::string inputSha256;
    uint64_t inputSizeBytes = 0;
    (void)computeFileSha256(inputPath, inputSha256, inputSizeBytes);

    gfx::D3D12DeviceContext ctx;
    gfx::CommandSlotRing ring;
    source::MediaFileSource source;
    AutoHandle fenceWaitEvent{CreateEventW(nullptr, FALSE, FALSE, nullptr)};

    Status st = Status::Ok;
    gfx::DeviceContextDesc dd{};
    dd.enableDebugLayer = d3d12Debug;
    dd.commandSlotCount = 8;
    dd.requiredVendorId = requiredVendor;
    dd.requiredLuid = requiredLuid;

    if (!ctx.initialize(dd, st) ||
        !ring.initialize(ctx.device(), ctx.directQueue(), ctx.fence(), ctx.fenceEvent(), 8, st)) {
        std::fwprintf(stderr, L"[bench] D3D12 device/ring init failed status=%hs\n", statusString(st));
        return 3;
    }

    DxgiVramQuery vramQuery;
    (void)vramQuery.bindByLuid(ctx.adapter().luid);

    diagnostics::VramTelemetry vram{};
    vram.dedicatedAdapterBytes = ctx.adapter().dedicatedVideoMemoryBytes;
    vramQuery.sample(vram.localBudgetBytes, vram.localBaselineBytes, vram.nonLocalBaselineBytes);
    vram.localPeakBytes = vram.localBaselineBytes;
    vram.nonLocalPeakBytes = vram.nonLocalBaselineBytes;

    source::SourceOpenDesc od{};
    od.path = inputPath;
    od.preferHardwareDecode = hwDecode;
    if (!source.open(od)) {
        std::fwprintf(stderr, L"[bench] source open failed: %ls\n", source.errorMessage().c_str());
        ring.shutdown();
        ctx.shutdown();
        return 4;
    }

    if (startSeconds > 0.0) {
        const auto target = pipeline::Rational{static_cast<int64_t>(std::llround(startSeconds * 1000000.0)), 1000000};
        if (!source.seek(target)) {
            std::fwprintf(stderr, L"[bench] source seek failed to %.3fs\n", startSeconds);
            source.close();
            ring.shutdown();
            ctx.shutdown();
            return 4;
        }
    }

    pipeline::FramePacket firstPacket{};
    const AVFrame* firstFrame = nullptr;
    auto tFirstDecode0 = std::chrono::steady_clock::now();
    bool firstReady = false;
    while (!firstReady) {
        const auto rs = source.read(firstPacket, &firstFrame);
        if (rs != source::SourceReadStatus::Frame || !firstFrame) {
            std::fwprintf(stderr, L"[bench] failed reading initial frame\n");
            source.close();
            ring.shutdown();
            ctx.shutdown();
            return 4;
        }
        const double pts = firstPacket.pts.toDouble();
        firstReady = (startSeconds <= 0.0 || firstPacket.pts.isUnknown() || !std::isfinite(pts) || pts >= startSeconds);
    }
    const double firstDecodeMs = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - tFirstDecode0).count();

    const auto info = source.info();
    const int rateNum = info.nominalRateNum > 0 ? info.nominalRateNum : 30;
    const int rateDen = info.nominalRateDen > 0 ? info.nominalRateDen : 1;
    const double sourceFpsNominal = static_cast<double>(rateNum) / static_cast<double>(rateDen);
    const double sourceIntervalSec = static_cast<double>(rateDen) / static_cast<double>(rateNum);

    engine::EnhancementSettings settings{};
    settings.sr = srRequested;
    settings.videoSrQuality = videoSrQuality;
    settings.fsrSrVersion = fsrSrVersion;
    settings.fsrSrSharpness = fsrSharpness;
    settings.nisSharpness = nisSharpness;
    settings.srTarget = srTarget;
    settings.srMotion = srMotion;
    settings.opticalFlowBackend = flowBackend;
    settings.amdFlowHalfResolution = amdFlowHalfRes;
    settings.frameGenerationBackend = fgBackend;
    settings.multiplier = fgRequested ? fgMultiplier : 1u;
    settings.vfgPerfOptimized = true;
    settings.vfgQuality = vfgQuality;
    if (vfgQuality == 2) settings.vfgHighFlowResolution = vfgFlowRes;
    else settings.vfgFlowResolution = vfgFlowRes;
    settings.hudLock = hudLock;
    settings.hudProtect = hudProtect;
    settings.subtitleHold = subtitleHold;
    settings.fgBorderGuard = borderGuard;
    settings.fgAntiFlicker = fgAntiFlicker;
    settings.antiAlias = aaSettings;
    settings.videoDenoiseEnabled = denoiseEnabled;
    settings.videoDenoise.luma = std::clamp(denoiseStrength, 0.0f, 1.0f);
    settings.videoDenoise.chroma = std::clamp(denoiseStrength * 1.5f, 0.0f, 1.0f);
    settings.contentAwareDescale = contentAwareDescale;
    settings.compressionRestore = compressionRestore;
    settings.compressionRestoreStrength = std::clamp(compressionRestoreStrength, 0.0f, 1.0f);
    settings.hdrDetailRestore = hdrDetailRestore;
    settings.hdrDetailRestoreStrength = std::clamp(hdrDetailRestoreStrength, 0.0f, 1.0f);
    settings.hdrOutputMode = engine::HdrOutputMode::Hdr10;

    engine::StageRequest stages{};
    stages.nr = false;
    stages.sr = srRequested;
    stages.fg = fgRequested;
    stages.fgMultiplier = fgRequested ? fgMultiplier : 1u;
    stages.width = info.width;
    stages.height = info.height;
    // Content-aware descale exists only on the live-preview graph. --live-graph puts every run of a
    // comparison there, so an on/off pair differs in the stage alone.
    stages.exportJob = !contentAwareDescale && !liveGraph;
    stages.nvidiaAdapter = ctx.adapter().isNvidia;
    stages.amdAdapter = (ctx.adapter().vendorId == 0x1002u);
    stages.amdNr = false;

    pipeline::EnhanceGraphDesc gd{};
    gd.hdrInput = info.color.isHdrPath();
    gd.hdrOutput = gd.hdrInput;
    gd.captureBitDepth = (info.color.pixelFormat == pipeline::SourcePixelFormat::P010) ? 10u
                       : (info.color.pixelFormat == pipeline::SourcePixelFormat::P016) ? 16u : 8u;
    (void)engine::describeStages(stages, settings, gd);
    if (!stages.nvidiaAdapter && gd.opticalFlowBackend == engine::OpticalFlowBackend::Nvidia) {
        gd.opticalFlowBackend = flowBackend;
    }
    gd.runtimeAbsPath = runtime::localRuntimeDirectory().wstring();

    if (!gd.fixedExecutionPlanError.empty()) {
        std::fprintf(stderr, "[bench] stage plan rejected: %s\n", gd.fixedExecutionPlanError.c_str());
        source.close();
        ring.shutdown();
        ctx.shutdown();
        return 5;
    }
    if (srRequested && !gd.enableSr) {
        std::fprintf(stderr, "[bench] requested SR mode '%s' refused by stage contract for %ux%u -> target\n",
                     srMode.c_str(), info.width, info.height);
        source.close();
        ring.shutdown();
        ctx.shutdown();
        return 5;
    }
    if (fgRequested && !gd.enableFg) {
        std::fprintf(stderr, "[bench] requested FG mode '%s' (%uX) refused by stage contract\n",
                     fgMode.c_str(), fgMultiplier);
        source.close();
        ring.shutdown();
        ctx.shutdown();
        return 5;
    }

    SequenceDump sequence;
    if (!dumpSeqDir.empty() && !sequence.open(fs::path(dumpSeqDir), dumpMaxBytes)) {
        std::fwprintf(stderr, L"[bench] cannot write frame dump to %ls\n", dumpSeqDir.c_str());
        source.close();
        ring.shutdown();
        ctx.shutdown();
        return 2;
    }

    pipeline::EnhanceGraph graph(ctx, ring);
    std::atomic<bool> cancel{false};
    const auto tInit0 = std::chrono::steady_clock::now();
    if (!graph.initialize(gd, &cancel) || !graph.createViews()) {
        std::fprintf(stderr, "[bench] EnhanceGraph initialize/createViews failed (failedBackend=%u)\n",
                     static_cast<unsigned>(graph.failedBackend()));
        graph.shutdown();
        source.close();
        ring.shutdown();
        ctx.shutdown();
        return 6;
    }
    const double graphInitMs = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - tInit0).count();
    graph.recordGpuTimings();

    if (applySettingsCheck) {
        const int checkResult = runApplySettingsCheck(graph, settings);
        graph.shutdown();
        source.close();
        ring.shutdown();
        ctx.shutdown();
        return checkResult;
    }

    {
        uint64_t b = 0, uLocal = 0, uNonLocal = 0;
        vramQuery.sample(b, uLocal, uNonLocal);
        vram.localBudgetBytes = b;
        vram.localPostInitBytes = uLocal;
        vram.localPeakBytes = std::max(vram.localPeakBytes, uLocal);
        vram.nonLocalPeakBytes = std::max(vram.nonLocalPeakBytes, uNonLocal);
    }

    const uint32_t totalNeededFrames = warmupFrames + measureFrames;
    PreloadedClipGuard preloaded;
    if (preloadDecode) {
        const uint32_t capped = std::min(totalNeededFrames, 240u);
        preloaded.items.reserve(capped);
        AVFrame* c0 = av_frame_clone(firstFrame);
        if (!c0) {
            graph.shutdown(); source.close(); ring.shutdown(); ctx.shutdown();
            return 4;
        }
        preloaded.items.push_back({firstPacket, c0, firstDecodeMs});
        while (preloaded.items.size() < capped) {
            pipeline::FramePacket pkt{};
            const AVFrame* raw = nullptr;
            const auto td0 = std::chrono::steady_clock::now();
            const auto rs = source.read(pkt, &raw);
            const double dMs = std::chrono::duration<double, std::milli>(
                std::chrono::steady_clock::now() - td0).count();
            if (rs == source::SourceReadStatus::Eos) break;
            if (rs != source::SourceReadStatus::Frame || !raw) break;
            AVFrame* cloned = av_frame_clone(raw);
            if (!cloned) break;
            preloaded.items.push_back({pkt, cloned, dMs});
        }
    }

    uint64_t warmupRealCount = 0;
    uint64_t warmupGenCount = 0;
    uint64_t timedRealCount = 0;
    uint64_t timedGenCount = 0;
    uint64_t timedHoldCount = 0;
    uint64_t timedFgInvalidCount = 0;
    uint64_t processErrorCount = 0;
    uint32_t deviceRemovedReason = 0;

    std::vector<double> decodeSamplesMs;
    std::vector<double> submitSamplesMs;
    std::vector<double> gpuWaitSamplesMs;
    std::vector<double> turnaroundSamplesMs;
    std::vector<double> fgPairTurnaroundSamplesMs;
    std::vector<uint64_t> steadyVramSamples;

    std::vector<double> gpuGraphSpanSamples;
    std::vector<double> gpuColorSamples;
    std::vector<double> gpuSrSamples;
    std::vector<double> gpuFlowSamples;
    std::vector<double> gpuNrSamples;
    std::vector<double> gpuResidualSamples;
    std::vector<double> gpuFgBatchSamples;
    std::array<std::vector<double>, 7> gpuFgSubSamples;
    std::vector<double> gpuDenoiseSamples;
    std::vector<double> gpuAaSamples;
    std::vector<double> gpuHudSamples;
    std::vector<double> gpuBorderSamples;
    std::vector<double> gpuAntiFlickerSamples;

    decodeSamplesMs.reserve(measureFrames);
    submitSamplesMs.reserve(measureFrames);
    gpuWaitSamplesMs.reserve(measureFrames);
    turnaroundSamplesMs.reserve(measureFrames);
    steadyVramSamples.reserve(measureFrames);
    gpuGraphSpanSamples.reserve(measureFrames);

    std::shared_ptr<pipeline::FrameLease> verifyRealLease;
    std::shared_ptr<pipeline::FrameLease> verifyGenLease;

    std::chrono::steady_clock::time_point timedWallStart{};
    std::chrono::steady_clock::time_point timedWallEnd{};
    bool timedStarted = false;

    double lastPtsSec = 0.0;
    double originSec = 0.0;

    for (uint32_t idx = 0; idx < totalNeededFrames; ++idx) {
        const bool isTimed = (idx >= warmupFrames);
        if (isTimed && !timedStarted) {
            // Ensure warmup GPU work is 100% drained before starting timed clock.
            ring.drainQueue();
            (void)graph.takeGpuTimings();
            timedWallStart = std::chrono::steady_clock::now();
            timedStarted = true;
        }

        pipeline::FramePacket packet{};
        const AVFrame* frame = nullptr;
        double decodeCpuMs = 0.0;

        if (preloadDecode) {
            if (idx >= preloaded.items.size()) break;
            packet = preloaded.items[idx].packet;
            frame = preloaded.items[idx].frame;
            decodeCpuMs = 0.0; // Preloaded prior to timed region
        } else if (idx == 0) {
            packet = firstPacket;
            frame = firstFrame;
            decodeCpuMs = firstDecodeMs;
        } else {
            const auto td0 = std::chrono::steady_clock::now();
            const auto rs = source.read(packet, &frame);
            decodeCpuMs = std::chrono::duration<double, std::milli>(
                std::chrono::steady_clock::now() - td0).count();
            if (rs == source::SourceReadStatus::Eos) break;
            if (rs != source::SourceReadStatus::Frame || !frame) {
                ++processErrorCount;
                break;
            }
        }

        double rawPtsSec = packet.pts.toDouble();
        if (idx == 0) {
            originSec = (!packet.pts.isUnknown() && std::isfinite(rawPtsSec)) ? rawPtsSec : 0.0;
        }
        double ptsSec = (!packet.pts.isUnknown() && std::isfinite(rawPtsSec - originSec))
            ? (rawPtsSec - originSec)
            : (idx == 0 ? 0.0 : lastPtsSec + sourceIntervalSec);
        if (idx > 0 && ptsSec <= lastPtsSec) {
            ptsSec = lastPtsSec + sourceIntervalSec;
        }
        lastPtsSec = ptsSec;

        const bool resetHistory = (idx == 0) || pipeline::breaksHistory(packet.flags);
        pipeline::EnhanceGraph::FrameOutputs out{};

        const auto tSub0 = std::chrono::steady_clock::now();
        const bool okProc = graph.process(frame, (ptsSec + originSec) * 1000.0, resetHistory, out,
                                          packet.sequence ? packet.sequence : (idx + 1),
                                          &packet.colorInfo, &packet.hardwareSurface, false);
        const auto tSub1 = std::chrono::steady_clock::now();
        const double submitCpuMs = std::chrono::duration<double, std::milli>(tSub1 - tSub0).count();

        if (!okProc) {
            ++processErrorCount;
            (void)ctx.checkDeviceAlive(deviceRemovedReason);
            break;
        }

        bool fencesOk = true;
        if (out.videoFenceObject && out.videoFenceValue) {
            fencesOk = waitForFencePrecise(ctx, out.videoFenceObject.Get(), out.videoFenceValue,
                                           fenceWaitEvent.h, 30000, deviceRemovedReason);
        }
        if (fencesOk && out.genFenceObject && out.genFenceValue) {
            fencesOk = waitForFencePrecise(ctx, out.genFenceObject.Get(), out.genFenceValue,
                                           fenceWaitEvent.h, 30000, deviceRemovedReason);
        }
        if (!fencesOk || !graph.resolveGeneration(out)) {
            ++processErrorCount;
            if (deviceRemovedReason == 0) (void)ctx.checkDeviceAlive(deviceRemovedReason);
            break;
        }
        const auto tGpuDone = std::chrono::steady_clock::now();
        const double gpuWaitMs = std::chrono::duration<double, std::milli>(tGpuDone - tSub1).count();
        const double turnaroundMs = decodeCpuMs + submitCpuMs + gpuWaitMs;

        uint32_t pairValidGen = 0;
        uint32_t pairInvalidGen = 0;
        std::shared_ptr<pipeline::FrameLease> curRealLease;
        std::shared_ptr<pipeline::FrameLease> curGenLease;

        for (uint32_t k = 0; k < out.batch.count; ++k) {
            auto& bf = out.batch.frames[k];
            if (bf.kind == pipeline::FrameKind::Real) {
                curRealLease = bf.lease;
            } else if (bf.kind == pipeline::FrameKind::Generated) {
                if (bf.validity == pipeline::GenerationValidity::Valid) {
                    ++pairValidGen;
                    if (!curGenLease) curGenLease = bf.lease;
                } else {
                    ++pairInvalidGen;
                }
            }
            if (isTimed && !dumpSeqDir.empty() && !sequence.failed) {
                (void)sequence.add(ctx, ring, graph, bf, idx - warmupFrames);
            }
            if (bf.lease) bf.lease->consumerFence = ring.lastSignaledValue();
        }
        if (sequence.failed) {
            ++processErrorCount;
            break;
        }

        uint64_t b = 0, uLocal = 0, uNonLocal = 0;
        vramQuery.sample(b, uLocal, uNonLocal);
        vram.localPeakBytes = std::max(vram.localPeakBytes, uLocal);
        vram.nonLocalPeakBytes = std::max(vram.nonLocalPeakBytes, uNonLocal);
        const auto pmem = queryProcessMem();
        vram.processWorkingSetPeakBytes = std::max(vram.processWorkingSetPeakBytes, pmem.peakWorkingSetBytes);
        vram.processPrivateBytesPeak = std::max(vram.processPrivateBytesPeak, pmem.privateBytes);

        auto completedGpu = graph.takeGpuTimings();

        if (!isTimed) {
            ++warmupRealCount;
            warmupGenCount += pairValidGen;
        } else {
            ++timedRealCount;
            timedGenCount += pairValidGen;
            timedFgInvalidCount += pairInvalidGen;
            if (fgRequested && fgMultiplier > 1) {
                const uint32_t expectedPairGen = fgMultiplier - 1;
                if (pairValidGen < expectedPairGen) {
                    timedHoldCount += (expectedPairGen - pairValidGen);
                }
                fgPairTurnaroundSamplesMs.push_back(turnaroundMs);
            }

            decodeSamplesMs.push_back(decodeCpuMs);
            submitSamplesMs.push_back(submitCpuMs);
            gpuWaitSamplesMs.push_back(gpuWaitMs);
            turnaroundSamplesMs.push_back(turnaroundMs);
            steadyVramSamples.push_back(uLocal);

            for (const auto& gt : completedGpu) {
                if (const auto span = diagnostics::graphExecutionSpanMs(gt)) {
                    gpuGraphSpanSamples.push_back(*span);
                }
                auto addStage = [&](diagnostics::GpuStage stg, std::vector<double>& dst) {
                    const auto& s = gt.gpu[static_cast<size_t>(stg)];
                    if (s.state == diagnostics::SampleState::Measured && s.milliseconds) {
                        dst.push_back(*s.milliseconds);
                    }
                };
                addStage(diagnostics::GpuStage::Color, gpuColorSamples);
                addStage(diagnostics::GpuStage::Sr, gpuSrSamples);
                addStage(diagnostics::GpuStage::Flow, gpuFlowSamples);
                addStage(diagnostics::GpuStage::Nr, gpuNrSamples);
                addStage(diagnostics::GpuStage::Residual, gpuResidualSamples);
                addStage(diagnostics::GpuStage::FgBatch, gpuFgBatchSamples);
                for (unsigned sf = 0; sf < 7; ++sf) {
                    addStage(diagnostics::GpuStage(unsigned(diagnostics::GpuStage::Fg1) + sf),
                             gpuFgSubSamples[sf]);
                }
                addStage(diagnostics::GpuStage::VideoDenoise, gpuDenoiseSamples);
                addStage(diagnostics::GpuStage::AaNode0, gpuAaSamples);

                double hudSum = 0.0;
                bool hasHud = false;
                for (const auto hStage : {diagnostics::GpuStage::HudMask, diagnostics::GpuStage::HudRepair,
                                          diagnostics::GpuStage::HudMotion, diagnostics::GpuStage::HudCompose1,
                                          diagnostics::GpuStage::HudCompose2, diagnostics::GpuStage::HudCompose3}) {
                    const auto& s = gt.gpu[static_cast<size_t>(hStage)];
                    if (s.state == diagnostics::SampleState::Measured && s.milliseconds) {
                        hudSum += *s.milliseconds;
                        hasHud = true;
                    }
                }
                if (hasHud) gpuHudSamples.push_back(hudSum);

                double bgSum = 0.0;
                bool hasBg = false;
                for (unsigned sf = 0; sf < 7; ++sf) {
                    const auto& s = gt.gpu[unsigned(diagnostics::GpuStage::BorderGuard1) + sf];
                    if (s.state == diagnostics::SampleState::Measured && s.milliseconds) {
                        bgSum += *s.milliseconds;
                        hasBg = true;
                    }
                }
                if (hasBg) gpuBorderSamples.push_back(bgSum);
                addStage(diagnostics::GpuStage::FgAntiFlicker, gpuAntiFlickerSamples);
            }

            // Retain leases ONLY on the final timed frame so post-run verification
            // reads back real GPU output strictly outside the timed measurement window.
            if (idx + 1 == totalNeededFrames) {
                verifyRealLease = curRealLease;
                verifyGenLease = curGenLease;
            }
        }
    }

    if (timedStarted) {
        ring.drainQueue();
        timedWallEnd = std::chrono::steady_clock::now();
    }

    // Drain any final timestamp slot after queue idle.
    for (const auto& gt : graph.takeGpuTimings()) {
        if (timedStarted) {
            if (const auto span = diagnostics::graphExecutionSpanMs(gt)) {
                gpuGraphSpanSamples.push_back(*span);
            }
        }
    }

    const double timedWallSec = timedStarted
        ? std::chrono::duration<double>(timedWallEnd - timedWallStart).count()
        : 0.0;

    // Post-run output verification (strictly outside timed window).
    diagnostics::WorkVerification work{};
    const auto gm = graph.metrics();
    work.srEvaluations = gm.srEvaluateCount;
    work.flowExecutions = gm.amdOfExecuteCount + gm.gpuDisExecuteCount + gm.nvofExecuteCount;
    work.nrEvaluations = gm.nrEvaluateCount;
    work.fgCandidates = gm.fgSubmittedCandidates;
    work.fgValidFrames = warmupGenCount + timedGenCount;
    work.fgInvalidFrames = timedFgInvalidCount;
    work.fgDisabledFrames = gm.fgDisabledFrames + gm.fgProviderDisabled;
    work.processErrors = processErrorCount;
    work.deviceRemovedReason = deviceRemovedReason;
    work.outputWidth = graph.workWidth();
    work.outputHeight = graph.workHeight();
    work.outputFormat = dxgiFormatName(graph.outputFormat());

    ID3D12Resource* realTexToVerify = (verifyRealLease && verifyRealLease->texture)
        ? verifyRealLease->texture.Get()
        : graph.videoFrameResource(0);
    const auto realRb = readbackOutputTexturePostRun(
        ctx, ring, realTexToVerify, graph.diagnosticResourceState(realTexToVerify));
    if (realRb.ok) {
        work.verified = true;
        work.outputWidth = realRb.width;
        work.outputHeight = realRb.height;
        work.outputFormat = dxgiFormatName(realRb.format);
        work.realFrameSha256 = realRb.sha256;
        work.realLumaMeanNorm = realRb.lumaMeanNorm;
        work.realLumaMinNorm = realRb.lumaMinNorm;
        work.realLumaMaxNorm = realRb.lumaMaxNorm;

        if (!dumpRealPath.empty()) {
            // Post-run only (outside the timed window): raw tightly packed texels for offline quality scoring.
            std::ofstream rawOut{std::filesystem::path(dumpRealPath), std::ios::binary | std::ios::trunc};
            rawOut.write(reinterpret_cast<const char*>(realRb.rawBytes.data()),
                         static_cast<std::streamsize>(realRb.rawBytes.size()));
            const bool dumped = rawOut.good();
            rawOut.close();
            std::ofstream metaOut{std::filesystem::path(dumpRealPath + L".meta.json"), std::ios::trunc};
            metaOut << "{\"width\":" << realRb.width << ",\"height\":" << realRb.height
                    << ",\"format\":\"" << dxgiFormatName(realRb.format) << "\",\"bytes\":"
                    << realRb.rawBytes.size() << ",\"sha256\":\"" << realRb.sha256 << "\"}\n";
            if (!dumped) std::fprintf(stderr, "[bench] --dump-real write failed\n");
        }

        if (verifyGenLease && verifyGenLease->texture) {
            auto* gTex = verifyGenLease->texture.Get();
            const auto genRb = readbackOutputTexturePostRun(
                ctx, ring, gTex, graph.diagnosticResourceState(gTex));
            if (genRb.ok) {
                work.hasGeneratedSample = true;
                work.generatedFrameSha256 = genRb.sha256;
                work.genVsRealMadNorm = computeNormalizedMad(genRb, realRb);
                if (!dumpGenPath.empty()) {
                    std::ofstream rawOut{std::filesystem::path(dumpGenPath), std::ios::binary | std::ios::trunc};
                    rawOut.write(reinterpret_cast<const char*>(genRb.rawBytes.data()),
                                 static_cast<std::streamsize>(genRb.rawBytes.size()));
                }
            }
        }
    }

    // Release retained leases before graph shutdown.
    verifyGenLease.reset();
    verifyRealLease.reset();

    const bool vfgDirectMl = graph.amdVfgActive();
    const std::string fsrSrProv = graph.fsrSrProviderVersion() ? graph.fsrSrProviderVersion() : "";
    const std::string fsrFgProv = graph.fsrProviderVersion() ? graph.fsrProviderVersion() : "";
    const std::string adapterName = wideToUtf8(ctx.adapter().description);
    const std::string driverVersion = wideToUtf8(ctx.adapter().driverVersion);
    const uint32_t vendorId = ctx.adapter().vendorId;
    const uint32_t deviceId = ctx.adapter().deviceId;
    const std::string featureLevel = ctx.featureLevelString();

    uint32_t d3d12DebugErrors = 0;
    if (d3d12Debug && ctx.device()) {
        ComPtr<ID3D12InfoQueue> iq;
        if (SUCCEEDED(ctx.device()->QueryInterface(IID_PPV_ARGS(&iq)))) {
            const UINT64 num = iq->GetNumStoredMessages();
            for (UINT64 m = 0; m < num; ++m) {
                SIZE_T bytes = 0;
                iq->GetMessage(m, nullptr, &bytes);
                if (!bytes) continue;
                std::vector<uint8_t> buf(bytes);
                auto* msg = reinterpret_cast<D3D12_MESSAGE*>(buf.data());
                if (SUCCEEDED(iq->GetMessage(m, msg, &bytes)) &&
                    msg->Severity <= D3D12_MESSAGE_SEVERITY_ERROR) {
                    if (d3d12DebugErrors < 5 && msg->pDescription) {
                        std::fprintf(stderr, "[d3d12-debug] id=%d: %s\n", int(msg->ID), msg->pDescription);
                    }
                    ++d3d12DebugErrors;
                }
            }
        }
    }

    ring.drainQueue();
    graph.shutdown();
    source.close();
    ring.shutdown();
    ctx.shutdown();

    vram.localSteadyMedianBytes = diagnostics::computeMedianBytes(steadyVramSamples);
    vram.localDeltaPeakBytes = (vram.localPeakBytes > vram.localBaselineBytes)
        ? (vram.localPeakBytes - vram.localBaselineBytes) : 0;

    const auto throughput = diagnostics::computeThroughput(
        warmupRealCount, warmupGenCount, timedRealCount, timedGenCount, timedHoldCount, timedWallSec);

    diagnostics::GpuStageTelemetry gpu{};
    gpu.graphSpanMs = diagnostics::computeDistribution(gpuGraphSpanSamples);
    gpu.colorMs = diagnostics::computeDistribution(gpuColorSamples);
    gpu.srMs = diagnostics::computeDistribution(gpuSrSamples);
    gpu.flowMs = diagnostics::computeDistribution(gpuFlowSamples);
    gpu.nrMs = diagnostics::computeDistribution(gpuNrSamples);
    gpu.residualMs = diagnostics::computeDistribution(gpuResidualSamples);
    gpu.fgBatchMs = diagnostics::computeDistribution(gpuFgBatchSamples);
    for (size_t sf = 0; sf < 7; ++sf) {
        gpu.fgSubframeMs[sf] = diagnostics::computeDistribution(gpuFgSubSamples[sf]);
    }
    gpu.videoDenoiseMs = diagnostics::computeDistribution(gpuDenoiseSamples);
    gpu.antiAliasMs = diagnostics::computeDistribution(gpuAaSamples);
    gpu.hudMs = diagnostics::computeDistribution(gpuHudSamples);
    gpu.borderGuardMs = diagnostics::computeDistribution(gpuBorderSamples);
    gpu.fgAntiFlickerMs = diagnostics::computeDistribution(gpuAntiFlickerSamples);
    const double effMult = fgRequested ? static_cast<double>(std::max(1u, fgMultiplier)) : 1.0;
    gpu.amortizedPerOutputFrameMedianMs = gpu.graphSpanMs.median / effMult;

    diagnostics::LatencyTelemetry latency{};
    latency.decodeCpuMs = diagnostics::computeDistribution(decodeSamplesMs);
    latency.submitCpuMs = diagnostics::computeDistribution(submitSamplesMs);
    latency.gpuFenceWaitMs = diagnostics::computeDistribution(gpuWaitSamplesMs);
    latency.frameTurnaroundMs = diagnostics::computeDistribution(turnaroundSamplesMs);
    latency.fgPairTurnaroundMs = diagnostics::computeDistribution(fgPairTurnaroundSamplesMs);
    latency.fits30RealBudget33_3ms = (latency.frameTurnaroundMs.samples > 0 && latency.frameTurnaroundMs.p95 <= 33.3333);
    latency.fits60RealBudget16_7ms = (latency.frameTurnaroundMs.samples > 0 && latency.frameTurnaroundMs.p95 <= 16.6667);
    latency.fits30To90PairBudget33_3ms = (fgRequested && fgMultiplier == 3u &&
                                          latency.fgPairTurnaroundMs.samples > 0 &&
                                          latency.fgPairTurnaroundMs.p95 <= 33.3333);

    const auto limiter = diagnostics::classifyLimiter(latency, gpu);
    const auto validation = diagnostics::validateBenchRun(
        srRequested, fgRequested, fgRequested ? fgMultiplier : 1u, throughput, gpu, latency, work);

    const bool dumpOk = dumpSeqDir.empty() || (!sequence.failed && sequence.frames > 0);
    const bool overallOk = validation.passed && (d3d12DebugErrors == 0) && dumpOk;

    std::ostringstream js;
    js << "{\n"
       << "  \"schemaVersion\": \"OfflineBenchRun/1\",\n"
       << "  \"label\": \"" << jsonEscape(runLabel) << "\",\n"
       << "  \"measurementMode\": \"headless_offline_d3d12_no_swapchain\",\n"
       << "  \"physicalDisplayValidated\": false,\n"
       << "  \"frameDump\": {\"active\": " << (dumpSeqDir.empty() ? "false" : "true")
       << ", \"frames\": " << sequence.frames << ", \"bytes\": " << sequence.bytes
       << ", \"complete\": " << (dumpOk ? "true" : "false") << "},\n"
       << "  \"liveGraph\": " << (stages.exportJob ? "false" : "true") << ",\n"
       << "  \"passed\": " << (overallOk ? "true" : "false") << ",\n"
       << "  \"adapter\": {\n"
       << "    \"name\": \"" << jsonEscape(adapterName) << "\",\n"
       << "    \"vendorId\": \"" << std::format("0x{:04X}", vendorId) << "\",\n"
       << "    \"deviceId\": \"" << std::format("0x{:04X}", deviceId) << "\",\n"
       << "    \"driverVersion\": \"" << jsonEscape(driverVersion) << "\",\n"
       << "    \"featureLevel\": \"" << jsonEscape(featureLevel) << "\",\n"
       << "    \"dedicatedVramMiB\": " << std::format("{:.2f}", double(vram.dedicatedAdapterBytes) / (1024.0 * 1024.0)) << "\n"
       << "  },\n"
       << "  \"source\": {\n"
       << "    \"path\": \"" << jsonEscape(wideToUtf8(inputPath)) << "\",\n"
       << "    \"sizeBytes\": " << inputSizeBytes << ",\n"
       << "    \"sha256\": \"" << inputSha256 << "\",\n"
       << "    \"width\": " << info.width << ",\n"
       << "    \"height\": " << info.height << ",\n"
       << "    \"nominalFps\": " << std::format("{:.4f}", sourceFpsNominal) << ",\n"
       << "    \"hdrPath\": " << (gd.hdrInput ? "true" : "false") << ",\n"
       << "    \"bitDepth\": " << gd.captureBitDepth << ",\n"
       << "    \"preloadDecode\": " << (preloadDecode ? "true" : "false") << ",\n"
       << "    \"hwDecode\": " << (hwDecode ? "true" : "false") << "\n"
       << "  },\n"
       << "  \"config\": {\n"
       << "    \"srMode\": \"" << jsonEscape(srMode) << "\",\n"
       << "    \"srEnabled\": " << (gd.enableSr ? "true" : "false") << ",\n"
       << "    \"srMotion\": \"" << (srMotion == engine::MotionSource::OpticalFlow ? "flow" : "zero") << "\",\n"
       << "    \"flowBackend\": \"" << jsonEscape(std::string(engine::opticalFlowBackendName(gd.opticalFlowBackend))) << "\",\n"
       << "    \"fsrSrProvider\": \"" << jsonEscape(fsrSrProv) << "\",\n"
       << "    \"fgMode\": \"" << jsonEscape(fgMode) << "\",\n"
       << "    \"fgEnabled\": " << (gd.enableFg ? "true" : "false") << ",\n"
       << "    \"fgBackend\": \"" << jsonEscape(std::string(engine::frameGenerationBackendName(gd.frameGenerationBackend))) << "\",\n"
       << "    \"fgMultiplier\": " << (gd.enableFg ? gd.fgMultiplier : 1u) << ",\n"
       << "    \"vfgQuality\": " << gd.vfgQuality << ",\n"
       << "    \"vfgDirectMl\": " << (vfgDirectMl ? "true" : "false") << ",\n"
       << "    \"vfgFlowResolution\": " << (gd.vfgQuality == 2 ? gd.vfgHighFlowResolution : gd.vfgFlowResolution) << ",\n"
       << "    \"fsrFgProvider\": \"" << jsonEscape(fsrFgProv) << "\",\n"
       << "    \"hudLock\": " << (hudLock ? "true" : "false") << ",\n"
       << "    \"borderGuard\": " << (borderGuard ? "true" : "false") << ",\n"
       << "    \"fgAntiFlicker\": " << (fgAntiFlicker ? "true" : "false") << ",\n"
       << "    \"aaMode\": \"" << jsonEscape(aaMode) << "\",\n"
       << "    \"denoiseEnabled\": " << (denoiseEnabled ? "true" : "false") << ",\n"
       << "    \"workWidth\": " << gd.workWidth << ",\n"
       << "    \"workHeight\": " << gd.workHeight << ",\n"
       << "    \"hdrOutput\": " << (gd.hdrOutput ? "true" : "false") << ",\n"
       << "    \"graphInitMs\": " << std::format("{:.3f}", graphInitMs) << "\n"
       << "  },\n"
       << "  \"throughput\": {\n"
       << "    \"note\": \"Offline graph completion rates; real and generated FPS recorded separately; not physical display scanout\",\n"
       << "    \"warmupRealFrames\": " << throughput.warmupRealFrames << ",\n"
       << "    \"warmupGeneratedFrames\": " << throughput.warmupGeneratedFrames << ",\n"
       << "    \"realFrames\": " << throughput.realFrames << ",\n"
       << "    \"generatedFrames\": " << throughput.generatedFrames << ",\n"
       << "    \"holdFrames\": " << throughput.holdFrames << ",\n"
       << "    \"totalCompletedOutputFrames\": " << throughput.totalCompletedOutputFrames << ",\n"
       << "    \"timedWallSeconds\": " << std::format("{:.6f}", throughput.timedWallSeconds) << ",\n"
       << "    \"realFps\": " << std::format("{:.4f}", throughput.realFps) << ",\n"
       << "    \"generatedFps\": " << std::format("{:.4f}", throughput.generatedFps) << ",\n"
       << "    \"totalCompletedOutputFps\": " << std::format("{:.4f}", throughput.totalCompletedOutputFps) << "\n"
       << "  },\n"
       << "  \"gpuTimeMs\": {\n"
       << "    \"note\": \"D3D12 direct-queue hardware timestamp queries per real frame / FG pair\",\n"
       << "    \"graphSpan\": " << formatStatsJson(gpu.graphSpanMs) << ",\n"
       << "    \"amortizedPerOutputFrameMedianMs\": " << std::format("{:.4f}", gpu.amortizedPerOutputFrameMedianMs) << ",\n"
       << "    \"colorIngest\": " << formatStatsJson(gpu.colorMs) << ",\n"
       << "    \"sr\": " << formatStatsJson(gpu.srMs) << ",\n"
       << "    \"opticalFlow\": " << formatStatsJson(gpu.flowMs) << ",\n"
       << "    \"nr\": " << formatStatsJson(gpu.nrMs) << ",\n"
       << "    \"fgBatch\": " << formatStatsJson(gpu.fgBatchMs) << ",\n"
       << "    \"fgSubframe1\": " << formatStatsJson(gpu.fgSubframeMs[0]) << ",\n"
       << "    \"fgSubframe2\": " << formatStatsJson(gpu.fgSubframeMs[1]) << ",\n"
       << "    \"videoDenoise\": " << formatStatsJson(gpu.videoDenoiseMs) << ",\n"
       << "    \"antiAlias\": " << formatStatsJson(gpu.antiAliasMs) << ",\n"
       << "    \"hud\": " << formatStatsJson(gpu.hudMs) << ",\n"
       << "    \"borderGuard\": " << formatStatsJson(gpu.borderGuardMs) << ",\n"
       << "    \"fgAntiFlicker\": " << formatStatsJson(gpu.fgAntiFlickerMs) << "\n"
       << "  },\n"
       << "  \"vram\": {\n"
       << "    \"localBudgetMiB\": " << std::format("{:.2f}", double(vram.localBudgetBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"localBaselineMiB\": " << std::format("{:.2f}", double(vram.localBaselineBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"localPostInitMiB\": " << std::format("{:.2f}", double(vram.localPostInitBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"localSteadyMedianMiB\": " << std::format("{:.2f}", double(vram.localSteadyMedianBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"localPeakMiB\": " << std::format("{:.2f}", double(vram.localPeakBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"localDeltaPeakMiB\": " << std::format("{:.2f}", double(vram.localDeltaPeakBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"nonLocalPeakMiB\": " << std::format("{:.2f}", double(vram.nonLocalPeakBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"processWorkingSetPeakMiB\": " << std::format("{:.2f}", double(vram.processWorkingSetPeakBytes) / (1024.0 * 1024.0)) << ",\n"
       << "    \"processPrivatePeakMiB\": " << std::format("{:.2f}", double(vram.processPrivateBytesPeak) / (1024.0 * 1024.0)) << "\n"
       << "  },\n"
       << "  \"latencyMs\": {\n"
       << "    \"note\": \"Headless offline per-frame/pair pipeline turnaround latency (decode + submit + D3D12 fence event); not physical display scanout latency\",\n"
       << "    \"decodeCpu\": " << formatStatsJson(latency.decodeCpuMs) << ",\n"
       << "    \"submitCpu\": " << formatStatsJson(latency.submitCpuMs) << ",\n"
       << "    \"gpuFenceWait\": " << formatStatsJson(latency.gpuFenceWaitMs) << ",\n"
       << "    \"frameTurnaround\": " << formatStatsJson(latency.frameTurnaroundMs) << ",\n"
       << "    \"fgPairTurnaround\": " << formatStatsJson(latency.fgPairTurnaroundMs) << ",\n"
       << "    \"fits30RealBudget33_3ms\": " << (latency.fits30RealBudget33_3ms ? "true" : "false") << ",\n"
       << "    \"fits60RealBudget16_7ms\": " << (latency.fits60RealBudget16_7ms ? "true" : "false") << ",\n"
       << "    \"fits30To90PairBudget33_3ms\": " << (latency.fits30To90PairBudget33_3ms ? "true" : "false") << "\n"
       << "  },\n"
       << "  \"limiter\": {\n"
       << "    \"primary\": \"" << jsonEscape(limiter.primaryLimiter) << "\",\n"
       << "    \"dominantGpuStage\": \"" << jsonEscape(limiter.dominantGpuStage) << "\",\n"
       << "    \"dominantGpuStageMedianMs\": " << std::format("{:.4f}", limiter.dominantGpuStageMs) << ",\n"
       << "    \"decodeSharePct\": " << std::format("{:.2f}", limiter.decodeSharePct) << ",\n"
       << "    \"submitSharePct\": " << std::format("{:.2f}", limiter.submitSharePct) << ",\n"
       << "    \"gpuWaitSharePct\": " << std::format("{:.2f}", limiter.gpuWaitSharePct) << "\n"
       << "  },\n";
    const auto smartExt = graph.smartSrExtent();
    const auto& smartVerdict = graph.smartSrVerdict();
    const auto& smartGrain = graph.smartSrGrainAnalysis();
    js << "  \"contentAware\": {\n"
       << "    \"descaleEnabled\": " << (gd.contentAwareDescale ? "true" : "false") << ",\n"
       << "    \"descaleSettled\": " << (graph.smartSrSettled() ? "true" : "false") << ",\n"
       << "    \"descaleWidth\": " << smartExt.width << ",\n"
       << "    \"descaleHeight\": " << smartExt.height << ",\n"
       << "    \"verdictFit\": " << smartVerdict.fit << ",\n"
       << "    \"verdictKnee\": " << std::format("{:.3f}", smartVerdict.knee) << ",\n"
       << "    \"verdictNotch\": " << std::format("{:.3f}", smartVerdict.notch) << ",\n"
       << "    \"grainRegime\": " << uint32_t(smartGrain.regime) << ",\n"
       << "    \"hfEnergyRatio\": " << std::format("{:.6f}", smartGrain.hfEnergyRatio) << ",\n"
       << "    \"grainFloorEstimate\": " << std::format("{:.6f}", smartGrain.grainFloorEstimate) << ",\n"
       << "    \"compressionRestoreEnabled\": " << (gd.compressionRestore ? "true" : "false") << ",\n"
       << "    \"compressionRestoreStrength\": " << std::format("{:.3f}", gd.compressionRestoreStrength) << ",\n"
       << "    \"hdrDetailRestoreEnabled\": " << (gd.hdrDetailRestore ? "true" : "false") << ",\n"
       << "    \"hdrDetailRestoreStrength\": " << std::format("{:.3f}", gd.hdrDetailRestoreStrength) << "\n"
       << "  },\n"
       << "  \"verification\": {\n"
       << "    \"verified\": " << (work.verified ? "true" : "false") << ",\n"
       << "    \"outputWidth\": " << work.outputWidth << ",\n"
       << "    \"outputHeight\": " << work.outputHeight << ",\n"
       << "    \"outputFormat\": \"" << jsonEscape(work.outputFormat) << "\",\n"
       << "    \"realFrameSha256\": \"" << work.realFrameSha256 << "\",\n"
       << "    \"realLumaMinNorm\": " << std::format("{:.5f}", work.realLumaMinNorm) << ",\n"
       << "    \"realLumaMeanNorm\": " << std::format("{:.5f}", work.realLumaMeanNorm) << ",\n"
       << "    \"realLumaMaxNorm\": " << std::format("{:.5f}", work.realLumaMaxNorm) << ",\n"
       << "    \"hasGeneratedSample\": " << (work.hasGeneratedSample ? "true" : "false") << ",\n"
       << "    \"generatedFrameSha256\": \"" << work.generatedFrameSha256 << "\",\n"
       << "    \"genVsRealMadNorm\": " << std::format("{:.6f}", work.genVsRealMadNorm) << ",\n"
       << "    \"srEvaluations\": " << work.srEvaluations << ",\n"
       << "    \"flowExecutions\": " << work.flowExecutions << ",\n"
       << "    \"nrEvaluations\": " << work.nrEvaluations << ",\n"
       << "    \"fgCandidates\": " << work.fgCandidates << ",\n"
       << "    \"fgValidFrames\": " << work.fgValidFrames << ",\n"
       << "    \"fgInvalidFrames\": " << work.fgInvalidFrames << ",\n"
       << "    \"fgDisabledFrames\": " << work.fgDisabledFrames << ",\n"
       << "    \"processErrors\": " << work.processErrors << ",\n"
       << "    \"deviceRemovedReason\": \"" << std::format("0x{:08X}", work.deviceRemovedReason) << "\",\n"
       << "    \"d3d12DebugErrors\": " << d3d12DebugErrors << ",\n"
       << "    \"validationFailures\": [";
    for (size_t fi = 0; fi < validation.failures.size(); ++fi) {
        js << "\"" << jsonEscape(validation.failures[fi]) << "\""
           << (fi + 1 < validation.failures.size() ? ", " : "");
    }
    js << "]\n  }\n}\n";

    const std::string payload = js.str();
    if (!jsonOutPath.empty()) {
        fs::create_directories(fs::path(jsonOutPath).parent_path());
        std::ofstream out(jsonOutPath, std::ios::binary | std::ios::trunc);
        out << payload;
    }

    std::printf("[bench] label=%s passed=%d realFps=%.2f genFps=%.2f gpuSpanP50=%.3fms vramPeak=%.1fMiB(delta=%.1fMiB) latP50=%.3fms limiter=%s\n",
                runLabel.c_str(), overallOk ? 1 : 0,
                throughput.realFps, throughput.generatedFps,
                gpu.graphSpanMs.median,
                double(vram.localPeakBytes) / (1024.0 * 1024.0),
                double(vram.localDeltaPeakBytes) / (1024.0 * 1024.0),
                latency.frameTurnaroundMs.median,
                limiter.primaryLimiter.c_str());

    if (!overallOk) {
        for (const auto& f : validation.failures) {
            std::fprintf(stderr, "[bench] VALIDATION FAIL: %s\n", f.c_str());
        }
        return 1;
    }
    return 0;
}

} // namespace

int wmain(int argc, wchar_t** argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc < 2) {
        std::fwprintf(stderr,
            L"usage:\n"
            L"  veyra_amd_offline_bench --generate-corpus <out-dir> [--ffmpeg path] [--frames 90] [--fps 30]\n"
            L"  veyra_amd_offline_bench --bench --input <video> [--json-out <file>] [options]\n");
        return 2;
    }
    const std::wstring mode = argv[1];
    if (mode == L"--generate-corpus") {
        return runGenerateCorpus(argc, argv);
    }
    if (mode == L"--bench") {
        return runBench(argc, argv);
    }
    std::fwprintf(stderr, L"unknown subcommand: %ls\n", mode.c_str());
    return 2;
}
