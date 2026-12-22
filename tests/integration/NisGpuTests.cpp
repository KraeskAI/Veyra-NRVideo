// SPDX-License-Identifier: GPL-3.0-only
// GPU check of the NIS scaler on linear HDR (scRGB) input whose luminance is
// slightly below zero. scRGB carries colours outside BT.709 as negative
// channels, and a stage that rewrites colour in half floats (compression
// restoration) can leave such a pixel with a luminance a hair under zero. That
// must not blank the pixels around it. Exit 77: no D3D12 adapter, skipped.
#include "../../src/pipeline/NisScaler.h"
#include "veyra/gfx/CommandSlotRing.h"
#include "veyra/gfx/D3D12DeviceContext.h"

#include <DirectXPackedVector.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

namespace {
using namespace veyra;
using DirectX::PackedVector::XMConvertFloatToHalf;
using DirectX::PackedVector::XMConvertHalfToFloat;

constexpr unsigned kInW = 96, kInH = 72, kOutW = 128, kOutH = 96; // 1080p -> 1440p ratio
constexpr unsigned kOddX = 48, kOddY = 36;                        // the one unusual texel
constexpr float kGrey = 0.5f;
struct Rgb { float r, g, b; };

int failures = 0;
void check(bool ok, const char* label) {
    std::printf("%s %s\n", ok ? "PASS" : "FAIL", label);
    if (!ok) ++failures;
}

float luminance(const Rgb& c) { return 0.2126f * c.r + 0.7152f * c.g + 0.0722f * c.b; }

// Uploads a flat grey picture with one texel replaced, scales it, reads it back.
bool scale(gfx::D3D12DeviceContext& ctx, gfx::CommandSlotRing& ring, pipeline::NisScaler& nis, const Rgb& odd,
           std::vector<Rgb>& out) {
    auto input = pipeline::makeTexture(ctx.device(), kInW, kInH, DXGI_FORMAT_R16G16B16A16_FLOAT, false);
    auto output = pipeline::makeTexture(ctx.device(), kOutW, kOutH, DXGI_FORMAT_R16G16B16A16_FLOAT, true);
    const unsigned inPitch = (kInW * 8 + 255) & ~255u, outPitch = (kOutW * 8 + 255) & ~255u;
    auto upload = pipeline::makeUploadBuffer(ctx.device(), uint64_t(inPitch) * kInH);
    D3D12_HEAP_PROPERTIES heap{}; heap.Type = D3D12_HEAP_TYPE_READBACK;
    D3D12_RESOURCE_DESC desc{}; desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    desc.Width = uint64_t(outPitch) * kOutH; desc.Height = 1; desc.DepthOrArraySize = 1; desc.MipLevels = 1;
    desc.SampleDesc.Count = 1; desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    pipeline::ComPtr<ID3D12Resource> readback;
    if (!input || !output || !upload || FAILED(ctx.device()->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE,
            &desc, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&readback)))) return false;

    uint8_t* mapped = nullptr;
    const D3D12_RANGE none{};
    if (FAILED(upload->Map(0, &none, reinterpret_cast<void**>(&mapped)))) return false;
    for (unsigned y = 0; y < kInH; ++y)
        for (unsigned x = 0; x < kInW; ++x) {
            const Rgb c = x == kOddX && y == kOddY ? odd : Rgb{kGrey, kGrey, kGrey};
            const uint16_t texel[4] = {XMConvertFloatToHalf(c.r), XMConvertFloatToHalf(c.g),
                                       XMConvertFloatToHalf(c.b), XMConvertFloatToHalf(1.0f)};
            std::memcpy(mapped + size_t(y) * inPitch + x * 8, texel, sizeof(texel));
        }
    upload->Unmap(0, nullptr);

    Status status = Status::Ok;
    unsigned slot = 0;
    auto* list = ring.acquireNext(slot, status);
    if (!list) return false;
    pipeline::StateTracker tracker;
    D3D12_TEXTURE_COPY_LOCATION dst{}, src{};
    tracker.transition(list, input.Get(), D3D12_RESOURCE_STATE_COPY_DEST);
    dst.pResource = input.Get();
    src.pResource = upload.Get();
    src.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    src.PlacedFootprint.Footprint = {DXGI_FORMAT_R16G16B16A16_FLOAT, kInW, kInH, 1, inPitch};
    list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
    nis.dispatch(list, slot, tracker, input.Get(), output.Get());
    tracker.transition(list, output.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE);
    D3D12_TEXTURE_COPY_LOCATION to{}, from{};
    to.pResource = readback.Get();
    to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    to.PlacedFootprint.Footprint = {DXGI_FORMAT_R16G16B16A16_FLOAT, kOutW, kOutH, 1, outPitch};
    from.pResource = output.Get();
    list->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
    if (!ring.submitAndSignal(slot) || !ring.waitIdle()) return false;

    const D3D12_RANGE all{0, SIZE_T(desc.Width)};
    if (FAILED(readback->Map(0, &all, reinterpret_cast<void**>(&mapped)))) return false;
    out.resize(size_t(kOutW) * kOutH);
    for (unsigned y = 0; y < kOutH; ++y)
        for (unsigned x = 0; x < kOutW; ++x) {
            uint16_t texel[4];
            std::memcpy(texel, mapped + size_t(y) * outPitch + x * 8, sizeof(texel));
            out[size_t(y) * kOutW + x] = {XMConvertHalfToFloat(texel[0]), XMConvertHalfToFloat(texel[1]),
                                          XMConvertHalfToFloat(texel[2])};
        }
    readback->Unmap(0, &none);
    return true;
}

// Pixels that are not finite, or darkened to under half the surrounding grey, farther than one and a half output
// pixels from the odd texel: the footprint a single black texel already has ends inside that for a correct filter.
// Anywhere, a channel far outside the input range is a spark, which no filtering of this input can justify.
unsigned blanked(const std::vector<Rgb>& out) {
    const float cx = (kOddX + 0.5f) * kOutW / kInW - 0.5f, cy = (kOddY + 0.5f) * kOutH / kInH - 0.5f;
    unsigned count = 0;
    for (unsigned y = 0; y < kOutH; ++y)
        for (unsigned x = 0; x < kOutW; ++x) {
            const Rgb& c = out[size_t(y) * kOutW + x];
            const bool finite = std::isfinite(c.r) && std::isfinite(c.g) && std::isfinite(c.b);
            const bool beside = std::abs(float(x) - cx) <= 1.5f && std::abs(float(y) - cy) <= 1.5f;
            const bool spark = std::max({std::abs(c.r), std::abs(c.g), std::abs(c.b)}) > 4.0f * kGrey;
            count += !finite || spark || (!beside && luminance(c) < 0.5f * kGrey);
        }
    return count;
}
} // namespace

int main() {
    gfx::D3D12DeviceContext ctx;
    gfx::CommandSlotRing ring;
    Status status = Status::Ok;
    if (!ctx.initialize(gfx::DeviceContextDesc{}, status)) {
        std::printf("SKIP no D3D12 adapter\n");
        return 77;
    }
    if (!ring.initialize(ctx.device(), ctx.directQueue(), ctx.fence(), ctx.fenceEvent(), 4, status)) return 1;
    {
        pipeline::NisScaler nis;
        if (!nis.initialize(ctx.device(), ring, {kInW, kInH}, {kOutW, kOutH}, true)) {
            std::printf("FAIL NIS initialize\n");
            return 1;
        }
        struct Case { const char* name; Rgb odd; };
        // The first case is the control. The others differ only in that the odd texel's luminance is below zero.
        const Case cases[] = {
            {"control: one black texel", {0.0f, 0.0f, 0.0f}},
            {"luminance a hair below zero (saturated colour, rounded)", {-0.01f, 0.0029f, 0.0f}},
            {"clearly negative luminance (out of BT.709 red)", {-0.2f, 0.01f, 0.01f}},
        };
        for (const Case& c : cases) {
            std::vector<Rgb> out;
            if (!scale(ctx, ring, nis, c.odd, out)) {
                std::printf("FAIL %s: GPU pass did not run\n", c.name);
                ++failures;
                continue;
            }
            const unsigned bad = blanked(out);
            const Rgb& corner = out[0];
            std::printf("     %s: input luminance %.6f, blanked output pixels %u\n", c.name, luminance(c.odd), bad);
            check(std::abs(luminance(corner) - kGrey) < 0.01f, "the grey surround is scaled, not left empty");
            check(bad == 0, c.name);
        }
    }
    ring.shutdown();
    ctx.shutdown();
    return failures ? 1 : 0;
}
