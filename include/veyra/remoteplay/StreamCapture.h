// SPDX-License-Identifier: GPL-3.0-only
// Opt-in recorder for the compressed video Remote Play hands to the decoder, for offline visual review.
//
// Compiled into the Chiaki backend only when VEYRA_ENABLE_STREAM_CAPTURE is ON, and even then it stays
// off unless VEYRA_STREAM_CAPTURE_DIR names an absolute directory for that process. It takes VideoSample
// only: no audio, controller input, credentials or network and crypto material can reach it.
//
// push() never blocks on the disk: it copies into a bounded queue that one writer thread drains. A full
// queue drops the sample and the recording resumes at the next IDR, so the stored stream stays decodable.
#pragma once
#include "Types.h"
#include <condition_variable>
#include <deque>
#include <filesystem>
#include <fstream>
#include <memory>
#include <mutex>
#include <thread>

namespace veyra::remoteplay {

struct StreamCaptureConfig {
    static constexpr std::uint64_t HardMaxBytes = 4ull << 30;
    static constexpr std::uint32_t HardMaxSeconds = 600;
    std::filesystem::path directory;              // Parent; every recording gets its own new subdirectory.
    std::uint64_t maxBytes = 1ull << 30;          // Stream payload on disk.
    std::uint32_t maxSeconds = 120;               // From the first recorded picture.
    std::uint64_t maxQueueBytes = 32ull << 20;    // Memory held for a slow disk.
};

// VEYRA_STREAM_CAPTURE_DIR, optional VEYRA_STREAM_CAPTURE_MAX_MB and VEYRA_STREAM_CAPTURE_MAX_SECONDS.
// Empty result (capture off) without an absolute directory or with a limit outside the hard maxima.
std::optional<StreamCaptureConfig> streamCaptureConfigFrom(const std::filesystem::path& directory, const char* maxMegabytes,
                                                           const char* maxSeconds);
std::optional<StreamCaptureConfig> streamCaptureConfigFromEnvironment();

struct StreamCaptureSummary {
    std::filesystem::path session;                // Holds stream.h264|h265, index.jsonl, summary.json.
    std::uint64_t pictures = 0, configs = 0, bytes = 0, queueDrops = 0, skippedForIdr = 0, lossEvents = 0;
    std::string stopReason;                       // "stopped", "byte_limit", "time_limit", "format_changed", "write_error".
};

class StreamCapture {
public:
    // Null when the session directory or its files cannot be created.
    static std::unique_ptr<StreamCapture> open(const StreamCaptureConfig& config);
    ~StreamCapture();
    StreamCapture(const StreamCapture&) = delete;
    StreamCapture& operator=(const StreamCapture&) = delete;

    void push(const VideoSample& sample) noexcept;
    StreamCaptureSummary stop() noexcept;         // Drains the queue and writes summary.json. Idempotent.

private:
    StreamCapture() = default;
    struct Item { VideoSample sample; bool idr = false; bool afterGap = false; };
    void write();
    void enqueueLocked(Item item);

    StreamCaptureConfig config_;
    std::ofstream stream_, index_;
    std::filesystem::path session_;
    std::mutex mutex_;
    std::condition_variable wake_;
    std::deque<Item> queue_;
    std::thread writer_;
    std::uint64_t queuedBytes_ = 0, acceptedBytes_ = 0;
    std::optional<VideoSample> config0_;          // Latest parameter sets, written ahead of the next IDR.
    bool configPending_ = false, waitingForIdr_ = true, gapPending_ = false, closed_ = false, finished_ = false;
    bool writeFailed_ = false;
    std::optional<Codec> codec_;
    HostTime origin_ = -1;
    StreamCaptureSummary summary_;
};

} // namespace veyra::remoteplay
