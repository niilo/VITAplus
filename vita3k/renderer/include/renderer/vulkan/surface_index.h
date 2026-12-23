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
#include <cstdint>
#include <map>
#include <optional>
#include <vector>

namespace renderer::vulkan {

enum struct SurfaceTiling {
    Linear,
    Swizzled,
    Tiled
};

// A cast destination already identifies the crop and format. The byte offset
// also distinguishes reads of different parts of a texel. Only the snapshot
// taken before replay is immutable across tiles.
struct ReplayCopy {
    std::optional<uint32_t> source_offset;

    bool reuse(std::optional<uint32_t> offset, bool same_recording, bool raw_attachment) {
        const bool same = !raw_attachment && same_recording && offset && offset == source_offset;
        source_offset = raw_attachment ? std::nullopt : offset;
        return same;
    }
};

// A texture can overlap several surfaces. Each entry stores the furthest
// end address of all surfaces up to that entry, including itself.
template <typename Surface>
class ColorSurfaceIndex {
public:
    struct Entry {
        uint32_t base;
        uint64_t max_end;
        Surface *surface;
    };

    void rebuild(const std::map<uint32_t, Surface *> &surfaces) {
        entries.clear();
        entries.reserve(surfaces.size());
        uint64_t max_end = 0;
        for (const auto &[base, surface] : surfaces) {
            max_end = std::max(max_end, static_cast<uint64_t>(base) + surface->total_bytes);
            entries.push_back({ base, max_end, surface });
        }
    }

    const Entry *find(uint32_t address, SurfaceTiling tiling, uint32_t stride) const {
        if (entries.empty() || address < entries.front().base || address >= entries.back().max_end)
            return nullptr;

        auto it = std::upper_bound(entries.begin(), entries.end(), address,
            [](uint32_t addr, const Entry &entry) { return addr < entry.base; });
        while (it != entries.begin()) {
            --it;
            if (address >= it->max_end)
                break;
            const auto &surface = *it->surface;
            if (address - it->base < surface.total_bytes && surface.tiling == tiling && surface.stride_bytes == stride)
                return &*it;
        }
        return nullptr;
    }

private:
    std::vector<Entry> entries;
};

} // namespace renderer::vulkan
