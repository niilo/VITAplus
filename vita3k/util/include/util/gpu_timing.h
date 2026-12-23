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

#include <cmath>
#include <cstdint>
#include <optional>

namespace gpu_timing {

// Android returns batches of past display times. Measure the intervals between
// distinct timestamps, independent of how often the renderer polls the driver.
class DisplayRate {
    uint64_t start_ns = 0;
    uint64_t last_ns = 0;
    uint32_t intervals = 0;
    uint32_t fps = 0;
    static constexpr uint64_t second = 1'000'000'000;

public:
    void record(uint64_t actual_ns) {
        if (actual_ns <= last_ns)
            return;
        if (!last_ns || actual_ns - last_ns > 2 * second) {
            start_ns = last_ns = actual_ns;
            intervals = fps = 0;
            return;
        }
        last_ns = actual_ns;
        ++intervals;
        const uint64_t elapsed = last_ns - start_ns;
        if (elapsed >= second) {
            fps = static_cast<uint32_t>((intervals * second + elapsed / 2) / elapsed);
            start_ns = last_ns;
            intervals = 0;
        }
    }

    // Zero means that there is no recent measurement.
    uint32_t reported_fps(uint64_t now_ns) const {
        return now_ns >= last_ns && now_ns - last_ns <= 2 * second ? fps : 0;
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

} // namespace gpu_timing
