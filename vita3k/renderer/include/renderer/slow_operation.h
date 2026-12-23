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

#include <util/perf_log.h>

#include <fmt/format.h>

namespace renderer {

// Time only the render thread. A draw can include a pipeline wait, and a
// texture bind can include an upload. Report intervals so they can be matched.
class SlowOperation {
    const char *name;
    int64_t start;

public:
    SlowOperation(bool measure, const char *operation)
        : name(operation)
        , start(measure ? perf_log::now_us() : 0) {
    }

    ~SlowOperation() {
        if (!start)
            return;
        const int64_t elapsed = perf_log::now_us() - start;
        if (elapsed >= 2000)
            perf_log::write("slow_operations", "steady_us,operation,elapsed_us", fmt::format("{},{},{}", start, name, elapsed));
    }
};

} // namespace renderer
