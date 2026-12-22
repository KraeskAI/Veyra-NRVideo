// SPDX-License-Identifier: GPL-3.0-only
#include "veyra/remoteplay/StreamCapture.h"
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <format>
#include <string>

namespace veyra::remoteplay {
namespace {

std::optional<std::uint64_t> positive(const char* text, std::uint64_t maximum) {
    std::uint64_t value = 0;
    for (const char* c = text; *c; ++c) {
        if (*c < '0' || *c > '9') return {};
        value = value * 10 + static_cast<std::uint64_t>(*c - '0');
        if (value > maximum) return {};
    }
    return value ? std::optional<std::uint64_t>(value) : std::nullopt;
}

bool sameConfig(const VideoSample& a, const VideoSample& b) {
    return a.codec == b.codec && a.width == b.width && a.height == b.height && a.payload.size() == b.payload.size() &&
        std::memcmp(a.payload.data(), b.payload.data(), a.payload.size()) == 0;
}

const char* codecName(Codec codec) {
    return codec == Codec::H264 ? "h264" : codec == Codec::H265 ? "h265" : "h265_hdr";
}

} // namespace

std::optional<StreamCaptureConfig> streamCaptureConfigFrom(const std::filesystem::path& directory, const char* maxMegabytes,
                                                           const char* maxSeconds) {
    if (!directory.is_absolute()) return {};
    StreamCaptureConfig config;
    config.directory = directory;
    if (maxMegabytes && *maxMegabytes) {
        const auto value = positive(maxMegabytes, StreamCaptureConfig::HardMaxBytes >> 20);
        if (!value) return {};
        config.maxBytes = *value << 20;
    }
    if (maxSeconds && *maxSeconds) {
        const auto value = positive(maxSeconds, StreamCaptureConfig::HardMaxSeconds);
        if (!value) return {};
        config.maxSeconds = static_cast<std::uint32_t>(*value);
    }
    return config;
}

std::optional<StreamCaptureConfig> streamCaptureConfigFromEnvironment() {
#if defined(_WIN32)
    // The wide environment: a directory outside the ANSI code page must arrive intact.
    const wchar_t* directory = _wgetenv(L"VEYRA_STREAM_CAPTURE_DIR");
#else
    const char* directory = std::getenv("VEYRA_STREAM_CAPTURE_DIR");
#endif
    if (!directory) return {};
    return streamCaptureConfigFrom(std::filesystem::path(directory), std::getenv("VEYRA_STREAM_CAPTURE_MAX_MB"),
                                   std::getenv("VEYRA_STREAM_CAPTURE_MAX_SECONDS"));
}

std::unique_ptr<StreamCapture> StreamCapture::open(const StreamCaptureConfig& config) {
    if (!config.directory.is_absolute() || !config.maxBytes || config.maxBytes > StreamCaptureConfig::HardMaxBytes ||
        !config.maxSeconds || config.maxSeconds > StreamCaptureConfig::HardMaxSeconds || !config.maxQueueBytes) return {};
    std::unique_ptr<StreamCapture> capture(new StreamCapture());
    capture->config_ = config;
    std::error_code error;
    std::filesystem::create_directories(config.directory, error);
    if (error) return {};
    const auto stamp = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    for (int attempt = 0; attempt < 16 && capture->session_.empty(); ++attempt) {
        auto candidate = config.directory / std::format("rpcap-{}-{}", stamp, attempt);
        if (std::filesystem::create_directory(candidate, error)) capture->session_ = std::move(candidate);
    }
    if (capture->session_.empty()) return {};
    capture->index_.open(capture->session_ / "index.jsonl", std::ios::binary | std::ios::trunc);
    if (!capture->index_) return {};
    capture->summary_.session = capture->session_;
    capture->writer_ = std::thread([raw = capture.get()] { raw->write(); });
    return capture;
}

StreamCapture::~StreamCapture() { (void)stop(); }

void StreamCapture::enqueueLocked(Item item) {
    queuedBytes_ += item.sample.payload.size();
    acceptedBytes_ += item.sample.payload.size();
    queue_.push_back(std::move(item));
}

void StreamCapture::push(const VideoSample& sample) noexcept {
    try {
        const auto nal = inspectAnnexB(sample.payload.bytes(), sample.codec);
        std::lock_guard lock(mutex_);
        if (closed_ || !nal.valid || !sample.payload.size()) return;
        // One recording is one elementary stream: a codec or size change ends it.
        if (codec_ && (*codec_ != sample.codec || (config0_ && (config0_->width != sample.width || config0_->height != sample.height)))) {
            closed_ = true;
            summary_.stopReason = "format_changed";
            wake_.notify_one();
            return;
        }
        codec_ = sample.codec;
        if (sample.kind == SampleKind::CodecConfig) {
            if (!nal.hasConfig || nal.hasPicture) return;
            if (!config0_ || !sameConfig(*config0_, sample)) {
                config0_ = sample;
                configPending_ = true;
                waitingForIdr_ = true; // New parameter sets take effect at an IDR.
            }
            return;
        }
        if (!nal.hasPicture) return;
        if (sample.framesLost > 0 || sample.referenceRecovered) {
            // The console's own loss: the live decoder saw it too, so it is recorded and flagged, not hidden.
            ++summary_.lossEvents;
            gapPending_ = true;
        }
        if (!config0_ || (waitingForIdr_ && !nal.idr)) {
            ++summary_.skippedForIdr;
            return;
        }
        if (origin_ >= 0 && sample.arrival100ns - origin_ >= static_cast<HostTime>(config_.maxSeconds) * 10'000'000) {
            closed_ = true;
            summary_.stopReason = "time_limit";
            wake_.notify_one();
            return;
        }
        const std::uint64_t header = configPending_ ? config0_->payload.size() : 0;
        const std::uint64_t needed = header + sample.payload.size();
        if (needed > config_.maxBytes - acceptedBytes_) {
            closed_ = true;
            summary_.stopReason = "byte_limit";
            wake_.notify_one();
            return;
        }
        if (queuedBytes_ + needed > config_.maxQueueBytes) {
            ++summary_.queueDrops;
            waitingForIdr_ = true;
            gapPending_ = true;
            return;
        }
        if (origin_ < 0) origin_ = sample.arrival100ns;
        if (configPending_) {
            enqueueLocked({*config0_, false, false});
            configPending_ = false;
        }
        enqueueLocked({sample, nal.idr, gapPending_});
        waitingForIdr_ = false;
        gapPending_ = false;
        wake_.notify_one();
    } catch (...) {
        // Capture must never disturb the session that feeds it.
    }
}

void StreamCapture::write() {
    for (;;) {
        Item item;
        {
            std::unique_lock lock(mutex_);
            wake_.wait(lock, [this] { return !queue_.empty() || closed_; });
            if (queue_.empty()) return; // Only after closed_: everything accepted is on disk.
            item = std::move(queue_.front());
            queue_.pop_front();
            queuedBytes_ -= item.sample.payload.size();
            if (writeFailed_) continue;
        }
        const auto& s = item.sample;
        const bool picture = s.kind == SampleKind::AccessUnit;
        if (!stream_.is_open())
            stream_.open(session_ / (s.codec == Codec::H264 ? "stream.h264" : "stream.h265"), std::ios::binary | std::ios::trunc);
        const std::uint64_t offset = summary_.bytes;
        stream_.write(reinterpret_cast<const char*>(s.payload.data()), static_cast<std::streamsize>(s.payload.size()));
        // arrivalRel100ns is local receive time, not a console presentation timestamp.
        index_ << std::format(
            "{{\"kind\":\"{}\",\"offset\":{},\"size\":{},\"codec\":\"{}\",\"width\":{},\"height\":{},"
            "\"arrivalRel100ns\":{},\"wireFrameIndex\":{},\"framesLost\":{},\"referenceRecovered\":{},\"idr\":{},\"afterGap\":{}}}\n",
            picture ? "picture" : "config", offset, s.payload.size(), codecName(s.codec), s.width, s.height,
            picture ? s.arrival100ns - origin_ : 0,
            s.wireFrameIndex ? std::to_string(*s.wireFrameIndex) : std::string("null"),
            s.framesLost, s.referenceRecovered, item.idr, item.afterGap);
        std::lock_guard lock(mutex_);
        if (!stream_ || !index_) {
            writeFailed_ = closed_ = true;
            summary_.stopReason = "write_error";
            continue;
        }
        summary_.bytes += s.payload.size();
        if (picture) ++summary_.pictures; else ++summary_.configs;
    }
}

StreamCaptureSummary StreamCapture::stop() noexcept {
    try {
        {
            std::lock_guard lock(mutex_);
            closed_ = true;
        }
        wake_.notify_all();
        if (writer_.joinable()) writer_.join();
        if (finished_) return summary_;
        finished_ = true;
        if (summary_.stopReason.empty()) summary_.stopReason = "stopped";
        stream_.close();
        index_.close();
        std::ofstream out(session_ / "summary.json", std::ios::binary | std::ios::trunc);
        out << std::format(
            "{{\"schemaVersion\":\"VeyraStreamCapture/1\",\"videoOnly\":true,\"timestampProvenance\":\"local_arrival\","
            "\"codec\":\"{}\",\"pictures\":{},\"configs\":{},\"bytes\":{},\"queueDrops\":{},\"skippedForIdr\":{},"
            "\"lossEvents\":{},\"stopReason\":\"{}\"}}\n",
            codec_ ? codecName(*codec_) : "none", summary_.pictures, summary_.configs, summary_.bytes,
            summary_.queueDrops, summary_.skippedForIdr, summary_.lossEvents, summary_.stopReason);
    } catch (...) {
    }
    return summary_;
}

} // namespace veyra::remoteplay
