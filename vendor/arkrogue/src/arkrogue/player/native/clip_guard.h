#pragma once

#include <array>
#include <cstddef>
#include <cstdint>

namespace ark::screen_pose {

// Require explicit, constant channels all the way to the root. An absent
// timeline is not proof that a value inherited from another clip is fixed.
struct StaticChain final {
    enum class Channel : std::uint8_t {
        unknown = 0, rotate = 1, translate = 2, scale = 4, shear = 8, unrelated = 16
    };
    static constexpr std::size_t limit = 32;
    std::array<std::int32_t, limit> indices{};
    std::array<std::uint8_t, limit> channels{};
    std::size_t size = 0;
    bool valid = true;

    std::size_t Find(std::int32_t id) const noexcept {
        for (std::size_t n = 0; n < size; ++n)
            if (indices[n] == id) return n;
        return size;
    }

    bool Add(std::int32_t id) noexcept {
        if (id < 0 || size == limit || Find(id) != size) return valid = false;
        indices[size++] = id;
        return true;
    }

    bool Constrain(std::int32_t id) noexcept {
        if (id < 0 || Find(id) != size) return valid = false;
        return valid;
    }

    bool Record(std::int32_t id, Channel channel, std::size_t floats, float start) noexcept {
        if (channel == Channel::unrelated) return valid;
        if (id < 0 || channel == Channel::unknown) return valid = false;
        const auto pos = Find(id);
        if (pos == size) return valid;
        const auto mask = static_cast<std::uint8_t>(channel);
        const auto stride = channel == Channel::rotate ? 2u : 3u;
        if (floats != stride || start != 0.0f || (channels[pos] & mask)) return valid = false;
        channels[pos] |= mask;
        return valid;
    }

    bool Complete() const noexcept {
        if (!valid || !size) return false;
        for (std::size_t i = 0; i < size; ++i)
            if (channels[i] != 15) return false;
        return true;
    }
};

}  // namespace ark::screen_pose
