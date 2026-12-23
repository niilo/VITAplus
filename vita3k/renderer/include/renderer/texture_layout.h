// Vita3K emulator project
// Copyright (C) 2026 Vita3K team
// Copyright (c) 2009 Benjamin Dobell, Glass Echidna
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
#include <bit>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace renderer::texture {

// Based on this: http://xen.firefly.nu/up/rearrange.c.html
// https://fgiesen.wordpress.com/2009/12/13/decoding-morton-codes/
// Thanks daniel from GXTConvert finding this out first

// Inverse of Part1By1 - "delete" all odd-indexed bits
inline uint32_t compact_one_by_one(uint32_t x) {
    x &= 0x55555555; // x = -f-e -d-c -b-a -9-8 -7-6 -5-4 -3-2 -1-0
    x = (x ^ (x >> 1)) & 0x33333333; // x = --fe --dc --ba --98 --76 --54 --32 --10
    x = (x ^ (x >> 2)) & 0x0f0f0f0f; // x = ---- fedc ---- ba98 ---- 7654 ---- 3210
    x = (x ^ (x >> 4)) & 0x00ff00ff; // x = ---- ---- fedc ba98 ---- ---- 7654 3210
    x = (x ^ (x >> 8)) & 0x0000ffff; // x = ---- ---- ---- ---- fedc ba98 7654 3210
    return x;
}

// Each aligned 4x4 square occupies 16 consecutive Morton entries. Decode
// its origin once. An entry can be a texel or a compressed texture block.
template <uint32_t Bytes>
inline void copy_morton_squares(uint8_t *dest, const uint8_t *src, uint32_t width, uint32_t height) {
    const uint32_t side = std::min(width, height);
    const uint32_t shift = std::bit_width(side) - 1;
    for (uint32_t i = 0; i < width * height; i += 16) {
        uint32_t x = compact_one_by_one(i >> 1) & (side - 1);
        uint32_t y = compact_one_by_one(i) & (side - 1);
        const uint32_t upper = (i >> (2 * shift)) << shift;
        if (width >= height)
            x |= upper;
        else
            y |= upper;

        // The two low bits of y occupy bits 0 and 2. Those of x occupy 1 and 3.
        for (uint32_t row = 0; row < 4; ++row) {
            const auto *in = src + ((row & 1) + ((row & 2) << 1)) * Bytes;
            auto *out = dest + (static_cast<std::size_t>(y + row) * width + x) * Bytes;
            std::memcpy(out, in, Bytes);
            std::memcpy(out + Bytes, in + 2 * Bytes, Bytes);
            std::memcpy(out + 2 * Bytes, in + 8 * Bytes, Bytes);
            std::memcpy(out + 3 * Bytes, in + 10 * Bytes, Bytes);
        }
        src += 16 * Bytes;
    }
}

inline bool copy_morton_texture(uint8_t *dest, const uint8_t *src, uint32_t width, uint32_t height, uint32_t bytes) {
    if (width < 4 || height < 4 || !std::has_single_bit(width) || !std::has_single_bit(height)
        || static_cast<uint64_t>(width) * height > UINT32_MAX)
        return false;
    switch (bytes) {
    case 1: copy_morton_squares<1>(dest, src, width, height); break;
    case 2: copy_morton_squares<2>(dest, src, width, height); break;
    case 4: copy_morton_squares<4>(dest, src, width, height); break;
    case 8: copy_morton_squares<8>(dest, src, width, height); break;
    case 16: copy_morton_squares<16>(dest, src, width, height); break;
    default: return false;
    }
    return true;
}

inline void copy_tiled_rows(uint8_t *dest, const uint8_t *src, uint32_t width, uint32_t height, uint32_t bytes) {
    const uint32_t tiles_per_row = (width + 31) / 32;
    for (uint32_t y = 0; y < height; ++y) {
        for (uint32_t x = 0; x < width; x += 32) {
            const std::size_t tile = (y / 32) * tiles_per_row + x / 32;
            const std::size_t offset = (tile * 1024 + (y % 32) * 32) * bytes;
            const uint32_t length = std::min(32u, width - x) * bytes;
            std::memcpy(dest, src + offset, length);
            dest += length;
        }
    }
}

} // namespace renderer::texture
