#pragma once

#include "battle_inspection.h"
#include "battle_attribution.h"
#include "bootstrap.h"
#include "configuration.h"
#include "native_bindings.h"
#include "screen_slots.h"

#include <array>
#include <charconv>
#include <bit>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <map>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace ark {

// Unity thread only. Each sample describes a fixed-frame boundary. Changes
// are net changes between observations and never imply a hit or a killer.
// No managed objects are retained between callbacks.
class BattleEvents final {
    using Object = il2cpp::Object;
    using Runtime = il2cpp::Runtime;
    using Key = std::pair<bool, std::uint32_t>;  // character, instance UID
    struct Unit {
        std::string id;
        std::optional<std::int32_t> finish_reason;
        std::int64_t hp{}, max_hp{};
        native::GridPosition grid{};
        native::Vector2 map{};
        std::optional<std::int64_t> sp;
        std::int32_t max_sp{};
        bool ready{}, active{};
        std::string skill_id;
        std::string scout_state;
        std::uint32_t seen{};
    };

    HANDLE file_ = INVALID_HANDLE_VALUE;
    HANDLE log_ = nullptr;
    std::string buffer_;
    std::map<Key, Unit> units_;
    std::map<Key, Unit> saved_units_;
    std::optional<std::uint32_t> saved_at_;
    std::map<std::pair<il2cpp::Class*, std::string_view>, const il2cpp::Method*> getters_;
    il2cpp::Class* fp_ = nullptr;
    il2cpp::Class* character_ = nullptr;
    il2cpp::Class* enemy_ = nullptr;
    std::int32_t side_{};
    std::optional<std::uint32_t> first_, last_;
    std::uint64_t frames_{};
    std::optional<std::uint32_t> first_exit_;
    std::vector<std::string> left_this_frame_;
    std::uint64_t modifier_sequence_{};
    bool contiguous_ = true;

    void Close() noexcept {
        if (Open()) CloseHandle(file_);
        file_ = INVALID_HANDLE_VALUE;
    }

    void Flush() {
        if (buffer_.empty()) return;
        DWORD written = 0;
        if (!WriteFile(file_, buffer_.data(), static_cast<DWORD>(buffer_.size()), &written, nullptr) ||
            written != buffer_.size()) throw std::runtime_error("Cannot write experiment event trace");
        buffer_.clear();
    }

    void Emit(std::string line) {
        buffer_ += line;
        buffer_ += "}\n";
        if (buffer_.size() >= 65536) Flush();
    }

    // A failed observation stops this side stream. Never let observer exceptions
    // alter the game or leave a partially collected trace marked complete.
    void Fail(std::string_view error) noexcept {
        try {
            if (Open()) {
                Emit("{\"kind\":\"error\",\"message\":" + QuoteJson(error));
                Flush();
            }
        } catch (...) {}
        Close();
        try { PlayerLog(log_, "experiment_trace_error=" + std::string(error)); }
        catch (...) {}
    }

    template<class T>
    static T Value(Runtime& runtime, Object* object) {
        if (!object) throw std::runtime_error("Missing experiment observation");
        T value;
        std::memcpy(&value, runtime.Unbox(object), sizeof(value));
        return value;
    }

    // FindMethod enumerates the declaring type on every call. Cache metadata
    // for literal method names only; runtime.Call still checks the receiver.
    Object* Read(Runtime& runtime, Object* object, const char* name, std::span<void*> args = {}) {
        const auto key = std::make_pair(runtime.GetObjectClass(object), std::string_view(name));
        auto it = getters_.find(key);
        if (it == getters_.end()) {
            it = getters_.emplace(key, runtime.FindMethod(key.first, name, args.size())).first;
        }
        return runtime.Call(object, it->second, args);
    }

    template<class T>
    T Get(Runtime& runtime, Object* object, const char* name) {
        return Value<T>(runtime, Read(runtime, object, name));
    }

    std::int64_t Fixed(Runtime& runtime, Object* object, const char* name) {
        auto* value = Read(runtime, object, name);
        // native_bindings.inl validates the size and _serializedValue layout.
        if (!value || runtime.GetObjectClass(value) != fp_)
            throw std::runtime_error("Expected a Torappu.FP observation");
        return Value<std::int64_t>(runtime, value);
    }

    static std::string Position(float coordinate) {
        if (!std::isfinite(coordinate)) return "null";
        char bytes[32];
        auto result = std::to_chars(bytes, bytes + sizeof(bytes), coordinate);
        return result.ec == std::errc{} ? std::string(bytes, result.ptr) : "null";
    }

    static std::string Prefix(std::string_view kind, std::uint32_t frame) {
        return "{\"kind\":" + QuoteJson(kind) + ",\"frame\":" + std::to_string(frame);
    }

    static std::string UnitPrefix(std::string_view kind, std::uint32_t frame, Key key) {
        return Prefix(kind, frame) + (key.first ? ",\"side\":\"character\"" : ",\"side\":\"enemy\"") +
            ",\"uid\":" + std::to_string(key.second);
    }

    static std::uint32_t InstanceId(Runtime& runtime, Object* entity) {
        return runtime.GetField<std::uint32_t>(entity, "<instanceUid>k__BackingField");
    }

    static std::int32_t FinishReason(Runtime& runtime, Object* entity) {
        return runtime.GetField<std::int32_t>(entity, "<finishReason>k__BackingField");
    }

    // Store only domain metadata, never a receiver. Dispatch is per concrete class.
    // Keep the boxed path for scouts, ordinary battles and unrecognized methods.
    template<typename T>
    struct Getter {
        using Fn = T (*)(Object*, const il2cpp::Method*);
        Fn call = nullptr;
        const il2cpp::Method* method = nullptr;
        std::string_view result_name;  // literals supplied in Readers
        void Bind(Runtime& runtime, Object* obj, il2cpp::Class* type, const char* method_name,
                  std::string_view expected, unsigned& count) {
            static_assert(std::is_trivial_v<T> && (sizeof(T)==1 || sizeof(T)==4 || sizeof(T)==8));
            result_name = expected;
            method = runtime.FindMethod(type, method_name, 0);
            auto* resolved = method;
            auto* address = runtime.ValueReader(obj, resolved, expected, sizeof(T));
            if (address) {
                method = resolved;
                call = std::bit_cast<Fn>(address);
                ++count;
            }
        }
        T operator()(Runtime& runtime, Object* obj) const {
            if (call) {
                try { return call(obj, method); }
                catch (...) { throw std::runtime_error("Screen value getter failed"); }
            }
            auto* value = runtime.Call(obj, method);
            if (!value) throw std::runtime_error("Missing screen value");
            auto* cls = runtime.GetObjectClass(value);
            if (runtime.ClassName(cls) != result_name || runtime.ValueSize(cls) != sizeof(T))
                throw std::runtime_error("Unexpected boxed screen value");
            return Value<T>(runtime, value);
        }
    };

    // Keep only resolved metadata. An unfamiliar signature, an inflated
    // method, a different receiver or an exhausted cache uses runtime_invoke.
    struct RefQuery {
        using Fn = Object* (*)(Object*, const il2cpp::Method*);
        struct Entry { const il2cpp::Method* method; Fn call; };
        screen_pose::Slots<il2cpp::Class*, Entry, 8> slots;
        const char* name;
        const char* result;
        RefQuery(const char* property, const char* expected) : name(property), result(expected) {}
        Object* Read(Runtime& rt, Object* obj, unsigned& count) {
            auto* type = rt.GetObjectClass(obj);
            const auto* entry = slots.Find(type, [&] {
                const auto* raw = rt.FindMethod(type, name, 0);
                const auto* resolved = raw;
                try {
                    if (const auto* fn = rt.ReferenceReader(obj, resolved, result)) {
                        ++count;
                        return Entry{resolved, std::bit_cast<Fn>(fn)};
                    }
                } catch (const std::runtime_error&) {
                    // Only resolution may fall back. Never retry a failed getter.
                }
                return Entry{raw, nullptr};
            });
            if (entry && entry->call) {
                try { return entry->call(obj, entry->method); }
                catch (...) { throw std::runtime_error("Screen reference getter failed"); }
            }
            return rt.Call(obj, entry ? entry->method : rt.FindMethod(type, name, 0));
        }
    };

    template<native::MethodId Binding, class T>
    struct SideQuery {
        using Fn = T (*)(Object*, std::int32_t, const il2cpp::Method*);
        screen_pose::Slots<il2cpp::Class*, Fn, 8> slots;
        T Read(Runtime& rt, Object* obj, std::int32_t side, bool fast, unsigned& count) {
            const auto* method = rt.FindBoundMethod(Binding);
            if (fast) {
                const auto* fn = slots.Find(rt.GetObjectClass(obj), [&]() -> Fn {
                    const auto* p = rt.PoseReader(obj, Binding);
                    if (!p) return nullptr;
                    ++count;
                    return std::bit_cast<Fn>(p);
                });
                if (fn && *fn) {
                    try { return (*fn)(obj, side, method); }
                    catch (...) { throw std::runtime_error("Screen side query failed"); }
                }
            }
            std::array<void*, 1> args{&side};
            return Value<T>(rt, rt.Call(obj, method, args));
        }
    };

    struct Queries {
        RefQuery manager{"get_unitManager", "Torappu.Battle.UnitManager"};
        RefQuery characters{"get_characters", "Torappu.UnorderedArray<Torappu.Battle.Unit>"};
        RefQuery enemies{"get_enemies", "Torappu.UnorderedArray<Torappu.Battle.Unit>"};
        RefQuery skill{"get_skill", "Torappu.Battle.BasicSkill"};
        RefQuery skill_data{"get_skillData", "Torappu.SkillData"};
        SideQuery<native::MethodId::GetCost, std::int32_t> cost;
        SideQuery<native::MethodId::GetLifePoint, std::int32_t> life;
        SideQuery<native::MethodId::SkillIsOpTriggerable, bool> ready;
    } queries_;

    Object* Reference(Runtime& rt, Object* obj, RefQuery& query) {
        return fast_values_ ? query.Read(rt, obj, typed_count_) : Read(rt, obj, query.name);
    }

    struct UnitReaders {
        Getter<bool> alive, active;
        Getter<std::int64_t> hp, maximum, sp;
        Getter<native::GridPosition> grid;
        Getter<native::Vector2> map;
        Getter<std::int32_t> max_sp;
    };
    std::map<std::pair<il2cpp::Class*,bool>,UnitReaders> readers_;
    bool fast_values_ = false;

    std::uint32_t Frame(Runtime& runtime) const {
        if (!fast_values_) return BattleInspection::FrameNumber(runtime);
        const auto raw = runtime.ScreenFrame();
        if ((!last_ || (raw & 255u) == 0) && raw != BattleInspection::FrameNumber(runtime))
            throw std::runtime_error("Screen clock and controller frame disagree");
        return raw;
    }
    unsigned typed_count_=0;
    const UnitReaders* Readers(Runtime& rt, Object* object, bool character) {
        if (!fast_values_) return nullptr;
        auto* type=rt.GetObjectClass(object);
        auto [it, fresh]=readers_.try_emplace(std::make_pair(type,character));
        auto& r=it->second;
        if (fresh) {
            r.alive.Bind(rt,object,type,character?"get_alive":"get_isAlive","System.Boolean",typed_count_);
            r.hp.Bind(rt,object,type,"get_hp","Torappu.FP",typed_count_);
            r.maximum.Bind(rt,object,type,"get_maxHp","Torappu.FP",typed_count_);
            r.grid.Bind(rt,object,type,"get_gridPosition","Torappu.GridPosition",typed_count_);
            if(character) {
                r.sp.Bind(rt,object,type,"get_sp","Torappu.FP",typed_count_);
                r.max_sp.Bind(rt,object,type,"get_maxSp","System.Int32",typed_count_);
                r.active.Bind(rt,object,type,"get_isInSkillState","System.Boolean",typed_count_);
            } else r.map.Bind(rt,object,type,"get_mapPosition","UnityEngine.Vector2",typed_count_);
        }
        return &r;
    }

    void ObserveUnit(Runtime& runtime, Object* object, Key key, std::uint32_t frame, const UnitReaders* readers) {
        auto [it, fresh] = units_.try_emplace(key);
        auto& unit = it->second;
        if (!fresh && unit.seen == frame) throw std::runtime_error("Repeated live unit identity");
        unit.seen = frame;
        std::string fields;
        if (fresh) {
            unit.id = runtime.ReadString(Read(runtime, object, "get_id"));
            fields += ",\"id\":" + QuoteJson(unit.id);
        }
        const auto hp = readers ? readers->hp(runtime, object) : Fixed(runtime, object, "get_hp");
        if (fresh || unit.hp != hp) {
            if (!fresh) fields += ",\"hp_before_raw\":" + std::to_string(unit.hp);
            fields += ",\"hp_raw\":" + std::to_string(hp);
            unit.hp = hp;
        }
        const auto max_hp = readers ? readers->maximum(runtime, object) : Fixed(runtime, object, "get_maxHp");
        if (fresh || unit.max_hp != max_hp) {
            fields += ",\"max_hp_raw\":" + std::to_string(max_hp);
            unit.max_hp = max_hp;
        }
        auto grid = readers ? readers->grid(runtime, object) : Get<native::GridPosition>(runtime, object, "get_gridPosition");
        if (fresh || grid.row != unit.grid.row || grid.col != unit.grid.col) {
            fields += ",\"row\":" + std::to_string(grid.row) + ",\"col\":" + std::to_string(grid.col);
            unit.grid = grid;
        }
        if (key.first) {
            auto* skill = Reference(runtime, object, queries_.skill);
            if (skill) {
                const bool new_skill = !unit.sp.has_value();
                const auto sp = readers ? readers->sp(runtime, object) : Fixed(runtime, object, "get_sp");
                const auto max_sp = readers ? readers->max_sp(runtime, object) : Get<std::int32_t>(runtime, object, "get_maxSp");
                const bool ready = queries_.ready.Read(runtime, skill, side_, fast_values_, typed_count_);
                const bool active = readers ? readers->active(runtime, object) : Get<bool>(runtime, object, "get_isInSkillState");
                auto* data = Reference(runtime, object, queries_.skill_data);
                auto* id = data ? runtime.GetField<Object*>(data, "skillId") : nullptr;
                const auto skill_id = id ? runtime.ReadString(id) : std::string{};
                if (new_skill || skill_id != unit.skill_id)
                    fields += ",\"skill_id\":" + (skill_id.empty() ? "null" : QuoteJson(skill_id));
                if (sp != unit.sp) fields += ",\"sp_raw\":" + std::to_string(sp);
                if (new_skill || max_sp != unit.max_sp) fields += ",\"max_sp\":" + std::to_string(max_sp);
                if (new_skill || ready != unit.ready) fields += ready ? ",\"skill_ready\":true" : ",\"skill_ready\":false";
                if (new_skill || active != unit.active) fields += active ? ",\"in_skill\":true" : ",\"in_skill\":false";
                unit.skill_id = skill_id;
                unit.sp = sp;
                unit.max_sp = max_sp;
                unit.ready = ready;
                unit.active = active;
            } else if (fresh || unit.sp) {
                fields += ",\"skill_id\":null,\"sp_raw\":null,\"max_sp\":null,\"skill_ready\":null,\"in_skill\":null";
                unit.sp.reset();
            }
        } else {
            const auto position = readers ? readers->map(runtime, object) : Get<native::Vector2>(runtime, object, "get_mapPosition");
            if (fresh || position.x != unit.map.x || position.y != unit.map.y) {
                fields += ",\"map_x\":" + Position(position.x) + ",\"map_y\":" + Position(position.y);
                unit.map = position;
            }
        }
        if (!fields.empty()) Emit(UnitPrefix(fresh ? "appeared" : "changed", frame, key) + fields);
        if (Scouting()) ScoutUnit(runtime, object, key, frame, unit);
    }

    void ReadCollection(Runtime& runtime, Object* manager, bool character, std::uint32_t frame) {
        auto* collection = Reference(runtime, manager, character ? queries_.characters : queries_.enemies);
        if (!collection) throw std::runtime_error("Unit collection unavailable");
        const auto count = Get<std::int32_t>(runtime, collection, "get_count");
        for (std::int32_t i = 0; i < count; ++i) {
            std::array<void*, 1> args{&i};
            auto* object = Read(runtime, collection, "get_Item", args);
            if (!runtime.IsInstance(object, character ? character_ : enemy_)) continue;
            const auto uid = InstanceId(runtime, object);
            const auto* readers=Readers(runtime,object,character);
            const bool alive=readers ? readers->alive(runtime,object) :
                Get<bool>(runtime, object, character ? "get_alive" : "get_isAlive");
            if (!alive) {
                // A dying unit may still be in the collection. Never keep a
                // pointer for trying to read the reason once it is recycled.
                auto it = units_.find({character, uid});
                if (it != units_.end()) it->second.finish_reason = FinishReason(runtime, object);
                continue;
            }
            ObserveUnit(runtime, object, {character, uid}, frame, readers);
        }
    }

#include "battle_scout.inl"

public:
    BattleEvents() = default;
    BattleEvents(const BattleEvents&) = delete;
    BattleEvents& operator=(const BattleEvents&) = delete;
    ~BattleEvents() { Close(); }
    bool Open() const noexcept { return file_ != INVALID_HANDLE_VALUE; }
    std::optional<std::uint32_t> FirstExit() const noexcept { return first_exit_; }
    bool LeftThisFrame(std::string_view id) const noexcept {
        for (const auto& unit : left_this_frame_) if (unit == id) return true;
        return false;
    }
    bool Sampled() const noexcept { return last_.has_value(); }
    void SavePoint() {
        if (!last_) throw std::runtime_error("No sampled boundary");
        saved_at_ = last_;
        saved_units_ = units_;
        Emit(Prefix("lab_save", *last_));
        Flush();
    }
    void Rollback(std::uint32_t frame) {
        if (frame != saved_at_) throw std::runtime_error("Managed clock did not rewind");
        Emit(Prefix("lab_restore", frame) + ",\"from\":" + std::to_string(*last_));
        Flush();
        last_ = saved_at_;
        units_ = saved_units_;
        contiguous_ = false;
    }

    void Begin(HANDLE log, Runtime& runtime, const std::filesystem::path& directory,
               std::string_view identity, std::uint64_t session, std::string_view snapshot) noexcept {
        if (Open()) Fail("Previous experiment session did not finish");
        log_ = log;
        try {
            units_.clear();
            saved_units_.clear();
            saved_at_.reset();
            getters_.clear();
            fast_values_ = GetEnvironmentVariableW(L"ARKROGUE_SCREEN_FAST", nullptr, 0) &&
                !Scouting() &&
                !GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0);
            readers_.clear();
            queries_ = Queries{};
            typed_count_=0;
            first_.reset();
            last_.reset();
            first_exit_.reset();
            left_this_frame_.clear();
            frames_ = 0;
            modifier_sequence_ = 0;
            contiguous_ = !Scouting();
            buffer_.clear();
            std::filesystem::create_directories(directory);
            const auto path = directory / ("player-" + std::string(identity) + "-" +
                                           std::to_string(session) + ".events.jsonl");
            file_ = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr, CREATE_NEW,
                                FILE_ATTRIBUTE_NORMAL, nullptr);
            if (!Open()) throw std::runtime_error("Cannot create experiment event trace");
            Emit("{\"kind\":\"start\",\"schema\":\"arkrogue-experiment-events-v1\",\"session\":" +
                 std::to_string(session) + ",\"pid\":" + std::to_string(GetCurrentProcessId()) +
                 ",\"snapshot_sha256\":" + QuoteJson(snapshot) + ",\"scale\":4294967296");
            Flush();
            fp_ = runtime.FindClass("Torappu", "FP", "Torappu.Common");
            auto* entity = runtime.FindClass("Torappu.Battle", "Entity");
            if (runtime.FieldClass(entity, "m_hp") != fp_ ||
                runtime.FieldClass(entity, "<instanceUid>k__BackingField") !=
                    runtime.FindClass("System", "UInt32", "mscorlib") ||
                runtime.FieldClass(entity, "<finishReason>k__BackingField") !=
                    runtime.FindClass("Torappu.Battle", "Entity+FinishReason")) {
                throw std::runtime_error("Unexpected experimental entity field type");
            }
            character_ = runtime.FindClass("Torappu.Battle", "Character");
            enemy_ = runtime.FindClass("Torappu.Battle", "Enemy");
            side_ = runtime.GetStaticField<std::int32_t>(
                runtime.FindClass("Torappu", "PlayerSide", "Torappu.Common"), "DEFAULT");
        } catch (const std::exception& error) { Fail(error.what()); }
    }

    void Sample(Runtime& runtime, Object* controller) noexcept {
        if (!Open()) return;
        try {
            const auto frame = Frame(runtime);
            if (last_ == frame) return;
            left_this_frame_.clear();
            if (!first_) first_ = frame;
            if ((last_ && frame != *last_ + 1) || *first_ > 1) contiguous_ = false;
            auto* manager = Reference(runtime, controller, queries_.manager);
            if (!manager) throw std::runtime_error("Unit manager unavailable");
            const auto cost = queries_.cost.Read(runtime, controller, side_, fast_values_, typed_count_);
            const auto life = queries_.life.Read(runtime, controller, side_, fast_values_, typed_count_);
            Emit(Prefix("frame", frame) + ",\"cost\":" + std::to_string(cost) + ",\"life\":" + std::to_string(life));
            if (Scouting()) ScoutFrame(runtime, controller, frame);
            ReadCollection(runtime, manager, true, frame);
            ReadCollection(runtime, manager, false, frame);
            for (auto it = units_.begin(); it != units_.end();) {
                if (it->second.seen == frame) { ++it; continue; }
                const auto reason = it->second.finish_reason;
                if (it->first.first) left_this_frame_.push_back(it->second.id);
                Emit(UnitPrefix("left", frame, it->first) +
                     ",\"finish_reason\":" + (reason ? std::to_string(*reason) : "null"));
                it = units_.erase(it);
            }
            last_ = frame;
            ++frames_;
        } catch (const std::exception& error) { Fail(error.what()); }
    }

    void Enemy(Runtime& runtime, Object* enemy, std::string_view event) noexcept {
        if (!Open()) return;
        try {
            const Key key{false, InstanceId(runtime, enemy)};
            const auto frame = Frame(runtime);
            if (event == "enemy_exit" && !first_exit_) first_exit_ = frame;
            auto line = UnitPrefix(event, frame, key);
            if (event != "enemy_born") {
                const auto reason = FinishReason(runtime, enemy);
                const auto hp = runtime.GetField<std::int64_t>(enemy, "m_hp");
                line += ",\"finish_reason\":" + std::to_string(reason) + ",\"hp_raw\":" + std::to_string(hp);
                auto it = units_.find(key);
                if (it != units_.end()) it->second.finish_reason = reason;
            }
            Emit(std::move(line));
        } catch (const std::exception& error) { Fail(error.what()); }
    }

    std::optional<std::int64_t> HpBefore(Runtime& runtime, Object* entity) noexcept {
        try {
            if (runtime.IsInstance(entity, character_) || runtime.IsInstance(entity, enemy_))
                return runtime.GetField<std::int64_t>(entity, "m_hp");
        } catch (const std::exception& error) { Fail(error.what()); }
        return {};
    }

    void HpSet(Runtime& runtime, Object* entity, std::int64_t before, std::int64_t requested) noexcept {
        try {
            const auto after = runtime.GetField<std::int64_t>(entity, "m_hp");
            if (after == before) return;
            const Key key{runtime.IsInstance(entity, character_), InstanceId(runtime, entity)};
            experiment::HpAttribution attribution;
            std::string target;
            try {
                target = experiment::EntityId(runtime, entity);
                attribution.Read(runtime, entity, character_, enemy_, modifier_sequence_);
            } catch (const std::exception&) {
                attribution.reason = "read_error";
            }
            Emit(UnitPrefix("hp_set", Frame(runtime), key) +
                 ",\"hp_before_raw\":" + std::to_string(before) + ",\"hp_raw\":" + std::to_string(after) +
                 ",\"requested_hp_raw\":" + std::to_string(requested) +
                 ",\"target_id\":" + experiment::HpAttribution::Text(target) + attribution.Json());
        } catch (const std::exception& error) { Fail(error.what()); }
    }

    void Wave(Runtime& runtime, int wave) noexcept {
        if (!Open()) return;
        try {
            Emit(Prefix("wave_started", Frame(runtime)) + ",\"wave\":" + std::to_string(wave));
        } catch (const std::exception& error) { Fail(error.what()); }
    }

    void End(std::string_view outcome) noexcept {
        if (!Open()) return;
        try {
            Emit("{\"kind\":\"end\",\"frame\":" + (last_ ? std::to_string(*last_) : "null") +
                 ",\"first_frame\":" + (first_ ? std::to_string(*first_) : "null") +
                 ",\"outcome\":" + QuoteJson(outcome) + ",\"frames\":" + std::to_string(frames_) +
                 ",\"complete\":" + (last_ && contiguous_ ? "true" : "false"));
            Flush();
            Close();
            if (fast_values_) PlayerLog(log_, "screen_typed_readers=" + std::to_string(typed_count_));
        } catch (const std::exception& error) { Fail(error.what()); }
    }
};
}  // namespace ark
