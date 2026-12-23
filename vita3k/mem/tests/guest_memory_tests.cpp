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

#include <mem/functions.h>
#include <mem/ptr.h>
#include <mem/state.h>

#include <gtest/gtest.h>

TEST(GuestMemory, GuardPagesUseJitCallbacksAndRejectGuestCopies) {
    MemState mem{};
    ASSERT_TRUE(init(mem, true));
    for (Address addr = 0; addr < mem.host_page_size; addr += KiB(4)) {
        EXPECT_EQ(mem.page_table[addr / KiB(4)], nullptr);
        EXPECT_FALSE(is_valid_addr_synced(mem, addr + 3));
        EXPECT_FALSE(is_valid_addr_range(mem, addr + 3, addr + 7));
        EXPECT_EQ(Ptr<uint8_t>(addr + 3).get(mem), mem.memory.get() + addr + 3);
    }
    uint32_t word = 42;
    EXPECT_FALSE(debug_safe_copy_guest(mem, 3, &word, sizeof(word)));
    EXPECT_FALSE(debug_safe_write_guest(mem, 3, &word, sizeof(word)));
    EXPECT_EQ(mem.page_table[mem.host_page_size / KiB(4)], mem.memory.get());
    deinit_mem(mem);
}

TEST(GuestMemory, StraddlingCopyRequiresBothPages) {
    MemState mem{};
    ASSERT_TRUE(init(mem, true));
    constexpr Address start = 0x17000;
    ASSERT_EQ(alloc_at(mem, start, KiB(4), "first"), start);
    const uint32_t value = 42;
    EXPECT_FALSE(debug_safe_write_guest(mem, 0x17fff, &value, sizeof(value)));
    ASSERT_EQ(alloc_at(mem, start + KiB(4), KiB(4), "second"), start + KiB(4));
    EXPECT_TRUE(debug_safe_write_guest(mem, 0x17fff, &value, sizeof(value)));
    uint32_t copy = 0;
    EXPECT_TRUE(debug_safe_copy_guest(mem, 0x17fff, &copy, sizeof(copy)));
    EXPECT_EQ(copy, value);
    deinit_mem(mem);
}

TEST(GuestMemory, OldThreadBlocksCannotFreeReusedAddresses) {
    MemState mem{};
    ASSERT_TRUE(init(mem, true));
    auto old_stack = alloc_block(mem, KiB(4), "old stack");
    auto old_tls = alloc_block(mem, KiB(4), "old TLS");
    ASSERT_TRUE(old_stack);
    ASSERT_TRUE(old_tls);
    pin_to_arena(mem, old_stack.get(), KiB(4));
    deinit_mem(mem);
    old_tls = nullptr;
    EXPECT_TRUE(mem.arena_pins.empty());
    ASSERT_TRUE(init(mem, true));
    auto new_stack = alloc_block(mem, KiB(4), "new stack");
    const auto address = new_stack.get();
    ASSERT_EQ(old_stack.get(), address);
    old_stack = nullptr;
    EXPECT_TRUE(is_valid_addr(mem, address));
    new_stack = nullptr;
    EXPECT_FALSE(is_valid_addr(mem, address));
    deinit_mem(mem);
}
