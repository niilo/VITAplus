// Vita3K emulator project
// Copyright (C) 2026 Vita3K team
//
// This program is free software; you can redistribute it and/or modify
// it under the terms of the GNU General Public License as published by
// the Free Software Foundation; either version 3 of the License, or
// (at your option) any later version.
//
// This program is distributed in the hope that it will be useful,
// but WITHOUT ANY WARRANTY; without even the implied warranty of
// MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
// GNU General Public License for more details.
//
// You should have received a copy of the GNU General Public License
// along with this program.  If not, see <http://www.gnu.org/licenses/>.

#include <util/fs.h>
#include <util/gpu_timing.h>
#include <util/perf_log.h>

#include <gtest/gtest.h>

#include <chrono>
#include <fstream>
#include <limits>
#include <string>
#include <thread>

namespace {

// A folder that goes away when the test ends.
struct TempDir {
    fs::path path;
    explicit TempDir(const char *name) {
        path = fs::temp_directory_path() / (std::string("perf_log_test_") + name);
        fs::remove_all(path);
        fs::create_directories(path);
    }
    ~TempDir() { fs::remove_all(path); }

    fs::path file(const std::string &channel) const {
        return path / (channel + ".csv");
    }

    // The lines of a channel, without the header and without empty lines.
    std::vector<std::string> lines(const std::string &channel) const {
        std::vector<std::string> out;
        std::ifstream f(file(channel).string());
        if (!f)
            return out;
        std::string line;
        std::getline(f, line); // the header
        while (std::getline(f, line)) {
            if (!line.empty())
                out.push_back(line);
        }
        return out;
    }
};

// The writer thread flushes once per second, so a test that wants to read a
// file stops the log first. stop() flushes what is left.
void finish(const TempDir &dir) {
    perf_log::stop();
    (void)dir;
}

} // namespace

// A write before start() is dropped, and no file appears. This is the state
// the emulator is in for its whole life when the setting is off.
TEST(PerfLog, WriteBeforeStartIsDropped) {
    const TempDir dir("before_start");
    ASSERT_FALSE(perf_log::enabled());
    perf_log::write("frames", "steady_us,title_id", "1,PCSA00000");
    finish(dir);
    EXPECT_FALSE(fs::exists(dir.file("frames")));
}

// start() truncates, so each game start gets a fresh file.
TEST(PerfLog, StartTruncatesTheChannel) {
    const TempDir dir("truncate");
    perf_log::start(dir.path);
    perf_log::write("frames", "steady_us,title_id", "1,PCSA00000");
    finish(dir);
    ASSERT_EQ(dir.lines("frames").size(), 1);

    perf_log::start(dir.path);
    perf_log::write("frames", "steady_us,title_id", "2,PCSA00000");
    finish(dir);
    const auto lines = dir.lines("frames");
    ASSERT_EQ(lines.size(), 1);
    EXPECT_EQ(lines[0], "2,PCSA00000");
}

// Each channel is one file with its own header.
TEST(PerfLog, EachChannelHasItsOwnFileAndHeader) {
    const TempDir dir("channels");
    perf_log::start(dir.path);
    perf_log::write("frames", "steady_us,title_id", "10,PCSA00029");
    perf_log::write("presents", "steady_us,result", "11,0");
    perf_log::write("scenes", "steady_us,draws,record_us", "12,3,8000");
    finish(dir);

    ASSERT_EQ(dir.lines("frames").size(), 1);
    ASSERT_EQ(dir.lines("presents").size(), 1);
    ASSERT_EQ(dir.lines("scenes").size(), 1);
    EXPECT_EQ(dir.lines("frames")[0], "10,PCSA00029");
    EXPECT_EQ(dir.lines("presents")[0], "11,0");
    EXPECT_EQ(dir.lines("scenes")[0], "12,3,8000");

    std::ifstream f(dir.file("scenes").string());
    std::string header;
    std::getline(f, header);
    EXPECT_EQ(header, "steady_us,draws,record_us");
}

// stop() flushes what is still in memory, so nothing is lost at the end of a
// run. This is what the reader of the CSV files depends on.
TEST(PerfLog, StopFlushesWhatIsLeft) {
    const TempDir dir("flush");
    perf_log::start(dir.path);
    for (int i = 0; i < 100; i++)
        perf_log::write("frames", "steady_us,title_id", std::to_string(i) + ",PCSA00029");
    finish(dir);
    const auto lines = dir.lines("frames");
    ASSERT_EQ(lines.size(), 100);
    EXPECT_EQ(lines.front(), "0,PCSA00029");
    EXPECT_EQ(lines.back(), "99,PCSA00029");
}

TEST(PerfLog, BackgroundFlushAndStopPreserveOrderAcrossBatches) {
    const TempDir dir("batches");
    perf_log::start(dir.path);
    perf_log::write("frames", "steady_us,title_id", "1,PCSA00107");
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (dir.lines("frames").empty() && std::chrono::steady_clock::now() < deadline)
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    EXPECT_EQ(dir.lines("frames").size(), 1);
    perf_log::write("frames", "steady_us,title_id", "2,PCSA00107");
    perf_log::write("display", "steady_us,present_id", "3,1");
    finish(dir);
    EXPECT_EQ(dir.lines("frames"), (std::vector<std::string>{ "1,PCSA00107", "2,PCSA00107" }));
    EXPECT_EQ(dir.lines("display"), (std::vector<std::string>{ "3,1" }));
}

// stop() when the log was never on must not build the State object, because
// its destructor would then run at process exit. This is the off path.
TEST(PerfLog, StopWhileOffDoesNothing) {
    const TempDir dir("off");
    perf_log::stop();
    perf_log::stop();
    EXPECT_FALSE(perf_log::enabled());
    // Nothing was written, so the folder the log would use stays empty.
    for (const auto &entry : fs::directory_iterator(dir.path))
        EXPECT_TRUE(entry.is_directory());
}

// start() twice keeps one writer thread and one file, and the second start
// discards what the first one had.
TEST(PerfLog, StartTwiceKeepsOneChannel) {
    const TempDir dir("twice");
    perf_log::start(dir.path);
    perf_log::write("frames", "steady_us,title_id", "1,PCSA00029");
    perf_log::start(dir.path);
    perf_log::write("frames", "steady_us,title_id", "2,PCSA00029");
    EXPECT_TRUE(perf_log::enabled());
    finish(dir);
    const auto lines = dir.lines("frames");
    ASSERT_EQ(lines.size(), 1);
    EXPECT_EQ(lines[0], "2,PCSA00029");
}

// now_us() has to advance, or every timestamp in the CSV files is the same.
TEST(PerfLog, NowUsAdvances) {
    const int64_t first = perf_log::now_us();
    EXPECT_GT(first, 0);
    EXPECT_GE(perf_log::now_us(), first);
}

TEST(GpuTiming, ConvertsTicksToMicroseconds) {
    ASSERT_TRUE(gpu_timing::elapsed_us(100, 500, 64, 2.5));
    EXPECT_DOUBLE_EQ(*gpu_timing::elapsed_us(100, 500, 64, 2.5), 1.0);
}

TEST(GpuTiming, HandlesCounterWrapAndUnusedHighBits) {
    EXPECT_DOUBLE_EQ(*gpu_timing::elapsed_us(0xfffffa, 4, 24, 1000), 10);
    EXPECT_DOUBLE_EQ(*gpu_timing::elapsed_us(0xaffffffa, 0xb0000004, 24, 1000), 10);
    EXPECT_DOUBLE_EQ(*gpu_timing::elapsed_us(~uint64_t{ 0 } - 5, 4, 64, 1000), 10);
}

TEST(GpuTiming, UnsupportedTimingIsNotZeroTime) {
    EXPECT_FALSE(gpu_timing::elapsed_us(0, 1, 0, 1));
    EXPECT_FALSE(gpu_timing::elapsed_us(0, 1, 65, 1));
    EXPECT_FALSE(gpu_timing::elapsed_us(0, 1, 64, 0));
    EXPECT_FALSE(gpu_timing::elapsed_us(0, 1, 64, -1));
    EXPECT_FALSE(gpu_timing::elapsed_us(0, 1, 64, std::numeric_limits<double>::quiet_NaN()));
}

TEST(GpuTiming, SamplesWholeFramesAndKeepsTotalQueries) {
    for (uint64_t frame = 1; frame <= 24; ++frame) {
        const uint32_t count = gpu_timing::queries_per_segment(frame);
        EXPECT_EQ(count, frame % 8 == 0 ? 5u : 2u);
    }
}

TEST(GpuTiming, SplitsAtPassAndCopyBoundariesAcrossWrap) {
    const gpu_timing::Timestamp times[] = { { 250, 1 }, { 253, 1 }, { 6, 1 }, { 6, 1 }, { 10, 1 } };
    const auto phases = gpu_timing::phase_times_us(times, 8, 1000);
    ASSERT_TRUE(phases);
    EXPECT_EQ(*phases, (std::array<double, 4>{ 3, 9, 0, 4 }));
}

TEST(GpuTiming, RejectsIncompleteOrUnorderedPhaseTimes) {
    gpu_timing::Timestamp times[] = { { 0, 1 }, { 2, 1 }, { 5, 1 }, { 6, 1 }, { 10, 1 } };
    for (auto &timestamp : times) {
        timestamp.available = 0;
        EXPECT_FALSE(gpu_timing::phase_times_us(times, 64, 1000));
        timestamp.available = 1;
    }
    EXPECT_FALSE(gpu_timing::phase_times_us(times, 64, 0));
    times[2].ticks = 8;
    EXPECT_FALSE(gpu_timing::phase_times_us(times, 64, 1000));
}

TEST(DisplayRate, CountsDisplayTimesIndependentlyOfGuestFrames) {
    for (const uint32_t rate : { 15u, 30u, 60u }) {
        gpu_timing::DisplayRate display;
        constexpr uint64_t start = 43'470'166'382'000;
        EXPECT_EQ(display.reported_stats(start).fps, 0);
        for (uint32_t i = 0; i <= rate; ++i) {
            const auto time = start + i * 1'000'000'000ULL / rate;
            display.record(time);
            display.record(0);
            display.record(time);
            display.record(time - 1);
        }
        EXPECT_EQ(display.reported_stats(start + 1'200'000'000).fps, rate);
    }
}

TEST(DisplayRate, DiscardsStaleSamplesAfterPause) {
    gpu_timing::DisplayRate display;
    for (uint64_t t = 1'000'000'000; t <= 2'000'000'000; t += 50'000'000)
        display.record(t);
    EXPECT_EQ(display.reported_stats(2'100'000'000).fps, 20);
    EXPECT_EQ(display.reported_stats(5'000'000'000).fps, 0);
    display.record(5'000'000'000);
    EXPECT_EQ(display.reported_stats(5'100'000'000).fps, 0);
    for (uint64_t t = 5'100'000'000; t <= 6'000'000'000; t += 100'000'000)
        display.record(t);
    EXPECT_EQ(display.reported_stats(6'000'000'000).fps, 10);
    EXPECT_EQ(display.reported_stats(6'000'000'000).max_fps, 10);
}

TEST(PresentationRates, PrefersActualDisplaysAndEstimatesWhenTimingIsMissing) {
    gpu_timing::PresentationRates rates;
    constexpr uint64_t second = 1'000'000'000;
    EXPECT_EQ(rates.reported_stats(second), gpu_timing::FrameRateStats{});

    for (uint64_t i = 0; i <= 30; ++i)
        rates.submitted.record(second + i * second / 30);
    auto stats = rates.reported_stats(2 * second);
    EXPECT_TRUE(stats.estimated);
    EXPECT_EQ(stats.fps, 30);
    EXPECT_EQ(stats.ms_per_frame, 33);

    for (uint64_t i = 0; i <= 15; ++i)
        rates.displayed.record(second + i * second / 15);
    stats = rates.reported_stats(2 * second);
    EXPECT_FALSE(stats.estimated);
    EXPECT_EQ(stats.fps, 15);
    EXPECT_EQ(stats.ms_per_frame, 67);
    EXPECT_EQ(stats.min_fps, 15);
    EXPECT_EQ(stats.avg_fps, 15);
    EXPECT_EQ(stats.max_fps, 15);

    for (uint64_t i = 1; i <= 90; ++i)
        rates.submitted.record(2 * second + i * second / 30);
    stats = rates.reported_stats(5 * second);
    EXPECT_TRUE(stats.estimated);
    EXPECT_EQ(stats.fps, 30);
    EXPECT_EQ(rates.reported_stats(8 * second), gpu_timing::FrameRateStats{});
}

TEST(DisplayRate, KeepsOnlyTheLastTwentyCompletedSamples) {
    gpu_timing::DisplayRate display;
    constexpr uint64_t second = 1'000'000'000;
    for (uint64_t i = 0; i <= 10; ++i)
        display.record(second + i * second / 10);
    for (uint64_t i = 1; i <= 30; ++i)
        display.record(2 * second + i * second / 30);
    const auto stats = display.reported_stats(3 * second);
    EXPECT_EQ(stats.min_fps, 10);
    EXPECT_EQ(stats.avg_fps, 20);
    EXPECT_EQ(stats.max_fps, 30);

    for (uint64_t i = 1; i <= 19 * 30; ++i)
        display.record(3 * second + i * second / 30);
    const auto recent = display.reported_stats(22 * second);
    EXPECT_EQ(recent.min_fps, 30);
    EXPECT_EQ(recent.avg_fps, 30);
    EXPECT_EQ(recent.max_fps, 30);
    EXPECT_NE(recent.sample_id, stats.sample_id);
}
