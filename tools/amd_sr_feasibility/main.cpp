// SPDX-License-Identifier: GPL-3.0-only
// veyra_amd_sr_feasibility - isolated FidelityFX FSR 1 (EASU + RCAS) spatial compute prototype
// for the AMD SR feasibility study (roadmap step m2-s).
//
// Isolation: standalone D3D12 compute executable. It links neither veyra_engine nor the
// EnhanceGraph, owns its own device, reads one raw RGBA8 frame and writes one raw RGBA8
// frame. The shaders are the unmodified FidelityFX SDK 1.1.4 (MIT) pass sources compiled
// at build time with the project's DXC; the EASU constants come from the SDK's own host
// helper. No temporal history, no motion vectors, no swapchain, no capture or controller I/O.
//
// Usage:
//   veyra_amd_sr_feasibility --easu <easu.dxil> --rcas <rcas.dxil>   (easu_rcas.dxil with RCAS, easu_only.dxil with --sharpness-stops off)
//       --in <rgba8.raw> --in-width W --in-height H --out-width W --out-height H
//       [--out <rgba8.raw>] [--sharpness-stops S|off] [--iterations N] [--json <file>]
//       [--any-vendor]
// --sharpness-stops follows the SDK's FsrRcasCon: 0 = maximum sharpening, N = N stops less,
// "off" = EASU only.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_6.h>
#include <wrl/client.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#ifndef FFX_CPU
#define FFX_CPU 1
#endif
#include <FidelityFX/gpu/ffx_core.h>
#include <FidelityFX/gpu/fsr1/ffx_fsr1.h>

using Microsoft::WRL::ComPtr;

namespace {

constexpr UINT kTableSize = 4;           // FFX_FSR1_RESOURCE_IDENTIFIER_COUNT
constexpr UINT kDescriptorsPerPass = 2 * kTableSize;
constexpr UINT kTimestampsPerIteration = 3;

struct Fsr1Constants {
    uint32_t const0[4];
    uint32_t const1[4];
    uint32_t const2[4];
    uint32_t const3[4];
    uint32_t sample[4];
};
static_assert(sizeof(Fsr1Constants) == 80, "cbFSR1 is five uint4 values");

struct Options {
    std::wstring easuPath, rcasPath, inPath, outPath, jsonPath;
    uint32_t inW = 0, inH = 0, outW = 0, outH = 0;
    bool rcas = true;
    float sharpnessStops = 0.0f;
    uint32_t iterations = 200;
    bool anyVendor = false;
};

bool fail(const char* what, HRESULT hr = S_OK) {
    std::fprintf(stderr, "[fsr1-proto] %s (hr=0x%08lX)\n", what, static_cast<unsigned long>(hr));
    return false;
}

bool readFile(const std::wstring& path, std::vector<uint8_t>& out) {
    std::ifstream f{std::filesystem::path(path), std::ios::binary | std::ios::ate};
    if (!f) return false;
    const auto size = static_cast<size_t>(f.tellg());
    out.resize(size);
    f.seekg(0);
    f.read(reinterpret_cast<char*>(out.data()), static_cast<std::streamsize>(size));
    return f.good();
}

D3D12_RESOURCE_DESC texDesc(UINT w, UINT h, DXGI_FORMAT fmt, D3D12_RESOURCE_FLAGS flags) {
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Width = w;
    d.Height = h;
    d.DepthOrArraySize = 1;
    d.MipLevels = 1;
    d.Format = fmt;
    d.SampleDesc.Count = 1;
    d.Flags = flags;
    return d;
}

D3D12_RESOURCE_DESC bufDesc(UINT64 bytes) {
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width = bytes;
    d.Height = 1;
    d.DepthOrArraySize = 1;
    d.MipLevels = 1;
    d.SampleDesc.Count = 1;
    d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return d;
}

D3D12_RESOURCE_BARRIER transition(ID3D12Resource* r, D3D12_RESOURCE_STATES a, D3D12_RESOURCE_STATES b) {
    D3D12_RESOURCE_BARRIER x{};
    x.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    x.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, a, b};
    return x;
}

D3D12_RESOURCE_BARRIER uavBarrier(ID3D12Resource* r) {
    D3D12_RESOURCE_BARRIER x{};
    x.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
    x.UAV.pResource = r;
    return x;
}

bool parse(int argc, wchar_t** argv, Options& o) {
    for (int i = 1; i < argc; ++i) {
        const std::wstring a = argv[i];
        auto next = [&]() -> std::wstring { return i + 1 < argc ? std::wstring(argv[++i]) : std::wstring{}; };
        if (a == L"--easu") o.easuPath = next();
        else if (a == L"--rcas") o.rcasPath = next();
        else if (a == L"--in") o.inPath = next();
        else if (a == L"--out") o.outPath = next();
        else if (a == L"--json") o.jsonPath = next();
        else if (a == L"--in-width") o.inW = static_cast<uint32_t>(std::wcstoul(next().c_str(), nullptr, 10));
        else if (a == L"--in-height") o.inH = static_cast<uint32_t>(std::wcstoul(next().c_str(), nullptr, 10));
        else if (a == L"--out-width") o.outW = static_cast<uint32_t>(std::wcstoul(next().c_str(), nullptr, 10));
        else if (a == L"--out-height") o.outH = static_cast<uint32_t>(std::wcstoul(next().c_str(), nullptr, 10));
        else if (a == L"--iterations") o.iterations = static_cast<uint32_t>(std::wcstoul(next().c_str(), nullptr, 10));
        else if (a == L"--any-vendor") o.anyVendor = true;
        else if (a == L"--sharpness-stops") {
            const std::wstring v = next();
            if (v == L"off") o.rcas = false;
            else o.sharpnessStops = std::wcstof(v.c_str(), nullptr);
        } else {
            std::fwprintf(stderr, L"[fsr1-proto] unknown argument: %ls\n", a.c_str());
            return false;
        }
    }
    if (o.easuPath.empty() || o.rcasPath.empty() || o.inPath.empty() || !o.inW || !o.inH || !o.outW || !o.outH ||
        o.iterations == 0 || o.sharpnessStops < 0.0f) {
        std::fprintf(stderr, "[fsr1-proto] missing or invalid arguments (see header comment)\n");
        return false;
    }
    return true;
}

std::string wideToUtf8(const std::wstring& w) {
    if (w.empty()) return {};
    const int n = WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), nullptr, 0, nullptr, nullptr);
    std::string s(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), s.data(), n, nullptr, nullptr);
    return s;
}

std::string jsonEscape(const std::string& s) {
    std::string r;
    for (char c : s) {
        if (c == '\\' || c == '"') { r.push_back('\\'); r.push_back(c); }
        else if (static_cast<unsigned char>(c) < 0x20) r.push_back(' ');
        else r.push_back(c);
    }
    return r;
}

double percentile(std::vector<double> v, double p) {
    if (v.empty()) return 0.0;
    std::sort(v.begin(), v.end());
    const double pos = p * static_cast<double>(v.size() - 1);
    const size_t lo = static_cast<size_t>(std::floor(pos));
    const size_t hi = std::min(v.size() - 1, lo + 1);
    return v[lo] + (v[hi] - v[lo]) * (pos - static_cast<double>(lo));
}

int run(const Options& o) {
    std::vector<uint8_t> easuDxil, rcasDxil, input;
    if (!readFile(o.easuPath, easuDxil) || !readFile(o.rcasPath, rcasDxil)) return fail("shader blob read failed"), 3;
    if (!readFile(o.inPath, input)) return fail("input read failed"), 3;
    if (input.size() != static_cast<size_t>(o.inW) * o.inH * 4) return fail("input size != W*H*4"), 3;

    ComPtr<IDXGIFactory6> factory;
    if (FAILED(CreateDXGIFactory2(0, IID_PPV_ARGS(&factory)))) return fail("DXGI factory"), 4;
    ComPtr<IDXGIAdapter1> adapter;
    DXGI_ADAPTER_DESC1 ad{};
    for (UINT i = 0; factory->EnumAdapterByGpuPreference(i, DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE, IID_PPV_ARGS(&adapter)) != DXGI_ERROR_NOT_FOUND; ++i) {
        adapter->GetDesc1(&ad);
        if (!(ad.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) && (o.anyVendor || ad.VendorId == 0x1002)) break;
        adapter.Reset();
    }
    if (!adapter) return fail("no AMD hardware adapter (0x1002); pass --any-vendor to override"), 4;

    ComPtr<ID3D12Device> dev;
    if (FAILED(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_12_0, IID_PPV_ARGS(&dev)))) return fail("D3D12 device"), 4;
    ComPtr<ID3D12CommandQueue> queue;
    D3D12_COMMAND_QUEUE_DESC qd{};
    qd.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    if (FAILED(dev->CreateCommandQueue(&qd, IID_PPV_ARGS(&queue)))) return fail("queue"), 4;
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> list;
    if (FAILED(dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc))) ||
        FAILED(dev->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&list)))) {
        return fail("command list"), 4;
    }
    ComPtr<ID3D12Fence> fence;
    dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence));
    HANDLE fenceEvent = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    UINT64 fenceValue = 0;
    auto flush = [&]() {
        queue->Signal(fence.Get(), ++fenceValue);
        if (fence->GetCompletedValue() < fenceValue) {
            fence->SetEventOnCompletion(fenceValue, fenceEvent);
            WaitForSingleObject(fenceEvent, 30000);
        }
    };

    D3D12_HEAP_PROPERTIES defaultHeap{D3D12_HEAP_TYPE_DEFAULT}, uploadHeap{D3D12_HEAP_TYPE_UPLOAD}, readbackHeap{D3D12_HEAP_TYPE_READBACK};

    auto makeTex = [&](UINT w, UINT h, DXGI_FORMAT f, D3D12_RESOURCE_FLAGS fl, D3D12_RESOURCE_STATES st, ComPtr<ID3D12Resource>& r) {
        const auto d = texDesc(w, h, f, fl);
        return SUCCEEDED(dev->CreateCommittedResource(&defaultHeap, D3D12_HEAP_FLAG_NONE, &d, st, nullptr, IID_PPV_ARGS(&r)));
    };
    ComPtr<ID3D12Resource> inTex, midTex, outTex;
    if (!makeTex(o.inW, o.inH, DXGI_FORMAT_R8G8B8A8_UNORM, D3D12_RESOURCE_FLAG_NONE, D3D12_RESOURCE_STATE_COPY_DEST, inTex) ||
        !makeTex(o.outW, o.outH, DXGI_FORMAT_R16G16B16A16_FLOAT, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, midTex) ||
        !makeTex(o.outW, o.outH, DXGI_FORMAT_R8G8B8A8_UNORM, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, outTex)) {
        return fail("texture allocation"), 5;
    }

    // Upload the input frame.
    const UINT rowBytes = o.inW * 4;
    const UINT pitch = (rowBytes + D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1) & ~(D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1);
    ComPtr<ID3D12Resource> upload;
    {
        const auto bd = bufDesc(static_cast<UINT64>(pitch) * o.inH);
        if (FAILED(dev->CreateCommittedResource(&uploadHeap, D3D12_HEAP_FLAG_NONE, &bd, D3D12_RESOURCE_STATE_GENERIC_READ, nullptr, IID_PPV_ARGS(&upload)))) return fail("upload buffer"), 5;
        uint8_t* mapped = nullptr;
        upload->Map(0, nullptr, reinterpret_cast<void**>(&mapped));
        for (UINT y = 0; y < o.inH; ++y) std::memcpy(mapped + static_cast<size_t>(y) * pitch, input.data() + static_cast<size_t>(y) * rowBytes, rowBytes);
        upload->Unmap(0, nullptr);
        D3D12_TEXTURE_COPY_LOCATION dst{}, src{};
        dst.pResource = inTex.Get();
        dst.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        src.pResource = upload.Get();
        src.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        src.PlacedFootprint.Footprint = {DXGI_FORMAT_R8G8B8A8_UNORM, o.inW, o.inH, 1, pitch};
        list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        const auto b = transition(inTex.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
        list->ResourceBarrier(1, &b);
        list->Close();
        ID3D12CommandList* lists[] = {list.Get()};
        queue->ExecuteCommandLists(1, lists);
        flush();
        alloc->Reset();
        list->Reset(alloc.Get(), nullptr);
    }

    // Both DXIL blobs carry the SDK's embedded root signature (FFX_FSR1_EMBED_ROOTSIG).
    ComPtr<ID3D12RootSignature> rootSig;
    if (FAILED(dev->CreateRootSignature(0, easuDxil.data(), easuDxil.size(), IID_PPV_ARGS(&rootSig)))) return fail("embedded root signature missing or invalid"), 5;
    auto makePso = [&](const std::vector<uint8_t>& blob, ComPtr<ID3D12PipelineState>& pso) {
        D3D12_COMPUTE_PIPELINE_STATE_DESC pd{};
        pd.pRootSignature = rootSig.Get();
        pd.CS = {blob.data(), blob.size()};
        return SUCCEEDED(dev->CreateComputePipelineState(&pd, IID_PPV_ARGS(&pso)));
    };
    ComPtr<ID3D12PipelineState> easuPso, rcasPso;
    if (!makePso(easuDxil, easuPso)) return fail("EASU pipeline"), 5;
    if (o.rcas && !makePso(rcasDxil, rcasPso)) return fail("RCAS pipeline"), 5;

    // Descriptors: pass 0 UAV table | SRV table, pass 1 UAV table | SRV table.
    ComPtr<ID3D12DescriptorHeap> heap;
    D3D12_DESCRIPTOR_HEAP_DESC hd{};
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
    hd.NumDescriptors = 2 * kDescriptorsPerPass;
    hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    if (FAILED(dev->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&heap)))) return fail("descriptor heap"), 5;
    const UINT inc = dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    auto cpuAt = [&](UINT i) { auto h = heap->GetCPUDescriptorHandleForHeapStart(); h.ptr += static_cast<SIZE_T>(i) * inc; return h; };
    auto gpuAt = [&](UINT i) { auto h = heap->GetGPUDescriptorHandleForHeapStart(); h.ptr += static_cast<UINT64>(i) * inc; return h; };
    auto srv = [&](UINT slot, ID3D12Resource* r, DXGI_FORMAT f) {
        D3D12_SHADER_RESOURCE_VIEW_DESC d{};
        d.Format = f;
        d.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
        d.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        d.Texture2D.MipLevels = 1;
        dev->CreateShaderResourceView(r, &d, cpuAt(slot));
    };
    auto uav = [&](UINT slot, ID3D12Resource* r, DXGI_FORMAT f) {
        D3D12_UNORDERED_ACCESS_VIEW_DESC d{};
        d.Format = f;
        d.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
        dev->CreateUnorderedAccessView(r, nullptr, &d, cpuAt(slot));
    };
    const DXGI_FORMAT mid = DXGI_FORMAT_R16G16B16A16_FLOAT, rgba = DXGI_FORMAT_R8G8B8A8_UNORM;
    // Pass 0 (EASU). With RCAS it writes u0 (internal); without it writes u1 (output). Unused slots stay valid.
    const UINT p0Uav = 0, p0Srv = kTableSize, p1Uav = kDescriptorsPerPass, p1Srv = kDescriptorsPerPass + kTableSize;
    for (UINT i = 0; i < kTableSize; ++i) {
        uav(p0Uav + i, o.rcas ? midTex.Get() : outTex.Get(), o.rcas ? mid : rgba);
        srv(p0Srv + i, inTex.Get(), rgba);
        uav(p1Uav + i, outTex.Get(), rgba);
        srv(p1Srv + i, midTex.Get(), mid);
    }
    if (o.rcas) uav(p0Uav + 1, outTex.Get(), rgba);

    // Constants: EASU from the SDK host helper (render size == input size, no offset).
    Fsr1Constants easuC{}, rcasC{};
    ffxFsrPopulateEasuConstants(easuC.const0, easuC.const1, easuC.const2, easuC.const3,
                                static_cast<float>(o.inW), static_cast<float>(o.inH),
                                static_cast<float>(o.inW), static_cast<float>(o.inH),
                                static_cast<float>(o.outW), static_cast<float>(o.outH));
    FsrRcasCon(rcasC.const0, o.sharpnessStops);
    ComPtr<ID3D12Resource> cb;
    {
        const auto bd = bufDesc(512);
        if (FAILED(dev->CreateCommittedResource(&uploadHeap, D3D12_HEAP_FLAG_NONE, &bd, D3D12_RESOURCE_STATE_GENERIC_READ, nullptr, IID_PPV_ARGS(&cb)))) return fail("constant buffer"), 5;
        uint8_t* m = nullptr;
        cb->Map(0, nullptr, reinterpret_cast<void**>(&m));
        std::memcpy(m, &easuC, sizeof(easuC));
        std::memcpy(m + 256, &rcasC, sizeof(rcasC));
        cb->Unmap(0, nullptr);
    }

    ComPtr<ID3D12QueryHeap> qh;
    ComPtr<ID3D12Resource> qbuf;
    const UINT queryCount = o.iterations * kTimestampsPerIteration;
    {
        D3D12_QUERY_HEAP_DESC qd2{D3D12_QUERY_HEAP_TYPE_TIMESTAMP, queryCount, 0};
        if (FAILED(dev->CreateQueryHeap(&qd2, IID_PPV_ARGS(&qh)))) return fail("query heap"), 5;
        const auto bd = bufDesc(static_cast<UINT64>(queryCount) * sizeof(uint64_t));
        if (FAILED(dev->CreateCommittedResource(&readbackHeap, D3D12_HEAP_FLAG_NONE, &bd, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&qbuf)))) return fail("query buffer"), 5;
    }
    UINT64 tsFreq = 0;
    queue->GetTimestampFrequency(&tsFreq);

    const UINT gx = (o.outW + 15) / 16, gy = (o.outH + 15) / 16;  // 16x16 output pixels per 64-thread group
    ID3D12DescriptorHeap* heaps[] = {heap.Get()};
    auto recordPasses = [&](UINT iteration, bool timed) {
        list->SetDescriptorHeaps(1, heaps);
        list->SetComputeRootSignature(rootSig.Get());
        if (timed) list->EndQuery(qh.Get(), D3D12_QUERY_TYPE_TIMESTAMP, iteration * kTimestampsPerIteration);
        list->SetPipelineState(easuPso.Get());
        list->SetComputeRootDescriptorTable(0, gpuAt(p0Uav));
        list->SetComputeRootDescriptorTable(1, gpuAt(p0Srv));
        list->SetComputeRootConstantBufferView(2, cb->GetGPUVirtualAddress());
        list->Dispatch(gx, gy, 1);
        if (o.rcas) {
            const auto ub = uavBarrier(midTex.Get());
            list->ResourceBarrier(1, &ub);
            if (timed) list->EndQuery(qh.Get(), D3D12_QUERY_TYPE_TIMESTAMP, iteration * kTimestampsPerIteration + 1);
            list->SetPipelineState(rcasPso.Get());
            list->SetComputeRootDescriptorTable(0, gpuAt(p1Uav));
            list->SetComputeRootDescriptorTable(1, gpuAt(p1Srv));
            list->SetComputeRootConstantBufferView(2, cb->GetGPUVirtualAddress() + 256);
            list->Dispatch(gx, gy, 1);
        } else if (timed) {
            list->EndQuery(qh.Get(), D3D12_QUERY_TYPE_TIMESTAMP, iteration * kTimestampsPerIteration + 1);
        }
        const auto ub2 = uavBarrier(outTex.Get());
        list->ResourceBarrier(1, &ub2);
        if (timed) list->EndQuery(qh.Get(), D3D12_QUERY_TYPE_TIMESTAMP, iteration * kTimestampsPerIteration + 2);
    };

    // Warm-up (untimed, outside the measured command list) so clocks ramp, then timed back-to-back iterations.
    for (int w = 0; w < 30; ++w) recordPasses(0, false);
    for (UINT i = 0; i < o.iterations; ++i) recordPasses(i, true);
    list->ResolveQueryData(qh.Get(), D3D12_QUERY_TYPE_TIMESTAMP, 0, queryCount, qbuf.Get(), 0);
    list->Close();
    {
        ID3D12CommandList* lists[] = {list.Get()};
        queue->ExecuteCommandLists(1, lists);
        flush();
    }
    if (FAILED(dev->GetDeviceRemovedReason())) return fail("device removed during run", dev->GetDeviceRemovedReason()), 6;

    std::vector<double> easuMs, rcasMs, totalMs;
    {
        uint64_t* ts = nullptr;
        qbuf->Map(0, nullptr, reinterpret_cast<void**>(&ts));
        for (UINT i = 0; i < o.iterations; ++i) {
            const uint64_t t0 = ts[i * 3], t1 = ts[i * 3 + 1], t2 = ts[i * 3 + 2];
            const double k = 1000.0 / static_cast<double>(tsFreq);
            easuMs.push_back(static_cast<double>(t1 - t0) * k);
            rcasMs.push_back(static_cast<double>(t2 - t1) * k);
            totalMs.push_back(static_cast<double>(t2 - t0) * k);
        }
        D3D12_RANGE none{0, 0};
        qbuf->Unmap(0, &none);
    }

    // Read the final frame back (outside the timed window).
    std::vector<uint8_t> output(static_cast<size_t>(o.outW) * o.outH * 4);
    {
        alloc->Reset();
        list->Reset(alloc.Get(), nullptr);
        const UINT outPitch = (o.outW * 4 + D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1) & ~(D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1);
        ComPtr<ID3D12Resource> rb;
        const auto bd = bufDesc(static_cast<UINT64>(outPitch) * o.outH);
        if (FAILED(dev->CreateCommittedResource(&readbackHeap, D3D12_HEAP_FLAG_NONE, &bd, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&rb)))) return fail("readback buffer"), 5;
        const auto toCopy = transition(outTex.Get(), D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
        list->ResourceBarrier(1, &toCopy);
        D3D12_TEXTURE_COPY_LOCATION dst{}, src{};
        dst.pResource = rb.Get();
        dst.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        dst.PlacedFootprint.Footprint = {DXGI_FORMAT_R8G8B8A8_UNORM, o.outW, o.outH, 1, outPitch};
        src.pResource = outTex.Get();
        src.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        list->Close();
        ID3D12CommandList* lists[] = {list.Get()};
        queue->ExecuteCommandLists(1, lists);
        flush();
        uint8_t* m = nullptr;
        rb->Map(0, nullptr, reinterpret_cast<void**>(&m));
        for (UINT y = 0; y < o.outH; ++y) std::memcpy(output.data() + static_cast<size_t>(y) * o.outW * 4, m + static_cast<size_t>(y) * outPitch, static_cast<size_t>(o.outW) * 4);
        D3D12_RANGE none{0, 0};
        rb->Unmap(0, &none);
    }
    if (!o.outPath.empty()) {
        std::ofstream f{std::filesystem::path(o.outPath), std::ios::binary | std::ios::trunc};
        f.write(reinterpret_cast<const char*>(output.data()), static_cast<std::streamsize>(output.size()));
        if (!f.good()) return fail("output write failed"), 7;
    }

    const std::string name = wideToUtf8(ad.Description);
    char buf[1536];
    std::snprintf(buf, sizeof(buf),
        "{\"tool\":\"veyra_amd_sr_feasibility\",\"backend\":\"fsr1-easu%s\",\"adapter\":\"%s\",\"vendorId\":%u,\"deviceId\":%u,"
        "\"in\":[%u,%u],\"out\":[%u,%u],\"rcas\":%s,\"sharpnessStops\":%.3f,\"iterations\":%u,"
        "\"easuMs\":{\"p50\":%.4f,\"min\":%.4f,\"max\":%.4f},\"rcasMs\":{\"p50\":%.4f,\"min\":%.4f,\"max\":%.4f},"
        "\"totalMs\":{\"p50\":%.4f,\"p95\":%.4f,\"min\":%.4f,\"max\":%.4f},"
        "\"physicalDisplayValidated\":false}\n",
        o.rcas ? "+rcas" : "", jsonEscape(name).c_str(), ad.VendorId, ad.DeviceId, o.inW, o.inH, o.outW, o.outH,
        o.rcas ? "true" : "false", o.sharpnessStops, o.iterations,
        percentile(easuMs, 0.5), percentile(easuMs, 0.0), percentile(easuMs, 1.0),
        percentile(rcasMs, 0.5), percentile(rcasMs, 0.0), percentile(rcasMs, 1.0),
        percentile(totalMs, 0.5), percentile(totalMs, 0.95), percentile(totalMs, 0.0), percentile(totalMs, 1.0));
    std::fputs(buf, stdout);
    if (!o.jsonPath.empty()) {
        std::ofstream f{std::filesystem::path(o.jsonPath), std::ios::trunc};
        f << buf;
    }
    CloseHandle(fenceEvent);
    return 0;
}

} // namespace

int wmain(int argc, wchar_t** argv) {
    Options o;
    if (!parse(argc, argv, o)) return 2;
    return run(o);
}
