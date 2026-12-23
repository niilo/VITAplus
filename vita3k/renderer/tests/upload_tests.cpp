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

#include <renderer/texture_layout.h>
#include <renderer/vulkan/texture_staging.h>
#include <threads/queue.h>

#include <gtest/gtest.h>

#include <algorithm>
#include <cstdint>
#include <random>
#include <vector>

namespace {

// Interleave coordinates a bit at a time, independently of the block copier.
uint32_t morton_index(uint32_t x, uint32_t y, uint32_t width, uint32_t height) {
    uint32_t result = 0;
    uint32_t shift = 0;
    while (width > 1 || height > 1) {
        if (height > 1) {
            result |= (y & 1) << shift++;
            y >>= 1;
            height >>= 1;
        }
        if (width > 1) {
            result |= (x & 1) << shift++;
            x >>= 1;
            width >>= 1;
        }
    }
    return result;
}

TEST(TextureLayout, MortonSquaresMatchIndividualTexelsAndCompressedBlocks) {
    std::mt19937 random(17);
    for (uint32_t width : { 4u, 8u, 32u, 128u }) {
        for (uint32_t height : { 4u, 8u, 16u, 64u, 256u }) {
            for (uint32_t bytes : { 1u, 2u, 4u, 8u, 16u }) {
                std::vector<uint8_t> source(width * height * bytes + 1);
                std::generate(source.begin(), source.end(), [&] { return static_cast<uint8_t>(random()); });
                std::vector<uint8_t> expected(width * height * bytes + 2, 0xab);
                auto actual = expected;
                for (uint32_t y = 0; y < height; ++y) {
                    for (uint32_t x = 0; x < width; ++x) {
                        auto offset = morton_index(x, y, width, height);
                        std::memcpy(expected.data() + 1 + (y * width + x) * bytes, source.data() + 1 + offset * bytes, bytes);
                    }
                }
                ASSERT_TRUE(renderer::texture::copy_morton_texture(actual.data() + 1, source.data() + 1, width, height, bytes));
                ASSERT_EQ(actual, expected) << width << "x" << height << " at " << bytes << " bytes";
            }
        }
    }
}

TEST(TextureLayout, UnsupportedSizesLeaveDestinationForScalarFallback) {
    uint8_t sentinel = 42;
    for (uint32_t width : { 0u, 1u, 2u, 3u, 12u })
        EXPECT_FALSE(renderer::texture::copy_morton_texture(&sentinel, nullptr, width, 16, 4));
    for (uint32_t bytes : { 0u, 3u, 6u, 12u })
        EXPECT_FALSE(renderer::texture::copy_morton_texture(&sentinel, nullptr, 16, 16, bytes));
    EXPECT_FALSE(renderer::texture::copy_morton_texture(&sentinel, nullptr, 65536, 65536, 4));
    EXPECT_EQ(sentinel, 42);
}

TEST(TextureLayout, TiledRowsIncludePartialTilesAndLeavePaddingAlone) {
    std::mt19937 random(18);
    for (uint32_t width : { 1u, 31u, 32u, 33u, 127u }) {
        for (uint32_t height : { 3u, 32u, 63u }) {
            for (uint32_t bytes : { 1u, 2u, 3u, 4u, 8u, 16u }) {
                const uint32_t columns = (width + 31) / 32;
                std::vector<uint8_t> source(columns * ((height + 31) / 32) * 1024 * bytes);
                std::generate(source.begin(), source.end(), [&] { return static_cast<uint8_t>(random()); });
                std::vector<uint8_t> expected(width * height * bytes + 2, 0xab);
                auto actual = expected;
                for (uint32_t y = 0; y < height; ++y) {
                    for (uint32_t x = 0; x < width; ++x) {
                        const auto tile = (y >> 5) * columns + (x >> 5);
                        const auto offset = tile * 1024 + (y & 31) * 32 + (x & 31);
                        std::memcpy(expected.data() + 1 + (y * width + x) * bytes, source.data() + offset * bytes, bytes);
                    }
                }
                renderer::texture::copy_tiled_rows(actual.data() + 1, source.data(), width, height, bytes);
                ASSERT_EQ(actual, expected);
            }
        }
    }
}

struct Slot {
    struct {
        uint64_t size;
    } buffer;
    uint32_t used_so_far;
    uint64_t submit_serial;
    uint32_t waiting_fence;
};

TEST(TextureStaging, ReusesOnlyAlignedSpaceFromTheCurrentSubmission) {
    using renderer::vulkan::find_staging_tail;
    const Slot slots[] = { { { 256 }, 241, 7, 3 }, { { 512 }, 32, 6, 2 }, { { 256 }, 129, 7, 3 } };
    const auto tail = find_staging_tail(slots, 0, 7, 3u, 112);
    ASSERT_TRUE(tail);
    EXPECT_EQ(tail->index, 2u);
    EXPECT_EQ(tail->offset, 144u);
    EXPECT_FALSE(find_staging_tail(slots, 0, 7, 3u, 113));
    EXPECT_FALSE(find_staging_tail(slots, 0, 6, 3u, 1));
    EXPECT_FALSE(find_staging_tail(slots, 0, 7, 4u, 1));
}

TEST(TextureStaging, FullRingCannotWrapOffsetOrOverwriteData) {
    const Slot slots[] = { { { UINT32_MAX }, UINT32_MAX - 2, 9, 5 }, { { 64 }, 64, 9, 5 } };
    EXPECT_FALSE(renderer::vulkan::find_staging_tail(slots, 1, 9, 5u, 16));
    EXPECT_EQ(renderer::vulkan::staging_capacity(32), 256u * 1024);
    EXPECT_EQ(renderer::vulkan::staging_capacity(1024 * 1024), 1024u * 1024);
}

TEST(TextureStaging, FillsAllEarlierSlotsBeforeRecyclingTheOldest) {
    using renderer::vulkan::find_staging_tail;
    constexpr uint32_t large = 192 * 1024;
    constexpr uint32_t small = 64 * 1024;
    Slot slots[16]{};
    for (auto &slot : slots)
        slot = { { renderer::vulkan::staging_capacity(large) }, large, 42, 3 };

    // The newest slot is 2. A small transfer fits in each of the 16 slots.
    for (std::size_t i = 0; i < 16; ++i) {
        const auto tail = find_staging_tail(slots, 2, 42, 3u, small);
        ASSERT_TRUE(tail);
        EXPECT_EQ(tail->index, (2 + 16 - i) % 16);
        EXPECT_EQ(tail->offset, large);
        slots[tail->index].used_so_far = tail->offset + small;
    }
    EXPECT_FALSE(find_staging_tail(slots, 2, 42, 3u, 1));
}

TEST(RendererQueue, LeavesBlockedFrontInOrderAndHandlesShutdown) {
    Queue<int> queue;
    int item = 0;
    EXPECT_FALSE(queue.peek(item, 1));
    EXPECT_FALSE(queue.discard_front());
    queue.push(17);
    queue.push(29);
    ASSERT_TRUE(queue.peek(item));
    EXPECT_EQ(item, 17);
    ASSERT_TRUE(queue.peek(item));
    EXPECT_EQ(item, 17);
    ASSERT_TRUE(queue.discard_front());
    ASSERT_TRUE(queue.peek(item));
    EXPECT_EQ(item, 29);
    queue.abort();
    EXPECT_FALSE(queue.discard_front());
    EXPECT_FALSE(queue.peek(item));
    queue.reset();
    queue.push(42);
    ASSERT_EQ(*queue.top(), 42);
    EXPECT_EQ(*queue.pop(), 42);
}

} // namespace
