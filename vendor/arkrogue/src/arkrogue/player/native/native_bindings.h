#pragma once

#include <cstddef>
#include <cstdint>
#include <string_view>

namespace ark::il2cpp { struct Object; }

namespace ark::native {

struct MethodBinding {
    std::string_view image;
    std::string_view owner;
    std::string_view name;
    bool is_static;
    std::string_view result;
    std::string_view parameters;
};

enum class MethodId : std::size_t {
#define ARK_METHOD(id, ...) id,
#define ARK_HOOK(...)
#define ARK_VALUE(...)
#include "native_bindings.inl"
#undef ARK_METHOD
#undef ARK_HOOK
#undef ARK_VALUE
    Count,
};

enum class HookId : std::size_t {
#define ARK_METHOD(...)
#define ARK_HOOK(id, ...) id,
#define ARK_VALUE(...)
#include "native_bindings.inl"
#undef ARK_METHOD
#undef ARK_HOOK
#undef ARK_VALUE
    Count,
};

inline constexpr std::string_view StandardUnitySha256 =
    "39ed3fd4fd1a86c34bf964c64b41671af487ead7e0041107e52c9345bad9a432";

// Trivially copyable values passed to IL2CPP by address on the Unity thread.
struct GridPosition { std::int32_t row, col; };
struct BattleCardSignature {
    std::uint32_t unique_id;
    il2cpp::Object* character_id;
};
struct Vector2 { float x, y; };
struct Vector3 { float x, y, z; };

struct RelicInOut {
    il2cpp::Object* attribute;
    il2cpp::Object* character;
    il2cpp::Object* enemy_data;
    il2cpp::Object* global_buffs;
    il2cpp::Object* level_options;
    il2cpp::Object* card;
    il2cpp::Object* predefined_data;
    il2cpp::Object* env_systems;
};

struct BattleBgmInfo {
    il2cpp::Object* ducking_bank_name;
    bool use_max_time;
    float max_time;
};


static_assert(sizeof(GridPosition) == 8 && offsetof(GridPosition, col) == 4);
static_assert(sizeof(Vector2) == 8 && offsetof(Vector2, y) == 4);
static_assert(sizeof(Vector3) == 12 && offsetof(Vector3, z) == 8);
static_assert(sizeof(RelicInOut) == 64 && alignof(RelicInOut) == 8 &&
              offsetof(RelicInOut, enemy_data) == 16);
static_assert(sizeof(BattleBgmInfo) == 16 && alignof(BattleBgmInfo) == 8 &&
              offsetof(BattleBgmInfo, use_max_time) == 8 &&
              offsetof(BattleBgmInfo, max_time) == 12);

}  // namespace ark::native
