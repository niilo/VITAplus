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
#include <cstddef>
#include <cstdint>
#include <optional>

namespace renderer::vulkan {

// Reserve space for several small textures. Limit extra storage to 256 KiB
// per slot and keep the exact size for large transfers.
constexpr uint32_t staging_capacity(uint32_t required) {
    return std::max(required, 256u * 1024);
}

struct StagingTail {
    std::size_t index;
    uint32_t offset;
};

// Only append to the current submission. Its buffers are consecutive in the
// ring. Reusing an earlier tail must not move the ring's allocation cursor.
template <typename Slot, std::size_t Count, typename Fence>
std::optional<StagingTail> find_staging_tail(const Slot (&slots)[Count], std::size_t newest, uint64_t serial,
    const Fence &fence, uint32_t required) {
    for (std::size_t i = 0; i < Count; ++i) {
        const std::size_t index = (newest + Count - i) % Count;
        const auto &slot = slots[index];
        if (slot.submit_serial != serial || slot.waiting_fence != fence)
            break;
        const uint64_t offset = (static_cast<uint64_t>(slot.used_so_far) + 15) & ~uint64_t{ 15 };
        if (offset + required <= slot.buffer.size)
            return StagingTail{ index, static_cast<uint32_t>(offset) };
    }
    return std::nullopt;
}

} // namespace renderer::vulkan
