// Vita3K emulator project
// Copyright (C) 2026 Vita3K team
//
// This program is free software; you can redistribute it and/or modify
// it under the terms of the GNU General Public License as published by
// the Free Software Foundation; either version 2 of the License, or
// (at your option) any later version.
//
// This program is distributed in the hope that it will be useful,
// but WITHOUT ANY WARRANTY; without even the implied warranty of
// MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
// GNU General Public License for more details.
//
// You should have received a copy of the GNU General Public License along
// with this program; if not, write to the Free Software Foundation, Inc.,
// 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA.

#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <optional>

namespace gpu_timing {

struct FrameRateStats {
    uint32_t fps = 0;
    uint32_t avg_fps = 0;
    uint32_t min_fps = 0;
    uint32_t max_fps = 0;
    uint32_t ms_per_frame = 0;
    uint64_t sample_id = 0;
    bool estimated = false;

    bool operator==(const FrameRateStats &) const = default;
};

// Android returns batches of past display times. Measure the intervals between
// distinct timestamps, independent of how often the renderer polls the driver.
class DisplayRate {
    uint64_t start_ns = 0;
    uint64_t last_ns = 0;
    uint32_t intervals = 0;
    FrameRateStats stats;
    std::array<uint32_t, 20> history{};
    std::size_t count = 0;
    std::size_t next = 0;
    static constexpr uint64_t second = 1'000'000'000;

public:
    void record(uint64_t actual_ns) {
        if (actual_ns <= last_ns)
            return;
        if (!last_ns || actual_ns - last_ns > 2 * second) {
            *this = {};
            start_ns = last_ns = actual_ns;
            return;
        }
        last_ns = actual_ns;
        ++intervals;
        const uint64_t elapsed = last_ns - start_ns;
        if (elapsed >= second) {
            stats.fps = static_cast<uint32_t>((intervals * second + elapsed / 2) / elapsed);
            const uint64_t frame_ns = elapsed / intervals;
            stats.ms_per_frame = static_cast<uint32_t>((frame_ns + 500'000) / 1'000'000);
            stats.sample_id = last_ns;
            history[next] = stats.fps;
            next = (next + 1) % history.size();
            count = std::min(count + 1, history.size());
            stats.min_fps = stats.max_fps = stats.fps;
            uint64_t sum = 0;
            for (std::size_t i = 0; i < count; ++i) {
                stats.min_fps = std::min(stats.min_fps, history[i]);
                stats.max_fps = std::max(stats.max_fps, history[i]);
                sum += history[i];
            }
            stats.avg_fps = static_cast<uint32_t>((sum + count / 2) / count);
            start_ns = last_ns;
            intervals = 0;
        }
    }

    FrameRateStats reported_stats(uint64_t now_ns) const {
        return now_ns >= last_ns && now_ns - last_ns <= 2 * second ? stats : FrameRateStats{};
    }
};

struct PresentationRates {
    DisplayRate displayed;
    DisplayRate submitted;

    FrameRateStats reported_stats(uint64_t now_ns) const {
        auto stats = displayed.reported_stats(now_ns);
        if (!stats.fps) {
            // A successful FIFO present can still be waiting for the display.
            stats = submitted.reported_stats(now_ns);
            stats.estimated = stats.fps != 0;
        }
        return stats;
    }
};

// Vulkan timestamps wrap at the queue family's timestampValidBits. The
// interval must be shorter than one counter period to be unambiguous.
inline std::optional<double> elapsed_us(uint64_t start, uint64_t end, uint32_t valid_bits, double period_ns) {
    if (valid_bits == 0 || valid_bits > 64 || !std::isfinite(period_ns) || period_ns <= 0)
        return std::nullopt;
    const uint64_t mask = valid_bits == 64 ? ~uint64_t{ 0 } : (uint64_t{ 1 } << valid_bits) - 1;
    return static_cast<double>((end - start) & mask) * period_ns / 1000.0;
}

// Sample the intermediate timestamps once every eight frames. All recordings
// still have start and end timestamps, even on frames without phase timings.
constexpr uint32_t phase_query_count = 5;
constexpr uint32_t queries_per_segment(uint64_t frame) {
    return frame % 8 == 0 ? phase_query_count : 2;
}

struct Timestamp {
    uint64_t ticks;
    uint64_t available;
};

inline std::optional<std::array<double, 4>> phase_times_us(const Timestamp *timestamps, uint32_t bits, double period_ns) {
    std::array<double, 4> phases{};
    if (!timestamps[0].available)
        return std::nullopt;
    double previous = 0;
    for (std::size_t i = 0; i < phases.size(); ++i) {
        if (!timestamps[i + 1].available)
            return std::nullopt;
        const auto elapsed = elapsed_us(timestamps[0].ticks, timestamps[i + 1].ticks, bits, period_ns);
        if (!elapsed || *elapsed < previous)
            return std::nullopt;
        phases[i] = *elapsed - previous;
        previous = *elapsed;
    }
    return phases;
}

} // namespace gpu_timing
