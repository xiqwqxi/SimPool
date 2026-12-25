#pragma once

#include <charconv>
#include <cstdint>
#include <optional>
#include <string_view>

namespace ark {

// Decode exactly the canonical, synchronous, unguarded step emitted by
// BattleDevClient. Every other message goes to the full request parser.
// Callers must still check write authority, the session, clock and limits.
inline std::optional<std::int64_t> ScreenStride(std::string_view text) noexcept {
    constexpr std::string_view prefix = R"({"cmd":"step","await_ms":180000,"frames":)";
    if (!text.starts_with(prefix) || !text.ends_with('}')) return {};
    text.remove_prefix(prefix.size());
    text.remove_suffix(1);
    if (text.empty() || text.size() > 5 || text.front() < '1' || text.front() > '9') return {};
    std::int64_t n{};
    const auto end = text.data() + text.size();
    const auto r = std::from_chars(text.data(), end, n);
    if (r.ec != std::errc{} || r.ptr != end || n > 18000) return {};
    return n;
}

}  // namespace ark
