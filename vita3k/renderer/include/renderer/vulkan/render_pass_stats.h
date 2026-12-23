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

#include <array>
#include <cstddef>
#include <cstdint>

namespace renderer::vulkan {

enum class FeedbackSync {
    None,
    Ordered,
    Barrier
};

constexpr FeedbackSync feedback_sync(bool direct, bool reads_color, bool raster_order) {
    if (!direct || !reads_color)
        return FeedbackSync::None;
    return raster_order ? FeedbackSync::Ordered : FeedbackSync::Barrier;
}

enum class PassBreak {
    TargetCopy,
    OtherCopy,
    Macroblock,
    Replay,
    Interlock,
    Other,
    Count
};

struct RenderPassStats {
    uint32_t passes = 0;
    uint32_t feedback_barriers = 0;
    uint32_t ordered_fetches = 0;
    uint32_t repack_draws = 0;
    uint32_t replay_live_copies = 0;
    uint32_t replay_snapshot_copies = 0;
    uint32_t replay_reuses = 0;
    std::array<uint32_t, static_cast<std::size_t>(PassBreak::Count)> restarts{};
    PassBreak pending = PassBreak::Other;

    // Count a restart only if another pass actually starts in this recording.
    void begin_pass() {
        if (passes != 0)
            ++restarts[static_cast<std::size_t>(pending)];
        ++passes;
        pending = PassBreak::Other;
    }

    uint32_t count(PassBreak cause) const {
        return restarts[static_cast<std::size_t>(cause)];
    }
};

} // namespace renderer::vulkan
