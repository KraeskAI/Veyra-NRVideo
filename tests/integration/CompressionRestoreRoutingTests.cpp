#include "veyra/pipeline/EnhanceGraph.h"
#include "veyra/engine/GraphDescription.h"
#include "veyra/gfx/D3D12DeviceContext.h"
#include "veyra/gfx/CommandSlotRing.h"
#include "veyra/sink/ImageExportSink.h"
#include "veyra/RuntimePaths.h"
#include "veyra/Log.h"
#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <string>
#include <vector>
extern "C" {
#include <libavutil/frame.h>
#include <libavutil/pixfmt.h>
}

// Compression restoration must reach whatever consumes the picture ahead of SR: the single NIS pass, both passes of a
// mixed double SR with a real reduction, and the monitor-reduced preview without SR (audit f8e7bafa, finding F2).
// The assertions are on output pixels: the restored run must differ from the unrestored run on a block-edge fixture,
// must not change a flat field, and the unrestored run must reproduce itself, so a difference can only come from the stage.
// Readbacks are restricted to this test; these are not playback timings.
using namespace veyra;

namespace {
struct Case {
    const char* name;
    bool sr;
    bool dual;
    unsigned width, height;
    pipeline::Extent baseCap;
};

void fill(AVFrame* frame, bool flat) {
    const int w = frame->width, h = frame->height;
    for (int y = 0; y < h; ++y) {
        for (int x = 0; x < w; ++x) {
            auto* p = frame->data[0] + size_t(y) * frame->linesize[0] + size_t(x) * 4;
            int value = 128;
            if (!flat) {
                const int gradient = 60 + x * 100 / w;
                const int block = ((x / 8 + y / 8) % 2) ? 5 : -5;
                const int edge = x > w / 2 ? 70 : 0;
                const int ringing = (std::abs(x - w / 2) < 6 && (x + y) % 3 == 0) ? ((x % 2) ? 9 : -9) : 0;
                value = std::clamp(gradient + block + edge + ringing, 0, 255);
            }
            p[0] = uint8_t(value);
            p[1] = uint8_t(value);
            p[2] = uint8_t(std::clamp(value + 8, 0, 255));
            p[3] = 255;
        }
    }
}

struct Difference {
    uint64_t changed = 0;
    int maxStep = 0;
    bool comparable = false;
};
Difference difference(const sink::RgbaImage& a, const sink::RgbaImage& b) {
    Difference d;
    if (!a.width || !a.height || a.width != b.width || a.height != b.height || a.pixels.size() != b.pixels.size()) return d;
    d.comparable = true;
    for (size_t i = 0; i < a.pixels.size(); ++i) {
        if (i % 4 == 3) continue;
        const int step = std::abs(int(a.pixels[i]) - int(b.pixels[i]));
        d.changed += step != 0;
        d.maxStep = std::max(d.maxStep, step);
    }
    return d;
}

bool render(gfx::D3D12DeviceContext& ctx, gfx::CommandSlotRing& ring, const Case& test, bool restore, bool flat,
            bool& graphRestores, sink::RgbaImage& image) {
    engine::EnhancementSettings settings;
    settings.nr = false;
    settings.sr = test.sr;
    settings.multiplier = 1;
    settings.videoSrQuality = engine::kVideoSrNis;
    settings.srTarget = pipeline::SrTarget::Qhd;
    settings.srMotion = engine::MotionSource::Zero;
    if (test.dual) {
        settings.dualSrEnabled = true;
        settings.dualSrQuality = engine::kVideoSrNis;
        settings.dualSrTarget = pipeline::SrTarget::Qhd;
        settings.srPrescale = pipeline::SrPrescale::P720;
    }
    settings.compressionRestore = restore;
    settings.compressionRestoreStrength = 1.0f;
    engine::StageRequest request;
    request.sr = test.sr;
    request.width = test.width;
    request.height = test.height;
    request.amdAdapter = true;
    request.nvidiaAdapter = false;
    request.baseCap = test.baseCap;
    pipeline::EnhanceGraphDesc desc;
    engine::describeStages(request, settings, desc);
    desc.rgbInput = true;
    desc.runtimeAbsPath = runtime::localRuntimeDirectory().wstring();
    graphRestores = desc.compressionRestore;
    if (restore != desc.compressionRestore) {
        std::cout << "ROUTING_CASE name=" << test.name << " description does not match the request restore=" << restore << std::endl;
        return false;
    }
    if (test.dual != desc.dualSr || test.sr != desc.enableSr || (test.baseCap.valid() && !desc.previewDisplayReduced)) {
        std::cout << "ROUTING_CASE name=" << test.name << " description is not the intended route dual=" << desc.dualSr
                  << " sr=" << desc.enableSr << " reduced=" << desc.previewDisplayReduced << std::endl;
        return false;
    }
    pipeline::EnhanceGraph graph(ctx, ring);
    if (!graph.initialize(desc) || !graph.createViews()) return false;
    AVFrame* frame = av_frame_alloc();
    frame->format = AV_PIX_FMT_RGBA;
    frame->width = int(request.width);
    frame->height = int(request.height);
    if (av_frame_get_buffer(frame, 32) < 0) {
        av_frame_free(&frame);
        return false;
    }
    fill(frame, flat);
    frame->color_range = AVCOL_RANGE_JPEG;
    frame->colorspace = AVCOL_SPC_RGB;
    pipeline::EnhanceGraph::FrameOutputs out;
    bool passed = true;
    for (unsigned i = 0; i < 3 && passed; ++i) {
        out = {};
        passed = graph.process(frame, i * 33.333333, i == 0, out, i + 1) && ring.waitIdle();
    }
    if (passed) passed = sink::readRgba8(ctx, ring, graph.videoFrameResource(out.videoSlot), image);
    out = {};
    ring.drainQueue();
    graph.shutdown();
    av_frame_free(&frame);
    return passed;
}
}

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    const std::filesystem::path directory = argv[1];
    std::filesystem::create_directories(directory);
    Logger::instance().openFile((directory / L"engine.log").wstring());
    gfx::D3D12DeviceContext ctx;
    gfx::CommandSlotRing ring;
    Status status;
    gfx::DeviceContextDesc device;
    if (!ctx.initialize(device, status) || !ring.initialize(ctx.device(), ctx.directQueue(), ctx.fence(), ctx.fenceEvent(), 4, status)) return 2;
    const std::vector<Case> cases{
        {"single-nis", true, false, 1280, 720, {}},
        {"mixed-double-nis-reduction", true, true, 1280, 720, {}},
        {"sr-off-reduced-preview", false, false, 1280, 720, {640, 360}},
        {"sr-off-same-size", false, false, 1280, 720, {}},
    };
    bool ok = true;
    for (const auto& test : cases) {
        sink::RgbaImage off, offAgain, on, flatOff, flatOn;
        bool unused = false, restores = false;
        bool passed = render(ctx, ring, test, false, false, unused, off) && render(ctx, ring, test, false, false, unused, offAgain) &&
                      render(ctx, ring, test, true, false, restores, on) && render(ctx, ring, test, false, true, unused, flatOff) &&
                      render(ctx, ring, test, true, true, unused, flatOn);
        const auto repeat = passed ? difference(off, offAgain) : Difference{};
        const auto effect = passed ? difference(off, on) : Difference{};
        const auto flat = passed ? difference(flatOff, flatOn) : Difference{};
        const bool reproducible = repeat.comparable && repeat.changed == 0;
        const bool restored = effect.comparable && effect.changed > 1000;
        const bool flatKept = flat.comparable && flat.maxStep <= 1;
        const bool caseOk = passed && restores && reproducible && restored && flatKept;
        std::cout << "ROUTING_CASE name=" << test.name << " rendered=" << passed << " graphRestores=" << restores
                  << " reproducible=" << reproducible << " blockEdgeChannelsChanged=" << effect.changed
                  << " flatMaxStep=" << flat.maxStep << " passed=" << caseOk << std::endl;
        ok = ok && caseOk;
    }
    ring.shutdown();
    ctx.shutdown();
    std::cout << "ROUTING_RESULT passed=" << ok << std::endl;
    return ok ? 0 : 1;
}
