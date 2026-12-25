#pragma once

#include <array>
#include <cstddef>

namespace ark::screen_pose {

// One table per bound property, owned by this Unity domain. Only cache class
// metadata. Low address bits are not a hash of an IL2CPP class. When the
// table fills, return to ordinary invocation for new types, without evicting
// a frequent type or repeating expensive native-address checks.
template<class Key, class Value, std::size_t Capacity>
class Slots final {
    struct Entry { Key key{}; Value value{}; };
    std::array<Entry, Capacity> entries{};
    std::size_t count = 0;
public:
    template<class Resolve>
    const Value* Find(Key key, Resolve resolve) {
        if (!key) return nullptr;
        for (std::size_t n = 0; n < count; ++n)
            if (entries[n].key == key) return &entries[n].value;
        if (count == Capacity) return nullptr;
        auto value = resolve();
        // A failed resolver must never publish a half-initialized slot.
        entries[count] = Entry{key, value};
        return &entries[count++].value;
    }
};

}  // namespace ark::screen_pose
