#pragma once

#include <cstdint>
#include <string_view>

namespace ark::screen_pose {

// This switch belongs to an isolated, muted screening worker. Only one
// installed battle has differential evidence for event timelines so far.
inline bool Eligible(std::string_view stage, bool fast, bool active_clock,
                     bool axis, bool scouting, bool rewind, bool opted_in) noexcept {
    return opted_in && fast && active_clock && !axis && !scouting && !rewind &&
           stage == "level_recalrune_01-01";
}

struct Counts {
    std::uint64_t calls = 0;
    std::uint64_t fallback = 0;
    std::uint64_t switched = 0;
    std::uint64_t restored = 0;
    std::uint64_t errors = 0;
    bool Healthy() const noexcept {
        return errors == 0 && switched == restored && calls == fallback + switched;
    }
};

// Values are checked against the installed enum before enabling the path.
inline constexpr std::int32_t except_mesh = 2, full = 3, events = 4;

// API keeps the original renderer alive for exactly the duration of Apply.
// Even if a setter changes its target and then fails, restoration is attempted.
// Uncertainty invalidates the step. Never acknowledge partial state as success.
template<class Api>
class Mode final {
    Api& api;
    Counts& counts;
    std::int32_t saved = 0;
    bool restore = false;
public:
    Mode(Api& context, Counts& totals) noexcept : api(context), counts(totals) {
        ++counts.calls;
        try {
            if (counts.errors || !api.HasBakedMuzzle() || !api.Acquire()) {
                ++counts.fallback;
                return;
            }
            saved = api.Read();
            if (saved != except_mesh && saved != full) {
                ++counts.fallback;
                return;
            }
            restore = true;
            api.Write(events);
            if (api.Read() == events) ++counts.switched;
            else ++counts.errors;
        } catch (...) {
            ++counts.errors;
        }
    }
    Mode(const Mode&) = delete;
    Mode& operator=(const Mode&) = delete;
    ~Mode() noexcept {
        if (!restore) return;
        try {
            api.Write(saved);
            if (api.Read() == saved) ++counts.restored;
            else ++counts.errors;
        } catch (...) {
            ++counts.errors;
        }
    }
};

}  // namespace ark::screen_pose
