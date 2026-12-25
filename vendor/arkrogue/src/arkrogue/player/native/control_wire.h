#pragma once
#include <charconv>
#include <cstdint>
#include <string_view>

namespace ark {
struct ControlRequest {
    std::string_view command;
    std::uint64_t session = 0;
    std::uint64_t sequence = 0;
    std::string_view record;
};

inline std::string_view CheckControlIdentity(const ControlRequest& request,
    std::uint64_t session, std::uint64_t next_sequence) {
    if (request.session != session) return "stale_session";
    if (request.sequence != next_sequence) return "invalid_sequence";
    return {};
}

// Pure wire parsing. State checks and path interpretation belong to the caller.
inline bool ParseControlRequest(std::string_view text, ControlRequest& result) {
    if (text.empty() || text.size() > 16384 || text.back() != '\n') return false;
    if (text == "status\n") { result.command = "status"; return true; }
    text.remove_suffix(1);
    const auto first = text.find(' ');
    const auto second = first == text.npos ? text.npos : text.find(' ', first + 1);
    if (first == text.npos || second == text.npos) return false;
    result.command = text.substr(0, first);
    const auto tail = text.substr(second + 1);
    const auto third = tail.find(' ');
    const auto number = third == tail.npos ? tail : tail.substr(0, third);
    auto parse = [](std::string_view value, std::uint64_t& output) {
        if (value.empty()) return false;
        const auto parsed = std::from_chars(value.data(), value.data() + value.size(), output);
        return parsed.ec == std::errc{} && parsed.ptr == value.data() + value.size();
    };
    if (!parse(text.substr(first + 1, second - first - 1), result.session) ||
        !parse(number, result.sequence) || result.sequence == 0) return false;
    if (third != tail.npos) {
        result.record = tail.substr(third + 1);
        if ((result.command != "start" && result.command != "resources") || result.record.empty() ||
            result.record.find_first_of("\r\n\0", 0, 3) != text.npos) return false;
    }
    return result.command != "resources" || !result.record.empty();
}
}
