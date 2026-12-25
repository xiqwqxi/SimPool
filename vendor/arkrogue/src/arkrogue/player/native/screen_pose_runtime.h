#pragma once

#include "clip_guard.h"
#include "il2cpp.h"
#include "native_bindings.h"
#include "screen_pose.h"
#include "screen_slots.h"

#include <array>
#include <bit>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string_view>
#include <type_traits>

namespace ark::screen_pose {

using il2cpp::Method;
using il2cpp::Object;

// Only the bound getter and validated address survive a read. Never cache
// the receiver, renderer, output of a getter or any combat decision here.
template<class T>
class PoseValue final {
    using Fn = T (*)(Object*, const Method*);
    struct Access {
        const Method* method = nullptr;
        Fn getter = nullptr;
    };
    Slots<il2cpp::Class*, Access, 16> slots;
    const native::MethodId id;
    const char* const expected;
public:
    PoseValue(native::MethodId binding, const char* type) noexcept : id(binding), expected(type) {}

    T Get(il2cpp::Runtime& api, Object* receiver) {
        static_assert(std::is_same_v<T, Object*> || std::is_same_v<T, bool> ||
                      std::is_same_v<T, std::int32_t>);
        auto* entry = slots.Find(api.GetObjectClass(receiver), [&] {
            auto* raw = api.FindBoundMethod(id);
            auto* actual = raw;
            const void* call;
            if constexpr (std::is_same_v<T, Object*>)
                call = api.ReferenceReader(receiver, actual, expected);
            else
                call = api.ValueReader(receiver, actual, expected, sizeof(T));
            return Access{call ? actual : raw, call ? std::bit_cast<Fn>(call) : nullptr};
        });
        if (entry && entry->getter) return entry->getter(receiver, entry->method);
        auto* value = api.Call(receiver, entry ? entry->method : api.FindBoundMethod(id));
        if constexpr (std::is_same_v<T, Object*>) return value;
        if (!value || api.ValueSize(api.GetObjectClass(value)) != sizeof(T))
            throw std::runtime_error("Unrecognized pose property");
        T v{};
        std::memcpy(&v, api.Unbox(value), sizeof(v));
        return v;
    }
};

// Inspect only immutable clip structure. Never cache a projectile, a
// Transform position, a unit id, a frame result or a battle decision.
struct ClipScan final {
    using Channel = screen_pose::StaticChain::Channel;
    struct Kind { il2cpp::Class* type = nullptr; Channel channel = Channel::unknown; };
    std::array<Kind, 32> kinds{};

    static Channel Classify(std::string_view type) noexcept {
        if (type == "Spine.RotateTimeline") return Channel::rotate;
        if (type == "Spine.TranslateTimeline") return Channel::translate;
        if (type == "Spine.ScaleTimeline") return Channel::scale;
        if (type == "Spine.ShearTimeline") return Channel::shear;
        // Constraint targets are checked against the actual rig below.
        for (auto name : {"Spine.AttachmentTimeline", "Spine.ColorTimeline",
                          "Spine.DeformTimeline", "Spine.DrawOrderTimeline",
                          "Spine.EventTimeline", "Spine.TwoColorTimeline",
                          "Spine.IkConstraintTimeline", "Spine.TransformConstraintTimeline",
                          "Spine.PathConstraintMixTimeline", "Spine.PathConstraintPositionTimeline",
                          "Spine.PathConstraintSpacingTimeline"})
            if (name == type) return Channel::unrelated;
        return Channel::unknown;
    }

    Channel ChannelOf(il2cpp::Runtime& api, Object* value) {
        auto* type = api.GetObjectClass(value);
        for (auto& k : kinds) {
            if (k.type == type) return k.channel;
            if (!k.type) {
                k = {type, Classify(api.ClassName(type))};
                return k.channel;
            }
        }
        return Channel::unknown;
    }

    template<class Check>
    static bool All(il2cpp::Runtime& api, Object* list, Check check) {
        if (!list) return false;
        auto count = api.GetField<std::int32_t>(list, "Count");
        auto* items = api.GetField<Object*>(list, "Items");
        if (count < 0 || count > 4096 || static_cast<std::size_t>(count) > api.ArrayLength(items))
            return false;
        for (std::int32_t i = 0; i < count; ++i) {
            auto* x = api.ArrayGetValue(items, i);
            if (!x || !check(x)) return false;
        }
        return true;
    }

    static std::int32_t Index(il2cpp::Runtime& api, Object* bone) {
        auto* data = api.GetField<Object*>(bone, "data");
        return data ? api.GetField<std::int32_t>(data, "index") : -1;
    }

    bool Inspect(il2cpp::Runtime& api, Object* bone, Object* timelines) {
        screen_pose::StaticChain chain;
        auto* skeleton = api.GetField<Object*>(bone, "skeleton");
        if (!skeleton) return false;
        for (auto* p = bone; p; p = api.GetField<Object*>(p, "parent"))
            if (api.GetField<Object*>(p, "skeleton") != skeleton || !chain.Add(Index(api, p)))
                return false;
        for (auto key : {"ikConstraints", "transformConstraints", "pathConstraints"}) {
            auto check = [&](Object* c) {
                return All(api, api.GetField<Object*>(c, "bones"),
                           [&](Object* b) { return chain.Constrain(Index(api, b)); });
            };
            if (!All(api, api.GetField<Object*>(skeleton, key), check)) return false;
        }
        const auto covers = [&](Object* timeline) {
            auto channel = ChannelOf(api, timeline);
            if (channel == Channel::unknown) return false;
            if (channel == Channel::unrelated) return true;
            auto id = api.GetField<std::int32_t>(timeline, "boneIndex");
            if (chain.Find(id) == chain.size) return id >= 0;
            auto* frames = api.GetField<Object*>(timeline, "frames");
            auto length = api.ArrayLength(frames);
            if (length != (channel == Channel::rotate ? 2u : 3u)) return false;
            auto* box = api.ArrayGetValue(frames, 0);
            if (!box || api.GetObjectClass(box) != api.FindClass("System", "Single", "mscorlib"))
                return false;
            float time{};
            std::memcpy(&time, api.Unbox(box), sizeof(time));
            return chain.Record(id, channel, length, time);
        };
        return All(api, timelines, covers) && chain.Complete();
    }

    // The engine pools animations. Retain at most one small session's
    // working set with managed handles, and compare the live object and
    // timeline list/version on every hit. Clear before the next battle.
    struct Record {
        std::uintptr_t tag = 0;
        il2cpp::RootHandle bone = 0, list = 0;
        std::int32_t version = 0;
        bool eligible = false;
        void Clear(il2cpp::Runtime& api) {
            if (bone) { api.Unroot(bone); bone = 0; }
            if (list) { api.Unroot(list); list = 0; }
            tag = 0;
        }
    };
    std::array<Record, 64> records{};
    std::size_t next = 0;

    void Clear(il2cpp::Runtime& api) {
        for (auto& entry : records) entry.Clear(api);
        next = 0;
    }

    bool Allows(il2cpp::Runtime& api, Object* bone, Object* current) {
        auto* clip = api.GetField<Object*>(current, "animation");
        auto* list = clip ? api.GetField<Object*>(clip, "timelines") : nullptr;
        if (!list) return false;
        const auto version = api.GetField<std::int32_t>(list, "version");
        auto tag = reinterpret_cast<std::uintptr_t>(list) ^
                   (reinterpret_cast<std::uintptr_t>(bone) >> 3);
        for (auto& entry : records) {
            if (entry.tag == tag && entry.list && entry.version == version &&
                api.GetRoot(entry.list) == list && api.GetRoot(entry.bone) == bone)
                return entry.eligible;
        }
        auto& slot = records[next++ % records.size()];
        slot.Clear(api);
        const bool ok = Inspect(api, bone, list);
        slot.bone = api.Root(bone);
        slot.list = api.Root(list);
        slot.version = version;
        slot.eligible = ok;
        slot.tag = tag;
        return ok;
    }
};

template<native::MethodId binding, class Result, class Argument>
struct PoseQuery {
    using Fn = Result (*)(Object*, Argument, const Method*);
    il2cpp::Class* owner = nullptr;
    const Method* method = nullptr;
    Fn read = nullptr;
    Result Get(il2cpp::Runtime& api, Object* obj, Argument arg) {
        auto* type = api.GetObjectClass(obj);
        if (!method) method = api.FindBoundMethod(binding);
        if (!owner) {
            if (const auto* p = api.PoseReader(obj, binding)) {
                read = std::bit_cast<Fn>(p);
                owner = type;
            }
        }
        if (read && owner == type) return read(obj, arg, method);
        if constexpr (std::is_same_v<Result, bool>) {
            std::array<void*, 1> args{arg};
            auto* box = api.Call(obj, method, args);
            if (!box) throw std::runtime_error("Missing transform relation");
            return *static_cast<const bool*>(api.Unbox(box));
        } else {
            std::array<void*, 1> args{&arg};
            return api.Call(obj, method, args);
        }
    }
};

struct PoseReaders {
    using Id = native::MethodId;
    PoseQuery<Id::PoseChild, bool, Object*> child;
    PoseQuery<Id::ReadCurrentTrack, Object*, std::int32_t> current;
    ClipScan clips;
    PoseValue<bool> baked{Id::ReadBaked, "System.Boolean"};
    PoseValue<std::int32_t> mode{Id::ReadUpdateMode, "Spine.Unity.UpdateMode"};
    PoseValue<Object*> node{Id::PoseNode, "UnityEngine.Transform"};
    PoseValue<Object*> origin{Id::PoseMuzzle, "UnityEngine.Transform"};
    PoseValue<Object*> owner{Id::PoseOwner, "Torappu.Battle.Unit"};
    PoseValue<Object*> state{Id::ReadAnimationState, "Spine.AnimationState"};
    PoseValue<Object*> target{Id::PoseHit, "UnityEngine.Transform"};
    PoseValue<bool> valid{Id::ReadValidMuzzle, "System.Boolean"};
    PoseValue<Object*> view{Id::ReadSkeleton, "Spine.Unity.SkeletonAnimation"};
};

struct ScreenPoseAccess final {
    PoseReaders& readers;
    using Id = native::MethodId;
    il2cpp::Runtime& api;
    Object* animator;
    screen_pose::Counts& counts;
    il2cpp::RootHandle renderer = 0;

    // A valid bake alone is insufficient. Some rigs still drive a
    // projectile origin or hit target directly from a live bone.
    bool IndependentRig(Object* view, Object* current) const {
        auto* list = api.GetField<Object*>(animator, "m_boneFollowers");
        if (!list) return false;
        auto n = api.ArrayLength(list);
        if (n == 0) return true;
        if (n > 8) return false;
        auto* owner = readers.owner.Get(api, animator);
        if (!owner) return false;
        auto* muzzle = readers.origin.Get(api, owner);
        auto* hit = readers.target.Get(api, owner);
        if (!muzzle || !hit) return false;
        for (std::size_t i = 0; i < n; ++i) {
            auto* follower = api.ArrayGetValue(list, i);
            if (!follower) return false;
            auto* node = readers.node.Get(api, follower);
            if (!node) return false;
            auto independent = [&](Object* point) {
                return point != node && !readers.child.Get(api, point, node);
            };
            if (independent(muzzle) && independent(hit)) continue;
            // The first pose and every blend take the complete path.
            // For a live muzzle require a static local transform on
            // every ancestor, including the rig root.
            if (api.GetField<Object*>(follower, "skeletonRenderer") != view ||
                !api.GetField<bool>(follower, "valid")) return false;
            auto* bone = api.GetField<Object*>(follower, "bone");
            if (!bone || !readers.clips.Allows(api, bone, current)) return false;
        }
        return true;
    }

    bool HasBakedMuzzle() const {
        if (!animator || !readers.baked.Get(api, animator)) return false;
        auto* baker = api.GetField<Object*>(animator, "bakeMuzzleController");
        return baker && readers.valid.Get(api, baker);
    }

    bool Acquire() {
        auto* target = readers.view.Get(api, animator);
        if (!target) return false;
        auto* state = readers.state.Get(api, target);
        if (!state) return false;
        auto* tracks = api.GetField<Object*>(state, "tracks");
        if (!tracks) return false;
        if (api.GetField<std::int32_t>(tracks, "Count") != 1) return false;
        auto* current = readers.current.Get(api, state, 0);
        if (!current || api.GetField<Object*>(current, "mixingFrom") ||
            api.GetField<Object*>(current, "mixingTo") || api.GetField<Object*>(current, "next") ||
            api.GetField<bool>(state, "animationsChanged")) return false;
        const auto last = api.GetField<float>(current, "animationLast");
        const auto delay = api.GetField<float>(current, "delay");
        if (api.GetField<float>(current, "alpha") != 1.0f ||
            !std::isfinite(last) || last < 0.0f || !std::isfinite(delay) || delay > 0.0f ||
            !IndependentRig(target, current)) return false;
        renderer = api.Root(target);
        return true;
    }

    std::int32_t Read() const {
        return readers.mode.Get(api, api.GetRoot(renderer));
    }

    void Write(std::int32_t mode) const {
        std::array<void*, 1> args{&mode};
        api.Call(api.GetRoot(renderer), api.FindBoundMethod(Id::WriteUpdateMode), args);
    }

    ~ScreenPoseAccess() noexcept {
        if (renderer) {
            try { api.Unroot(renderer); }
            catch (...) { ++counts.errors; }
        }
    }
};

}  // namespace ark::screen_pose
