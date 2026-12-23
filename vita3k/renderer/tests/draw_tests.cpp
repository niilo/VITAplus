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

#include <renderer/vertex_streams.h>
#include <renderer/vulkan/render_pass_stats.h>
#include <renderer/vulkan/surface_index.h>

#include <gtest/gtest.h>

#include <array>
#include <cstdint>
#include <map>
#include <random>
#include <vector>

namespace {

using namespace renderer::vulkan;

TEST(DirectStreams, BindsEachStreamOnceInAscendingOrderOnlyForImmediateDrawsWithoutSnapshots) {
    struct Attribute {
        unsigned streamIndex;
    };
    struct Layout {
        bool repack;
    };
    std::array<Attribute, 4> attributes{ { { 15 }, { 0 }, { 6 }, { 0 } } };
    std::array<Layout, 16> layouts{};
    const uint32_t mask = renderer::direct_stream_mask(attributes, layouts, 16);
    std::vector<unsigned> bound;
    const auto bind = [&](unsigned i) { bound.push_back(i); };
    EXPECT_FALSE(renderer::bind_direct_streams(mask, false, false, bind));
    EXPECT_FALSE(renderer::bind_direct_streams(mask, true, false, bind));
    EXPECT_FALSE(renderer::bind_direct_streams(mask, false, true, bind));
    EXPECT_FALSE(renderer::bind_direct_streams(0, true, true, bind));
    EXPECT_TRUE(bound.empty());
    EXPECT_TRUE(renderer::bind_direct_streams(mask, true, true, bind));
    EXPECT_EQ(bound, (std::vector<unsigned>{ 0, 6, 15 }));
    layouts[6].repack = true;
    EXPECT_EQ(renderer::direct_stream_mask(attributes, layouts, 16), 0u);
    layouts[6].repack = false;
    EXPECT_EQ(renderer::direct_stream_mask(attributes, layouts, 15), 0u);
    attributes[1].streamIndex = 32;
    EXPECT_EQ(renderer::direct_stream_mask(attributes, layouts, 33), 0u);
}

TEST(ReplayCopy, OnlyReusesTheSameImmutableSourceWithinOneRecording) {
    ReplayCopy copy{};
    EXPECT_FALSE(copy.reuse(0, false, false));
    EXPECT_TRUE(copy.reuse(0, true, false));
    EXPECT_FALSE(copy.reuse(4, true, false));
    EXPECT_TRUE(copy.reuse(4, true, false));
    EXPECT_FALSE(copy.reuse(std::nullopt, true, false));
    EXPECT_FALSE(copy.reuse(std::nullopt, true, false));
    EXPECT_FALSE(copy.reuse(4, true, false));
    EXPECT_FALSE(copy.reuse(4, true, true));
    EXPECT_FALSE(copy.reuse(4, true, false));
    EXPECT_FALSE(copy.reuse(4, false, false));
    copy = {};
    EXPECT_FALSE(copy.reuse(4, true, false));
}

TEST(FramebufferFeedback, UsesRasterOrderOnlyForLocalReadsWithTheFeatureEnabled) {
    for (bool ordered : { false, true }) {
        EXPECT_EQ(feedback_sync(false, false, ordered), FeedbackSync::None);
        EXPECT_EQ(feedback_sync(false, true, ordered), FeedbackSync::None);
        EXPECT_EQ(feedback_sync(true, false, ordered), FeedbackSync::None);
    }
    EXPECT_EQ(feedback_sync(true, true, false), FeedbackSync::Barrier);
    EXPECT_EQ(feedback_sync(true, true, true), FeedbackSync::Ordered);
}

TEST(RenderPassStats, OnlyCountsBreaksFollowedByAnotherPassInTheSameRecording) {
    RenderPassStats stats{};
    stats.begin_pass();
    EXPECT_EQ(stats.passes, 1u);
    EXPECT_EQ(stats.count(PassBreak::Other), 0u);
    for (auto reason : { PassBreak::TargetCopy, PassBreak::OtherCopy, PassBreak::Macroblock,
             PassBreak::Replay, PassBreak::Interlock }) {
        stats.pending = reason;
        stats.begin_pass();
        EXPECT_EQ(stats.count(reason), 1u);
    }
    stats.begin_pass();
    stats.pending = PassBreak::TargetCopy;
    EXPECT_EQ(stats.passes, 7u);
    EXPECT_EQ(stats.count(PassBreak::Other), 1u);
    EXPECT_EQ(stats.count(PassBreak::TargetCopy), 1u);
    stats = {};
    stats.begin_pass();
    EXPECT_EQ(stats.count(PassBreak::TargetCopy), 0u);
}

struct Surface {
    uint32_t total_bytes;
    SurfaceTiling tiling;
    uint32_t stride_bytes;
};

TEST(ColorSurfaceIndex, FindsMatchingOverlapsAndTracksReplacements) {
    constexpr auto linear = SurfaceTiling::Linear;
    Surface wide{ 1024, linear, 64 };
    Surface narrow{ 64, linear, 64 };
    Surface other{ 512, SurfaceTiling::Tiled, 128 };
    std::map<uint32_t, Surface *> live{ { 100, &wide }, { 200, &narrow }, { 250, &other } };
    ColorSurfaceIndex<Surface> index;
    index.rebuild(live);
    EXPECT_EQ(index.find(99, linear, 64), nullptr);
    ASSERT_NE(index.find(250, linear, 64), nullptr);
    EXPECT_EQ(index.find(250, linear, 64)->surface, &narrow);
    ASSERT_NE(index.find(264, linear, 64), nullptr);
    EXPECT_EQ(index.find(264, linear, 64)->surface, &wide);
    EXPECT_EQ(index.find(1124, linear, 64), nullptr);
    EXPECT_EQ(index.find(250, linear, 128), nullptr);
    EXPECT_EQ(index.find(250, SurfaceTiling::Tiled, 64), nullptr);

    live.erase(100);
    live.erase(200);
    live[UINT32_MAX - 63] = &narrow;
    index.rebuild(live);
    EXPECT_EQ(index.find(250, linear, 64), nullptr);
    ASSERT_NE(index.find(UINT32_MAX, linear, 64), nullptr);
    EXPECT_EQ(index.find(UINT32_MAX, linear, 64)->surface, &narrow);
    index.rebuild({});
    EXPECT_EQ(index.find(250, SurfaceTiling::Tiled, 128), nullptr);
}

TEST(ColorSurfaceIndex, MatchesAFullBackwardSearchAcrossRandomRanges) {
    std::mt19937 random(76);
    std::array<Surface, 20> slots{};
    ColorSurfaceIndex<Surface> index;
    for (unsigned trial = 0; trial < 100; ++trial) {
        std::map<uint32_t, Surface *> live;
        for (auto &slot : slots) {
            slot = { static_cast<uint32_t>(random() % 32768), static_cast<SurfaceTiling>(random() % 3),
                static_cast<uint32_t>(1 + random() % 3) * 64 };
            live[(random() % 48) * 1024] = &slot;
        }
        index.rebuild(live);
        for (unsigned i = 0; i < 1000; ++i) {
            const uint32_t address = random() % 100000;
            const auto tiling = static_cast<SurfaceTiling>(random() % 3);
            const uint32_t stride = (1 + random() % 3) * 64;
            const Surface *expected = nullptr;
            for (auto it = live.rbegin(); it != live.rend(); ++it) {
                const auto *surface = it->second;
                if (it->first <= address && address < it->first + surface->total_bytes
                    && surface->tiling == tiling && surface->stride_bytes == stride) {
                    expected = surface;
                    break;
                }
            }
            const auto *found = index.find(address, tiling, stride);
            ASSERT_EQ(found ? found->surface : nullptr, expected);
        }
    }
}

} // namespace
