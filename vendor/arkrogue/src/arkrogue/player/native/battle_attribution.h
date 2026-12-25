#pragma once

#include "configuration.h"
#include "il2cpp.h"
#include "native_bindings.h"

#include <cstdint>
#include <cstring>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

namespace ark::experiment {

using Object = il2cpp::Object;
using Runtime = il2cpp::Runtime;
using Method = native::MethodId;

// No pointer survives the enclosing original call. Nested damage (reflection,
// effects, healing) shadows the parent until the original function returns.
struct AbilityScope final {
    enum class Origin { Spell, Projectile };
    static inline thread_local const AbilityScope* current = nullptr;
    const AbilityScope* previous = current;
    Origin origin;
    Object* sender;   // AbilityStandard for spells, Projectile for hits
    Object* argument; // owner for spells, target for hits
    AbilityScope(Origin kind, Object* self, Object* entity) noexcept
        : origin(kind), sender(self), argument(entity) { current = this; }
    ~AbilityScope() { current = previous; }
    AbilityScope(const AbilityScope&) = delete;
};

struct ModifierScope final {
    static inline thread_local ModifierScope* current = nullptr;
    ModifierScope* previous = current;
    const AbilityScope* ability = AbilityScope::current;
    Object* receiver;
    void* modifier;
    std::uint64_t context = 0;
    ModifierScope(Object* entity, void* value) noexcept
        : receiver(entity), modifier(value) { current = this; }
    ~ModifierScope() { current = previous; }
    ModifierScope(const ModifierScope&) = delete;
};

inline std::string EntityId(Runtime& runtime, Object* entity) {
    auto* id = runtime.GetField<Object*>(entity, "<id>k__BackingField");
    return id ? runtime.ReadString(id) : std::string{};
}

// Describe the current modifier only. A nearby attack, recent projectile,
// currently active skill or a matching HP delta is never source evidence.
struct HpAttribution final {
    std::uint64_t context = 0;
    std::string_view reason = "no_modifier";
    std::string source_id;
    std::string_view source_side;
    std::uint32_t source_uid = 0;
    std::optional<bool> damage, heal;
    std::optional<std::int32_t> damage_type;
    std::optional<std::uint32_t> ability_uid;
    std::string ability_class, skill_id;
    std::string_view origin;

    template<class T>
    static T Getter(Runtime& runtime, void* modifier, Method getter) {
        auto* boxed = runtime.ReadModifier(modifier, getter);
        if (!boxed || runtime.ValueSize(runtime.GetObjectClass(boxed)) != sizeof(T))
            throw std::runtime_error("Unexpected modifier result type");
        T result;
        std::memcpy(&result, runtime.Unbox(boxed), sizeof(result));
        return result;
    }

    void Ability(Runtime& runtime, Object* source, Object* target, const AbilityScope& scope) {
        if (!scope.sender) return;
        const bool projectile = scope.origin == AbilityScope::Origin::Projectile;
        auto* ability = scope.sender;
        if (projectile) {
            if (scope.argument != target ||
                runtime.Call(scope.sender, runtime.FindBoundMethod(Method::ExperimentProjectileSource)) != source) return;
            ability = runtime.Call(scope.sender, runtime.FindBoundMethod(Method::ExperimentProjectileAbility));
        } else if (scope.argument != source) {
            return;
        }
        if (!ability || runtime.Call(ability, runtime.FindBoundMethod(Method::ExperimentAbilityOwner)) != source) return;
        const auto uid = runtime.GetField<std::uint32_t>(ability, "<abilityUniqueId>k__BackingField");
        ability_class = runtime.ClassName(runtime.GetObjectClass(ability));
        ability_uid = uid;
        origin = projectile ? "projectile_hit" : "execute_spell";
        if (source_side != "character") return;
        auto* skill = runtime.Call(source, "get_skill");
        if (!skill || runtime.GetField<Object*>(skill, "m_owner") != source ||
            runtime.GetField<Object*>(skill, "m_ability") != ability) return;
        auto* data = runtime.Call(source, "get_skillData");
        auto* id = data ? runtime.GetField<Object*>(data, "skillId") : nullptr;
        if (id) skill_id = runtime.ReadString(id);
    }

    void Read(Runtime& runtime, Object* target, il2cpp::Class* character, il2cpp::Class* enemy,
              std::uint64_t& sequence) {
        auto* scope = ModifierScope::current;
        if (!scope || !scope->modifier) return;
        if (!scope->context) scope->context = ++sequence;
        context = scope->context;
        if (scope->receiver != target) { reason = "receiver_mismatch"; return; }
        auto* value = scope->modifier;
        auto* reported = runtime.ReadModifier(value, Method::ExperimentModifierTarget);
        if (!reported) { reason = "target_missing"; return; }
        if (reported != target) { reason = "target_mismatch"; return; }
        damage = Getter<bool>(runtime, value, Method::ExperimentModifierDamage);
        heal = Getter<bool>(runtime, value, Method::ExperimentModifierHeal);
        damage_type = Getter<std::int32_t>(runtime, value, Method::ExperimentModifierDamageType);
        if (Getter<bool>(runtime, value, Method::ExperimentModifierCancelled)) {
            reason = "cancelled";
            return;
        }
        auto* source = runtime.ReadModifier(value, Method::ExperimentModifierSource);
        if (!source) { reason = "source_missing"; return; }
        source_uid = runtime.GetField<std::uint32_t>(source, "<instanceUid>k__BackingField");
        source_id = EntityId(runtime, source);
        if (source_id.empty() || !source_uid) { reason = "source_identity_missing"; return; }
        source_side = runtime.IsInstance(source, character) ? "character" :
                      runtime.IsInstance(source, enemy) ? "enemy" : "entity";
        reason = {};
        // A secondary modifier inside an earlier modifier may have been
        // triggered by another effect. Do not inherit the parent's ability.
        if (scope->ability && scope->ability == AbilityScope::current &&
            (!scope->previous || scope->previous->ability != scope->ability)) {
            try { Ability(runtime, source, target, *scope->ability); }
            catch (const std::exception&) { /* Direct modifier evidence is still valid. */ }
        }
    }

    static std::string Text(std::string_view value) {
        return value.empty() ? "null" : QuoteJson(value);
    }
    static const char* Flag(std::optional<bool> value) {
        return value ? (*value ? "true" : "false") : "null";
    }

    std::string Json() const {
        const bool direct = reason.empty();
        return std::string(",\"attribution\":") + (direct ? "\"direct\"" : "\"unknown\"") +
            ",\"attribution_reason\":" + Text(reason) +
            ",\"context\":" + (context ? std::to_string(context) : "null") +
            ",\"source_side\":" + (direct ? Text(source_side) : "null") +
            ",\"source_uid\":" + (direct ? std::to_string(source_uid) : "null") +
            ",\"source_id\":" + (direct ? Text(source_id) : "null") +
            ",\"is_damage\":" + Flag(damage) + ",\"is_heal\":" + Flag(heal) +
            ",\"damage_type\":" + (damage_type ? std::to_string(*damage_type) : "null") +
            ",\"ability_origin\":" + Text(origin) +
            ",\"ability_uid\":" + (ability_uid ? std::to_string(*ability_uid) : "null") +
            ",\"ability_class\":" + Text(ability_class) +
            ",\"skill_id\":" + Text(skill_id);
    }
};

}  // namespace ark::experiment
