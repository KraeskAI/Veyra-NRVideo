// SPDX-License-Identifier: GPL-3.0-only
// Opt-in Remote Play recorder: off by default, bounded, resumes at an IDR, flushes on stop.
//
//   veyra_stream_capture_tests
//   veyra_stream_capture_tests --record <annexb.h265> <dir>
//
// --record splits a real Annex-B HEVC file that carries access unit delimiters into the samples the
// Chiaki boundary delivers (parameter sets, then one access unit per picture) and records them, so the
// harness's replay of a recording can be checked without a console.
#include "veyra/remoteplay/StreamCapture.h"
#include <chrono>
#include <cstdio>
#include <iterator>
#include <string>

using namespace veyra::remoteplay;
namespace fs = std::filesystem;

namespace {

int failures = 0;
void check(bool ok, const char* label) {
    std::printf("%s %s\n", ok ? "PASS" : "FAIL", label);
    if (!ok) ++failures;
}

VideoSample sample(SampleKind kind, std::span<const std::uint8_t> bytes, Codec codec, HostTime arrival) {
    VideoSample out;
    out.generation = 1;
    out.kind = kind;
    out.codec = codec;
    out.payload = PaddedBytes::copy(bytes);
    out.width = 1920;
    out.height = 1080;
    out.arrival100ns = arrival;
    return out;
}

// H.264 Annex-B NAL headers: 7 SPS, 8 PPS, 5 IDR slice, 1 non-IDR slice.
const std::vector<std::uint8_t> kConfig{0, 0, 0, 1, 0x67, 0x64, 0x00, 0x2a, 0, 0, 0, 1, 0x68, 0xee, 0x3c, 0x80};
std::vector<std::uint8_t> picture(bool idr, std::size_t size = 100) {
    std::vector<std::uint8_t> out{0, 0, 0, 1, static_cast<std::uint8_t>(idr ? 0x65 : 0x41), 0x88};
    out.resize(size, 0x55);
    return out;
}
VideoSample config(HostTime at = 0) { return sample(SampleKind::CodecConfig, kConfig, Codec::H264, at); }
VideoSample frame(bool idr, HostTime at, std::size_t size = 100) {
    return sample(SampleKind::AccessUnit, picture(idr, size), Codec::H264, at);
}

std::string slurp(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(in), {}};
}

StreamCaptureConfig base(const fs::path& root) {
    StreamCaptureConfig c;
    c.directory = root;
    return c;
}

void unitTests(const fs::path& root) {
    check(!streamCaptureConfigFrom(fs::path(), nullptr, nullptr), "off with an empty directory");
    check(!streamCaptureConfigFrom("relative/dir", nullptr, nullptr), "off with a relative directory");
    const fs::path dir = root;
    const auto defaults = streamCaptureConfigFrom(dir, nullptr, nullptr);
    check(defaults && defaults->maxBytes == (1ull << 30) && defaults->maxSeconds == 120, "default limits");
    const auto set = streamCaptureConfigFrom(dir, "256", "30");
    check(set && set->maxBytes == (256ull << 20) && set->maxSeconds == 30, "explicit limits");
    check(!streamCaptureConfigFrom(dir, "0", nullptr) && !streamCaptureConfigFrom(dir, "4097", nullptr) &&
              !streamCaptureConfigFrom(dir, nullptr, "601") && !streamCaptureConfigFrom(dir, "1e3", nullptr),
          "invalid or excessive limits keep capture off");
    auto tooBig = base(root);
    tooBig.maxBytes = StreamCaptureConfig::HardMaxBytes + 1;
    check(!StreamCapture::open(tooBig), "open refuses a limit past the hard maximum");

    {
        auto capture = StreamCapture::open(base(root));
        check(bool(capture), "open");
        capture->push(frame(true, 10));             // no parameter sets yet
        capture->push(config());
        capture->push(frame(false, 20));            // not an IDR
        capture->push(frame(true, 30'000'000));
        capture->push(frame(false, 30'166'667));
        capture->push(config());                    // unchanged: not written twice
        capture->push(frame(false, 30'333'334));
        const auto summary = capture->stop();
        check(summary.pictures == 3 && summary.configs == 1 && summary.skippedForIdr == 2, "starts at parameter sets + IDR");
        check(summary.stopReason == "stopped", "stop reason");
        const auto stream = slurp(summary.session / "stream.h264");
        check(stream.size() == kConfig.size() + 300 && stream.size() == summary.bytes, "stream holds exactly the accepted bytes");
        check(std::equal(kConfig.begin(), kConfig.end(), reinterpret_cast<const std::uint8_t*>(stream.data())), "parameter sets lead");
        const auto index = slurp(summary.session / "index.jsonl");
        check(index.find("\"arrivalRel100ns\":0,") != std::string::npos && index.find("\"arrivalRel100ns\":166667,") != std::string::npos,
              "arrival times are relative to the first picture");
        check(slurp(summary.session / "summary.json").find("\"videoOnly\":true") != std::string::npos, "summary written");
        check(capture->stop().pictures == 3, "stop is idempotent");
    }
    {
        auto c = base(root);
        c.maxBytes = kConfig.size() + 250;
        auto capture = StreamCapture::open(c);
        capture->push(config());
        capture->push(frame(true, 0));
        capture->push(frame(false, 1));
        capture->push(frame(false, 2));             // would pass the limit
        capture->push(frame(true, 3, 10));          // stays closed
        const auto summary = capture->stop();
        check(summary.stopReason == "byte_limit" && summary.pictures == 2 && summary.bytes <= c.maxBytes, "byte limit");
    }
    {
        auto c = base(root);
        c.maxSeconds = 1;
        auto capture = StreamCapture::open(c);
        capture->push(config());
        capture->push(frame(true, 0));
        capture->push(frame(false, 9'999'999));
        capture->push(frame(false, 10'000'000));
        const auto summary = capture->stop();
        check(summary.stopReason == "time_limit" && summary.pictures == 2, "time limit");
    }
    {
        auto c = base(root);
        c.maxQueueBytes = 200;
        auto capture = StreamCapture::open(c);
        capture->push(config());
        capture->push(frame(true, 0, 100));
        capture->push(frame(false, 1, 4096));       // can never fit the queue: dropped, never blocks
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        capture->push(frame(false, 2, 50));         // references the dropped picture: skipped
        capture->push(frame(true, 3, 50));          // resumes here
        const auto summary = capture->stop();
        check(summary.queueDrops == 1 && summary.skippedForIdr == 1 && summary.pictures == 2, "queue drop resumes at an IDR");
        check(slurp(summary.session / "index.jsonl").find("\"afterGap\":true") != std::string::npos, "gap is flagged");
    }
    {
        auto capture = StreamCapture::open(base(root));
        capture->push(config());
        capture->push(frame(true, 0));
        auto lost = frame(true, 1);
        lost.framesLost = 2;
        capture->push(lost);
        const std::vector<std::uint8_t> hevcIdr{0, 0, 0, 1, 0x26, 0x01, 0xaf, 0x55};
        capture->push(sample(SampleKind::AccessUnit, hevcIdr, Codec::H265, 2));
        const auto summary = capture->stop();
        check(summary.lossEvents == 1, "console loss is recorded");
        check(summary.stopReason == "format_changed" && summary.pictures == 2, "one codec per recording");
    }
    {
        // Outside any single ANSI code page: the path must survive the environment and the file system.
        const fs::path unicode = root / L"\u9879\u76ee-\u00e9-\u0434";
#if defined(_WIN32)
        _wputenv_s(L"VEYRA_STREAM_CAPTURE_DIR", unicode.c_str());
        const auto fromEnvironment = streamCaptureConfigFromEnvironment();
        _wputenv_s(L"VEYRA_STREAM_CAPTURE_DIR", L"");
        check(fromEnvironment && fromEnvironment->directory == unicode, "Unicode directory from the environment");
        check(!streamCaptureConfigFromEnvironment(), "off when the variable is unset");
#endif
        auto capture = StreamCapture::open(base(unicode));
        check(bool(capture), "open under a Unicode directory");
        capture->push(config());
        capture->push(frame(true, 0));
        const auto summary = capture->stop();
        check(summary.pictures == 1 && fs::exists(summary.session / "summary.json"), "Unicode recording is complete");
    }
    {
        fs::path session;
        {
            auto capture = StreamCapture::open(base(root));
            capture->push(config());
            for (int i = 0; i < 200; ++i) capture->push(frame(i == 0, i, 1000));
            session = capture->stop().session;
        }
        check(fs::file_size(session / "stream.h264") == kConfig.size() + 200u * 1000u, "stop flushes the whole queue");
    }
}

// HEVC: AUD (35) starts an access unit; VPS/SPS/PPS (32..34) are the parameter sets.
int record(const fs::path& input, const fs::path& directory) {
    const auto text = slurp(input);
    const auto* data = reinterpret_cast<const std::uint8_t*>(text.data());
    std::vector<std::size_t> starts;
    for (std::size_t i = 0; i + 3 < text.size(); ++i) {
        if (data[i] || data[i + 1] || data[i + 2] != 1) continue;
        starts.push_back(i && !data[i - 1] ? i - 1 : i);
        i += 2;
    }
    auto capture = StreamCapture::open(base(directory));
    if (!capture || starts.empty()) return 2;
    std::vector<std::uint8_t> parameters, unit;
    HostTime arrival = 0;
    const auto flush = [&] {
        if (!parameters.empty()) capture->push(sample(SampleKind::CodecConfig, parameters, Codec::H265, arrival));
        if (!unit.empty()) {
            capture->push(sample(SampleKind::AccessUnit, unit, Codec::H265, arrival));
            arrival += 333'667;
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        parameters.clear();
        unit.clear();
    };
    for (std::size_t n = 0; n < starts.size(); ++n) {
        const std::size_t begin = starts[n], end = n + 1 < starts.size() ? starts[n + 1] : text.size();
        const std::size_t header = begin + (data[begin + 2] == 1 ? 3 : 4);
        if (header >= end) continue;
        const unsigned type = (data[header] >> 1) & 63u;
        if (type == 35) flush();                                   // delimiter itself is not forwarded
        else if (type >= 32 && type <= 34) parameters.insert(parameters.end(), data + begin, data + end);
        else unit.insert(unit.end(), data + begin, data + end);
    }
    flush();
    const auto summary = capture->stop();
    const auto name = summary.session.filename().u8string();
    std::printf("session=%s pictures=%llu configs=%llu drops=%llu\n", reinterpret_cast<const char*>(name.c_str()),
                static_cast<unsigned long long>(summary.pictures), static_cast<unsigned long long>(summary.configs),
                static_cast<unsigned long long>(summary.queueDrops));
    return summary.pictures ? 0 : 1;
}

} // namespace

#if defined(_WIN32)
int wmain(int argc, wchar_t** argv) {
    if (argc == 4 && std::wstring_view(argv[1]) == L"--record") return record(argv[2], fs::absolute(argv[3]));
#else
int main(int argc, char** argv) {
    if (argc == 4 && std::string_view(argv[1]) == "--record") return record(argv[2], fs::absolute(argv[3]));
#endif
    if (argc != 1) return 2;
    const auto root = fs::temp_directory_path() /
        ("veyra-stream-capture-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    fs::create_directories(root);
    unitTests(root);
    std::error_code ignored;
    fs::remove_all(root, ignored);
    std::printf("failures=%d\n", failures);
    return failures ? 1 : 0;
}
