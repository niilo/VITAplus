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

#include <bit>
#include <cstdint>

namespace renderer {

// Mapped streams need no byte lengths if the renderer binds every stream in place.
// Include unused attributes so that the queued stream state stays identical.
template <typename Attributes, typename Layouts>
uint32_t direct_stream_mask(const Attributes &attributes, const Layouts &layouts, uint32_t stream_count) {
    for (const auto &layout : layouts) {
        if (layout.repack)
            return 0;
    }
    uint32_t mask = 0;
    for (const auto &attribute : attributes) {
        if (attribute.streamIndex >= stream_count || attribute.streamIndex >= 32)
            return 0;
        mask |= 1u << attribute.streamIndex;
    }
    return mask;
}

template <typename Bind>
bool bind_direct_streams(uint32_t mask, bool immediate, bool snapshots_disabled, Bind bind) {
    if (!mask || !immediate || !snapshots_disabled)
        return false;
    while (mask) {
        bind(std::countr_zero(mask));
        mask &= mask - 1;
    }
    return true;
}

} // namespace renderer
