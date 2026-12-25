#include "battle_inspection.h"
#include "battle_inspection_format.h"
#include "native_bindings.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <sstream>
#include <stdexcept>

namespace ark {
namespace {

using il2cpp::Object;
using il2cpp::Runtime;
using inspection_format::Number;

template <class T>
T Value(Runtime& runtime, Object* value) {
    if (value == nullptr) throw std::runtime_error("Missing battle observation value");
    return *static_cast<const T*>(runtime.Unbox(value));
}

struct ActionId {
    int scheduler;
    int wave;
    int fragment;
    int action;
};

ActionId Id(Runtime& runtime, Object* action) {
    return runtime.GetField<ActionId>(action, "actionId");
}

float BattleTime(Runtime& runtime) {
    auto* clock = runtime.CallStatic("Torappu.Battle", "BattleController", "get_userFixedPlayTime");
    return Value<float>(runtime, runtime.Call(clock, "AsFloat"));
}

unsigned BattleFrame(Runtime& runtime) {
    return Value<unsigned>(runtime, runtime.CallStatic(
        "Torappu.Battle", "BattleController", "get_fixedFrameCnt"));
}

int Length(Runtime& runtime, Object* array) {
    return array ? Value<int>(runtime, runtime.Call(array, "get_Length")) : 0;
}

std::string OptionalString(Runtime& runtime, Object* value) {
    return value ? runtime.ReadString(value) : std::string{};
}

std::string EnemyName(Runtime& runtime, Object* scheduler, Object* key) {
    auto* map = runtime.GetField<Object*>(scheduler, "m_enemyMap");
    std::array<void*, 1> args{key};
    if (map && key && Value<bool>(runtime, runtime.Call(map, "ContainsKey", args))) {
        auto* entry = runtime.Call(map, "get_Item", args);
        auto* data = runtime.GetField<Object*>(entry, "data");
        if (data) {
            auto name = runtime.ReadString(runtime.GetField<Object*>(data, "name"));
            if (!name.empty()) return name;
        }
    }
    return OptionalString(runtime, key);
}

using native::Vector2;
using native::Vector3;

float Seconds(Runtime& runtime, Object* fixed) {
    return Value<float>(runtime, runtime.Call(fixed, "AsFloat"));
}

float AttackInterval(Runtime& runtime, float base_time, float attack_speed) {
    const auto* convert = runtime.FindBoundMethod(native::MethodId::FixedFromSingle);
    const auto to_fixed = [&](float value) {
        std::array<void*, 1> args{&value};
        return Value<std::int64_t>(runtime, runtime.Call(nullptr, convert, args));
    };
    auto interval = to_fixed(base_time);
    auto speed = to_fixed(attack_speed);
    std::array<void*, 2> args{&interval, &speed};
    return Seconds(runtime, runtime.CallStatic("Torappu.Battle", "BattleFormula", "CalculateAttackInterval", args));
}

Object* Camera(Runtime& runtime) {
    auto* controller = runtime.CallStatic("Torappu.Battle", "CameraController", "get_instance");
    return controller ? runtime.Call(controller, "get_camera") : nullptr;
}

Vector3 Project(Runtime& runtime, Object* camera, Vector3 world) {
    std::array<void*, 1> args{&world};
    return Value<Vector3>(runtime, runtime.Call(camera, "WorldToScreenPoint", args));
}

std::array<float, 2> Screen(Runtime& runtime) {
    return {static_cast<float>(Value<int>(runtime, runtime.CallStatic(
                "UnityEngine", "Screen", "get_width", {}, "UnityEngine.CoreModule"))),
            static_cast<float>(Value<int>(runtime, runtime.CallStatic(
                "UnityEngine", "Screen", "get_height", {}, "UnityEngine.CoreModule")))};
}

std::string UnitName(Runtime& runtime, Object* unit) {
    auto* id = runtime.Call(unit, "get_id");
    Object* data = nullptr;
    if (runtime.IsInstance(unit, runtime.FindClass("Torappu.Battle", "Enemy"))) {
        data = runtime.Call(unit, "get_data");
    } else if (id) {
        auto* database = runtime.CallStatic("Torappu", "CharacterDB", "get_instance");
        std::array<void*, 1> args{id};
        if (database) data = runtime.Call(database, "GetValueOrDefault", args);
        if (!data) {
            auto* tokens = runtime.CallStatic("Torappu", "TokenDB", "get_instance");
            if (tokens) data = runtime.Call(tokens, "GetValueOrDefault", args);
        }
    }
    if (data) {
        auto name = runtime.ReadString(runtime.GetField<Object*>(data, "name"));
        if (!name.empty()) return name;
    }
    return runtime.ReadString(id);
}

bool IsTrue(Runtime& runtime, Object* object, std::string_view method) {
    return Value<bool>(runtime, runtime.Call(object, method));
}

struct AttributeRow {
    const char* title;
    const char* field;
    const char* getter;
    const char* attribute_type;
    bool integer = false;
};

constexpr std::array<AttributeRow, 10> kAttributes{{
    {"生命上限", "maxHp", "get_maxHp", "MAX_HP", true},
    {"攻击力", "atk", "get_atk", "ATK", true},
    {"防御力", "def", "get_def", "DEF", true},
    {"法术抗性", "magicResistance", "get_magicResistance", "MAGIC_RESISTANCE"},
    {"阻挡数", "blockCnt", "get_blockCnt", "BLOCK_CNT", true},
    {"移动速度", "moveSpeed", "get_moveSpeed", "MOVE_SPEED"},
    {"攻击速度", "attackSpeed", "get_attackSpeed", "ATTACK_SPEED"},
    {"攻击间隔", "baseAttackTime", "get_attackTime", nullptr},
    {"部署费用", "cost", nullptr, nullptr, true},
    {"基础攻击间隔", "baseAttackTime", "get_baseAttackTime", "BASE_ATTACK_TIME"},
}};

std::string EscapeText(std::string value) {
    for (std::size_t index = 0; (index = value.find('<', index)) != std::string::npos; index += 3) {
        value.replace(index, 1, "＜");
    }
    return value;
}

Object* CardFor(Runtime& runtime, Object* controller, Object* unit) {
    std::array<void*, 1> entity{unit};
    auto* deck = runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetEntityDeck), entity);
    if (!deck) return nullptr;
    auto uid = Value<std::uint32_t>(runtime, runtime.Call(unit, "get_cardUid"));
    std::array<void*, 1> args{&uid};
    return runtime.Call(deck, "FindCard", args);
}

void Attributes(Runtime& runtime, Object* unit, bool character, Object* card,
                const BattleInspection::AttributeValues* baseline, std::ostream& out, std::vector<BattleInspection::Row>& rows) {
    const auto fixed = [&](std::string_view method) { return Seconds(runtime, runtime.Call(unit, method)); };
    out << "生命 " << Number(fixed("get_hp")) << " / " << Number(fixed("get_maxHp")) << "\n";
    if (character) {
        out << "技力 " << fixed("get_sp") << " / "
            << Value<int>(runtime, runtime.Call(unit, "get_maxSp")) << "\n";
    } else if (auto* blocker = runtime.Call(unit, "get_blocker")) {
        out << "被阻挡 · " << EscapeText(UnitName(runtime, blocker)) << "\n";
    } else if (IsTrue(runtime, unit, "get_isMovingBySelf")) out << "移动中\n";
    auto* attributes = runtime.Call(unit, "get_attributes");
    auto* enum_type = runtime.FindClass("Torappu", "AttributeType", "Torappu.Common");
    const auto raw = [&](const char* attribute) -> std::optional<float> {
        if (!attributes || !attribute) return std::nullopt;
        auto index = runtime.GetStaticField<int>(enum_type, attribute);
        std::array<void*, 1> args{&index};
        return Seconds(runtime, runtime.Call(attributes, "GetRawValue", args));
    };
    rows.push_back({"属性", {}, {"入场属性", "战斗基础", "当前"}, BattleInspection::Table::Attributes, true});
    for (std::size_t i = 0; i < kAttributes.size(); ++i) {
        const auto& stat = kAttributes[i];
        std::optional<float> current;
        if (i == 4) current = static_cast<float>(Value<int>(runtime, runtime.Call(unit, stat.getter)));
        else if (i == 5) current = Value<float>(runtime, runtime.Call(unit, stat.getter));
        else if (stat.getter) current = fixed(stat.getter);
        else if (card) current = static_cast<float>(Value<int>(runtime, runtime.Call(card, "get_cost")));
        if (!current) continue;
        auto prepared = raw(stat.attribute_type);
        if (i == 7) {
            const auto interval = raw("BASE_ATTACK_TIME");
            const auto speed = raw("ATTACK_SPEED");
            if (interval && speed) prepared = AttackInterval(runtime, *interval, *speed);
        } else if (i == 8 && card) {
            prepared = static_cast<float>(Value<int>(runtime, runtime.Call(card, "get_rawCost")));
        }
        const auto before = baseline ? (*baseline)[i] : std::nullopt;
        const auto number = [](std::optional<float> value) { return value ? Number(*value) : "未记录"; };
        rows.push_back({stat.title, {}, {number(before), number(prepared), Number(*current)},
                        BattleInspection::Table::Attributes});
    }
}

bool WaitType(int type) { return (type >= 1 && type <= 4) || type == 9; }

BattleInspection::AttributeValues ReadBaseline(Runtime& runtime, Object* data) {
    BattleInspection::AttributeValues values{};
    auto* attributes = data ? runtime.GetField<Object*>(data, "attributes") : nullptr;
    if (!attributes) return values;
    for (std::size_t i = 0; i < kAttributes.size(); ++i) {
        const auto& row = kAttributes[i];
        auto* value = runtime.GetFieldValue(attributes, row.field);
        auto* decrypted = runtime.Call(value, "GetDecrypted");
        values[i] = row.integer ? static_cast<float>(Value<int>(runtime, decrypted))
                                : Value<float>(runtime, decrypted);
    }
    values[7] = AttackInterval(runtime, *values[7], *values[6]);
    return values;
}

}  // namespace

void BattleInspection::CaptureInputBaselines(Runtime& runtime, Object* input, Object* original_level) {
    auto* level = runtime.GetField<Object*>(input, "levelData");
    auto* waves = runtime.GetField<Object*>(original_level ? original_level : level, "waves");
    prepared_waves_.resize(Length(runtime, waves));
    for (int w = 0; w < Length(runtime, waves); ++w) {
        auto* wave = runtime.ArrayGetValue(waves, w);
        auto* fragments = wave ? runtime.GetField<Object*>(wave, "fragments") : nullptr;
        for (int f = 0; f < Length(runtime, fragments); ++f) {
            auto* fragment = runtime.ArrayGetValue(fragments, f);
            auto* actions = fragment ? runtime.GetField<Object*>(fragment, "actions") : nullptr;
            for (int a = 0; a < Length(runtime, actions); ++a) {
                auto* action = runtime.ArrayGetValue(actions, a);
                if (!action || runtime.GetField<int>(action, "actionType") != 0) continue;
                auto id = OptionalString(runtime, runtime.GetField<Object*>(action, "key"));
                const auto count = runtime.GetField<int>(action, "count");
                if (id.empty() || count <= 0) continue;
                const bool random = !OptionalString(runtime, runtime.GetField<Object*>(action, "randomSpawnGroupKey")).empty()
                    || !OptionalString(runtime, runtime.GetField<Object*>(action, "randomSpawnGroupPackKey")).empty();
                prepared_waves_[w].push_back({f, std::move(id),
                    runtime.GetField<float>(action, "preDelay"), count, random});
            }
        }
        std::ranges::stable_sort(prepared_waves_[w], [](const PreparedSpawn& a, const PreparedSpawn& b) {
            return std::tuple(a.fragment, a.delay) < std::tuple(b.fragment, b.delay);
        });
    }
    auto* enemies = runtime.GetField<Object*>(level, "enemies");
    const auto remember_enemy = [&](Object* data) {
        if (!data) return;
        const auto key = OptionalString(runtime, runtime.Call(data, "get_keyInLevel"));
        if (key.empty() || enemy_baselines_.contains(key)) return;
        const auto name = OptionalString(runtime, runtime.GetField<Object*>(data, "name"));
        if (!name.empty()) prepared_enemy_names_.try_emplace(key, name);
        enemy_baselines_.try_emplace(key, ReadBaseline(runtime, data));
    };
    for (int i = 0; i < Length(runtime, enemies); ++i) {
        remember_enemy(runtime.ArrayGetValue(enemies, i));
    }
    auto* references = runtime.GetField<Object*>(level, "enemyDbRefs");
    auto* database = Length(runtime, references) ? runtime.CallStatic("Torappu", "EnemyDB", "get_instance") : nullptr;
    if (database) {
        for (int i = 0; i < Length(runtime, references); ++i) {
            auto* reference = runtime.ArrayGetValue(references, i);
            if (!reference) continue;
            Object* data = nullptr;
            std::array<void*, 2> args{reference, &data};
            if (Value<bool>(runtime, runtime.Call(database, "TryGet", args))) remember_enemy(data);
        }
    }
    auto* players = runtime.GetField<Object*>(input, "playerDataList");
    if (!players) return;
    const auto count = Value<int>(runtime, runtime.Call(players, "get_Count"));
    for (int i = 0; i < count; ++i) {
        std::array<void*, 1> index{&i};
        auto* player = runtime.Call(players, "get_Item", index);
        for (const auto* field : {"characters", "tokens"}) {
            auto* data = runtime.GetField<Object*>(player, field);
            for (int j = 0; j < Length(runtime, data); ++j) {
                auto* character = runtime.ArrayGetValue(data, j);
                if (!character) continue;
                const auto id = runtime.GetField<std::uint32_t>(character, "uniqueId");
                const auto values = ReadBaseline(runtime, character);
                if (id) character_baselines_.try_emplace(id, values);
                if (std::string_view(field) == "characters") {
                    const auto key = OptionalString(runtime, runtime.GetField<Object*>(character, "id"));
                    if (!key.empty()) roster_baselines_.try_emplace(key, values);
                }
            }
        }
    }
}

std::optional<BattleInspection::AttributeValues> BattleInspection::BaselineFor(
        Runtime& runtime, Object* data, bool enemy) const {
    if (enemy) {
        const auto key = OptionalString(runtime, runtime.Call(data, "get_keyInLevel"));
        if (const auto found = enemy_baselines_.find(key); found != enemy_baselines_.end()) return found->second;
    } else {
        const auto id = runtime.GetField<std::uint32_t>(data, "uniqueId");
        if (const auto found = character_baselines_.find(id); found != character_baselines_.end()) return found->second;
        if (!runtime.GetField<bool>(data, "isToken")) {
            const auto key = OptionalString(runtime, runtime.GetField<Object*>(data, "id"));
            if (const auto found = roster_baselines_.find(key); found != roster_baselines_.end()) return found->second;
        }
    }
    return std::nullopt;
}

void BattleInspection::RememberBaseline(Runtime& runtime, Object* unit, const AttributeValues& values) {
    if (unit) baselines_.try_emplace(
        Value<std::uint32_t>(runtime, runtime.Call(unit, "get_instanceUid")), values);
}

void BattleInspection::ClearSelection() {
    selected_.reset();
    overlapping_.clear();
}

void BattleInspection::Reset(std::uint64_t session) {
    session_ = session;
    spawned_.clear();
    enemies_.clear();
    extra_ = 0;
    active_wave_ = -1;
    waits_.clear();
    targets_.clear();
    ClearSelection();
    traces_.clear();
    baselines_.clear();
    enemy_baselines_.clear();
    prepared_enemy_names_.clear();
    character_baselines_.clear();
    roster_baselines_.clear();
    prepared_waves_.clear();
    sample_frame_ = 0;
}

std::optional<int> BattleInspection::WaveStarted(Runtime& runtime, Object* controller, Object* wave) {
    auto* scheduler = runtime.Call(controller, "get_scheduler");
    if (!scheduler || !wave) return std::nullopt;
    auto* waves = runtime.Call(scheduler, "get_waves");
    const int count = Length(runtime, waves);
    for (int i = 0; i < count; ++i) {
        if (runtime.ArrayGetValue(waves, i) == wave) {
            active_wave_ = i;
            return i;
        }
    }
    return std::nullopt;
}

std::uint32_t BattleInspection::FrameNumber(Runtime& runtime) {
    return BattleFrame(runtime);
}

std::uint32_t BattleInspection::UnitIdentity(Runtime& runtime, Object* unit) {
    return Value<std::uint32_t>(runtime, runtime.Call(unit, "get_instanceUid"));
}

BattleInspection::Frame BattleInspection::ReadFrame(Runtime& runtime, Object* controller) const {
    auto* scheduler = runtime.Call(controller, "get_scheduler");
    return {BattleFrame(runtime), BattleTime(runtime), IsTrue(runtime, controller, "get_isPaused"),
        scheduler ? Length(runtime, runtime.Call(scheduler, "get_waves")) : 0,
        active_wave_ >= 0 ? std::optional{active_wave_} : std::nullopt};
}

BattleInspection::UnitPage BattleInspection::ReadUnits(
        Runtime& runtime, Object* controller, bool character, int offset) const {
    constexpr int page_size = 32;
    auto* manager = runtime.Call(controller, "get_unitManager");
    auto* collection = manager ? runtime.Call(manager, character ? "get_characters" : "get_enemies") : nullptr;
    const auto count = collection ? Value<int>(runtime, runtime.Call(collection, "get_count")) : 0;
    UnitPage page{BattleFrame(runtime), count, std::nullopt, {}};
    const auto start = std::min(offset, count);
    const auto end = start + std::min(page_size, count - start);
    if (end < count) page.next_offset = end;
    for (int i = start; i < end; ++i) {
        std::array<void*, 1> index{&i};
        auto* unit = runtime.Call(collection, "get_Item", index);
        if (!unit) continue;
        page.units.push_back({i, UnitIdentity(runtime, unit), OptionalString(runtime, runtime.Call(unit, "get_id")),
            Seconds(runtime, runtime.Call(unit, "get_hp")),
            Seconds(runtime, runtime.Call(unit, "get_maxHp"))});
    }
    return page;
}

BattleInspection::UnitDetailsPage BattleInspection::ReadUnitDetails(
        Runtime& runtime, Object* controller, bool character, int offset) const {
    constexpr int page_size = 32;
    auto* manager = runtime.Call(controller, "get_unitManager");
    auto* collection = manager ? runtime.Call(manager, character ? "get_characters" : "get_enemies") : nullptr;
    const auto count = collection ? Value<int>(runtime, runtime.Call(collection, "get_count")) : 0;
    UnitDetailsPage page{BattleFrame(runtime), count, std::nullopt, {}};
    const auto start = std::min(offset, count);
    const auto end = start + std::min(page_size, count - start);
    if (end < count) page.next_offset = end;
    for (int i = start; i < end; ++i) {
        std::array<void*, 1> index{&i};
        auto* unit = runtime.Call(collection, "get_Item", index);
        if (!unit) continue;
        UnitDetail detail;
        detail.unit = {
            i,
            UnitIdentity(runtime, unit),
            OptionalString(runtime, runtime.Call(unit, "get_id")),
            Seconds(runtime, runtime.Call(unit, "get_hp")),
            Seconds(runtime, runtime.Call(unit, "get_maxHp")),
        };
        if (const auto baseline = baselines_.find(detail.unit.uid); baseline != baselines_.end()) {
            detail.baseline = baseline->second;
        } else if (character) {
            auto* data = runtime.Call(unit, "get_data");
            if (data) {
                if (const auto input = BaselineFor(runtime, data, false)) detail.baseline = *input;
            }
        }
        auto* card = character ? CardFor(runtime, controller, unit) : nullptr;
        for (std::size_t attribute = 0; attribute < kAttributes.size(); ++attribute) {
            const auto& stat = kAttributes[attribute];
            std::optional<float> current;
            if (attribute == 4) current = static_cast<float>(Value<int>(runtime, runtime.Call(unit, stat.getter)));
            else if (attribute == 5) current = Value<float>(runtime, runtime.Call(unit, stat.getter));
            else if (attribute == 8 && card) current = static_cast<float>(Value<int>(runtime, runtime.Call(card, "get_cost")));
            else if (stat.getter) current = Seconds(runtime, runtime.Call(unit, stat.getter));
            detail.attributes[attribute] = current;
        }
        page.units.push_back(std::move(detail));
    }
    return page;
}

BattleInspection::WaveSchedule BattleInspection::ReadWaveSchedule(Runtime& runtime, Object* controller) const {
    WaveSchedule result{BattleFrame(runtime), BattleTime(runtime),
        active_wave_ >= 0 ? std::optional{active_wave_} : std::nullopt, {}};
    auto* scheduler = runtime.Call(controller, "get_scheduler");
    auto* waves = scheduler ? runtime.Call(scheduler, "get_waves") : nullptr;
    // 原版预处理会筛选随机动作；计划与出场计数必须来自同一份运行时调度。
    for (int w = 0; w < Length(runtime, waves); ++w) {
        auto* wave = runtime.ArrayGetValue(waves, w);
        auto* fragments = wave ? runtime.GetField<Object*>(wave, "fragments") : nullptr;
        for (int f = 0; f < Length(runtime, fragments); ++f) {
            auto* fragment = runtime.ArrayGetValue(fragments, f);
            auto* actions = fragment ? runtime.GetField<Object*>(fragment, "actions") : nullptr;
            for (int a = 0; a < Length(runtime, actions); ++a) {
                auto* action = runtime.ArrayGetValue(actions, a);
                if (!action || runtime.GetField<int>(action, "actionType") != 0 ||
                    !runtime.GetField<bool>(action, "isValid")) continue;
                std::array<void*, 1> args{action};
                if (!Value<bool>(runtime, runtime.Call(scheduler, "CheckActionEnabled", args))) continue;
                auto enemy_id = OptionalString(runtime, runtime.GetField<Object*>(action, "key"));
                const int count = runtime.GetField<int>(action, "count");
                if (enemy_id.empty() || count <= 0) continue;
                const auto id = Id(runtime, action);
                const auto found = spawned_.find({id.scheduler, id.wave, id.fragment, id.action});
                const auto actual = found == spawned_.end() ? 0u : found->second.count;
                const bool random = !OptionalString(runtime, runtime.GetField<Object*>(action, "randomSpawnGroupKey")).empty()
                    || !OptionalString(runtime, runtime.GetField<Object*>(action, "randomSpawnGroupPackKey")).empty();
                const auto name = prepared_enemy_names_.find(enemy_id);
                result.spawns.push_back({w, f, enemy_id,
                    name == prepared_enemy_names_.end() ? enemy_id : name->second,
                    runtime.GetField<float>(action, "preDelay"), count, actual, random});
            }
        }
    }
    return result;
}

void BattleInspection::QueueAdvanced(Runtime& runtime, Object* queue, bool yielded) {
    const auto address = reinterpret_cast<std::uintptr_t>(queue);
    const auto frame = BattleFrame(runtime);
    std::erase_if(waits_, [&](const auto& pair) {
        return pair.second.queue == address || frame - pair.second.frame > 2;
    });
    if (!yielded) return;
    auto* wait = runtime.GetField<Object*>(queue, "<>2__current");
    auto* type = runtime.FindClass("Torappu.Battle", "AsyncUtil+<WaitWhileForFixedSeconds>d__1");
    if (!runtime.IsInstance(wait, type)) return;
    auto* item = runtime.GetFieldValue(queue, "<item>5__3");
    auto* action = runtime.GetField<Object*>(item, "data");
    if (!action || runtime.GetField<int>(action, "actionType") != 0 ||
        !runtime.GetField<bool>(action, "isValid")) return;
    const auto id = Id(runtime, action);
    waits_.insert_or_assign(reinterpret_cast<std::uintptr_t>(wait),
        QueueWait{address, {id.scheduler, id.wave, id.fragment, id.action}, frame, std::nullopt});
}

void BattleInspection::QueueWaitTick(Runtime& runtime, Object* wait, bool yielded) {
    const auto found = waits_.find(reinterpret_cast<std::uintptr_t>(wait));
    if (found == waits_.end()) return;
    if (!yielded) {
        waits_.erase(found);
        return;
    }
    const int left = runtime.GetField<int>(wait, "<frameCnt>5__2") -
                     runtime.GetField<int>(wait, "<frameI>5__3");
    const auto delta = Value<float>(runtime, runtime.CallStatic(
        "Torappu.Battle", "BattleController", "get_deltaPlayTime"));
    found->second.frame = BattleFrame(runtime);
    found->second.remaining = std::max(0, left) * delta;
}

void BattleInspection::EnemySpawned(Runtime& runtime, Object* enemy) {
    if (enemy == nullptr) return;
    auto* options = runtime.Call(enemy, "get_options");
    auto* action = runtime.GetField<Object*>(options, "actionData");
    auto* source = runtime.GetField<Object*>(options, "sourceScheduler");
    const auto uid = Value<std::uint32_t>(runtime, runtime.Call(enemy, "get_instanceUid"));
    if (!enemies_.insert(uid).second) return;
    if (auto* cursor = runtime.Call(enemy, "get_moveCursor")) CheckpointAdvanced(runtime, cursor, -2);
    if (action == nullptr || source == nullptr ||
        runtime.GetField<bool>(options, "isSummon")) {
        ++extra_;
        return;
    }
    const auto id = Id(runtime, action);
    auto& batch = spawned_[{id.scheduler, id.wave, id.fragment, id.action}];
    ++batch.count;
}

void BattleInspection::RecordPhase(Runtime& runtime, Object* enemy, PhaseKind kind, bool finish) {
    const auto uid = Value<std::uint32_t>(runtime, runtime.Call(enemy, "get_instanceUid"));
    auto& trace = traces_[uid];
    const auto now = BattleTime(runtime);
    auto* cursor = runtime.Call(enemy, "get_moveCursor");
    const auto route = cursor ? reinterpret_cast<std::uintptr_t>(runtime.Call(cursor, "get_route")) : 0;
    const bool changed_route = trace.route != route;
    trace.route = route;
    if (!trace.phases.empty()) {
        auto& previous = trace.phases.back();
        if (!previous.ended && !finish && !changed_route && previous.kind == kind) return;
        if (!previous.ended) previous.ended = now;
        // 同一帧内的消失、出现等控制切换不单独占据时间表。
        if (previous.started == now) trace.phases.pop_back();
    }
    if (!finish) trace.phases.push_back({kind, now, std::nullopt});
}

void BattleInspection::CheckpointAdvanced(Runtime& runtime, Object* cursor, int previous) {
    auto* enemy = runtime.GetField<Object*>(cursor, "m_obj");
    if (!runtime.IsInstance(enemy, runtime.FindClass("Torappu.Battle", "Enemy"))) return;
    const int current = runtime.GetField<int>(cursor, "m_cursor");
    if (current == previous) return;
    auto* nodes = runtime.GetField<Object*>(cursor, "m_checkpoints");
    auto* node = current >= 0 && current < Length(runtime, nodes) ? runtime.ArrayGetValue(nodes, current) : nullptr;
    auto* data = node ? runtime.Call(node, "get_data") : nullptr;
    const int type = data ? runtime.GetField<int>(data, "type") : -1;
    const auto kind = IsTrue(runtime, enemy, "get_isDisappeared") ? PhaseKind::Disappear
        : WaitType(type) ? PhaseKind::Wait : PhaseKind::Move;
    RecordPhase(runtime, enemy, kind);
}

void BattleInspection::EnemyDisappeared(Runtime& runtime, Object* enemy) {
    RecordPhase(runtime, enemy, PhaseKind::Disappear);
}

void BattleInspection::EnemyBorn(Runtime& runtime, Object* enemy) {
    if (auto* cursor = runtime.Call(enemy, "get_moveCursor")) CheckpointAdvanced(runtime, cursor, -2);
}

void BattleInspection::EnemyReachedExit(Runtime& runtime, Object* enemy) {
    RecordPhase(runtime, enemy, PhaseKind::Move, true);
}

void BattleInspection::SampleEnemies(Runtime& runtime, Object* controller) {
    const auto frame = BattleFrame(runtime);
    if (frame - sample_frame_ < 6) return;
    sample_frame_ = frame;
    auto* manager = runtime.Call(controller, "get_unitManager");
    auto* enemies = manager ? runtime.Call(manager, "get_enemies") : nullptr;
    const auto count = enemies ? Value<int>(runtime, runtime.Call(enemies, "get_count")) : 0;
    auto* enemy_type = runtime.FindClass("Torappu.Battle", "Enemy");
    for (int i = 0; i < count; ++i) {
        std::array<void*, 1> index{&i};
        auto* enemy = runtime.Call(enemies, "get_Item", index);
        if (!runtime.IsInstance(enemy, enemy_type) || !IsTrue(runtime, enemy, "get_isAlive")) continue;
        auto* cursor = runtime.Call(enemy, "get_moveCursor");
        if (!cursor) continue;
        const auto uid = Value<std::uint32_t>(runtime, runtime.Call(enemy, "get_instanceUid"));
        const auto route = reinterpret_cast<std::uintptr_t>(runtime.Call(cursor, "get_route"));
        if (const auto found = traces_.find(uid); found != traces_.end() && found->second.route == route) continue;
        CheckpointAdvanced(runtime, cursor, -2);
    }
}

void BattleInspection::ReadTargets(Runtime& runtime, Object* controller) {
    targets_.clear();
    auto* camera = Camera(runtime);
    auto* manager = runtime.Call(controller, "get_unitManager");
    if (!camera || !manager) return;
    const auto screen = Screen(runtime);
    if (screen[0] <= 0 || screen[1] <= 0) return;
    for (const bool friendly : {false, true}) {
        auto* units = runtime.Call(manager, friendly ? "get_characters" : "get_enemies");
        const auto count = units ? Value<int>(runtime, runtime.Call(units, "get_count")) : 0;
        for (int i = 0; i < count; ++i) {
            std::array<void*, 1> index{&i};
            auto* unit = runtime.Call(units, "get_Item", index);
            auto* type = runtime.FindClass("Torappu.Battle", friendly ? "Character" : "Enemy");
            if (!runtime.IsInstance(unit, type) || !IsTrue(runtime, unit, friendly ? "get_alive" : "get_isAlive")) continue;
            if (!friendly && (IsTrue(runtime, unit, "get_fogHideUIFlag") || IsTrue(runtime, unit, "get_isDisappeared"))) continue;
            if (friendly && runtime.IsInstance(unit, runtime.FindClass("Torappu.Battle", "Trap")) &&
                IsTrue(runtime, unit, "get_fogHideUIFlag")) continue;
            if (friendly && !IsTrue(runtime, unit, "get_isPlayerCharacter")) continue;
            const auto foot = Project(runtime, camera, Value<Vector3>(runtime, runtime.Call(unit, "get_worldPosition")));
            auto* mount = runtime.GetField<Object*>(unit, "m_headMountPoint");
            const auto head = mount ? Project(runtime, camera,
                Value<Vector3>(runtime, runtime.Call(mount, "get_worldPosition"))) : foot;
            if (foot.z <= 0 || head.z <= 0) continue;
            const float x = (foot.x + head.x) / (2.0f * screen[0]);
            const float y = 1.0f - (foot.y + head.y) / (2.0f * screen[1]);
            if (x < 0 || x > 1 || y < 0 || y > 1) continue;
            const float radius = std::clamp(std::abs(foot.y - head.y) / (2.0f * screen[1]), 0.026f, 0.085f);
            targets_.push_back({{friendly, Value<std::uint32_t>(runtime, runtime.Call(unit, "get_instanceUid"))},
                                x, y, radius, UnitName(runtime, unit)});
        }
    }
}

bool BattleInspection::Hit(float x, float y) const {
    return std::ranges::any_of(targets_, [&](const Target& target) {
        return std::abs(x - target.x) <= target.radius * 0.75f && std::abs(y - target.y) <= target.radius;
    });
}

void BattleInspection::Select(float x, float y) {
    overlapping_.clear();
    for (const auto& target : targets_) {
        if (std::abs(x - target.x) <= target.radius * 0.75f && std::abs(y - target.y) <= target.radius) {
            overlapping_.push_back(target);
        }
    }
    std::ranges::sort(overlapping_, [&](const Target& a, const Target& b) {
        return std::tuple(std::hypot(a.x - x, a.y - y), a.id) < std::tuple(std::hypot(b.x - x, b.y - y), b.id);
    });
    if (overlapping_.empty()) return;
    const auto current = selected_ ? std::ranges::find(overlapping_, *selected_, &Target::id) : overlapping_.end();
    selected_ = (current == overlapping_.end() || std::next(current) == overlapping_.end()
        ? overlapping_.front() : *std::next(current)).id;
}

void BattleInspection::AppendRoute(Runtime& runtime, Object* enemy, std::vector<Row>& rows) {
    const auto uid = Value<std::uint32_t>(runtime, runtime.Call(enemy, "get_instanceUid"));
    auto* cursor = runtime.Call(enemy, "get_moveCursor");
    if (!cursor || !runtime.Call(cursor, "get_route")) {
        rows.push_back({"当前无路线", {}});
        return;
    }
    rows.push_back({"路线阶段", {}, {"战斗时间", "持续时间", ""}, Table::Route, true});
    const auto name = [](PhaseKind kind) { return kind == PhaseKind::Move ? "移动" : kind == PhaseKind::Wait ? "停留" : "消失"; };
    const auto now = BattleTime(runtime);
    int ordinal = 0;
    if (const auto found = traces_.find(uid); found != traces_.end()) {
        for (const auto& phase : found->second.phases) {
            const auto duration = Number(std::max(0.0f, phase.ended.value_or(now) - phase.started), 1) + " 秒";
            rows.push_back({std::to_string(++ordinal) + " · " + name(phase.kind), {},
                {Number(phase.started, 1) + " 秒", phase.ended ? duration : "已持续 " + duration, ""}, Table::Route});
        }
    }
    auto* nodes = runtime.GetField<Object*>(cursor, "m_checkpoints");
    const int current = cursor ? runtime.GetField<int>(cursor, "m_cursor") : -1;
    std::optional<PhaseKind> previous;
    if (const auto found = traces_.find(uid); found != traces_.end() && !found->second.phases.empty()) {
        previous = found->second.phases.back().kind;
    }
    bool disappeared = IsTrue(runtime, enemy, "get_isDisappeared");
    for (int i = std::max(0, current + 1); i < Length(runtime, nodes); ++i) {
        auto* node = runtime.ArrayGetValue(nodes, i);
        auto* data = node ? runtime.Call(node, "get_data") : nullptr;
        const int type = data ? runtime.GetField<int>(data, "type") : -1;
        if (type == 6) { disappeared = false; continue; }
        if (type == 5) { disappeared = true; continue; }
        const auto kind = disappeared ? PhaseKind::Disappear : WaitType(type) ? PhaseKind::Wait : PhaseKind::Move;
        if (kind == PhaseKind::Move && previous == kind) continue;
        std::string duration = "—";
        if (type == 1) duration = "计划 " + Number(runtime.GetField<float>(data, "time"), 1) + " 秒";
        rows.push_back({std::to_string(++ordinal) + " · " + name(kind), {}, {"尚未开始", duration, ""}, Table::Route});
        previous = kind;
    }
}

BattleInspection::View BattleInspection::Unit(Runtime& runtime, Object* controller) {
    if (!selected_) return {"查看单位\n点击场上的敌人或我方单位", {}};
    const auto target = std::ranges::find(targets_, *selected_, &Target::id);
    if (target == targets_.end()) { ClearSelection(); return {"所选单位已离场", {}}; }
    auto* manager = runtime.Call(controller, "get_unitManager");
    auto uid = selected_->uid;
    std::array<void*, 1> id{&uid};
    auto* unit = runtime.Call(manager, selected_->friendly ? "GetFirstCharacterByInstanceUid" : "GetFirstEnemyByInstanceUid", id);
    if (!unit) { ClearSelection(); return {"所选单位已离场", {}}; }
    auto baseline = baselines_.find(uid);
    if (selected_->friendly && baseline == baselines_.end()) {
        auto* data = runtime.Call(unit, "get_data");
        if (data) {
            if (const auto input = BaselineFor(runtime, data, false)) baseline = baselines_.try_emplace(uid, *input).first;
        }
    }
    View result;
    std::ostringstream out;
    out << "<b>" << EscapeText(target->name) << "</b>\n";
    auto* card = selected_->friendly ? CardFor(runtime, controller, unit) : nullptr;
    Attributes(runtime, unit, selected_->friendly, card, baseline == baselines_.end() ? nullptr : &baseline->second, out, result.rows);
    if (overlapping_.size() > 1) {
        out << "重叠目标 · 再次点击切换（" << overlapping_.size() << " 个）\n";
    }
    out << "\n入场属性：建场前输入\n战斗基础：含关卡及本局规则\n当前：此刻实际属性";
    result.heading = out.str();
    if (!selected_->friendly) AppendRoute(runtime, unit, result.rows);
    return result;
}

BattleInspection::View BattleInspection::Waves(Runtime& runtime, Object* controller) {
    auto* scheduler = runtime.Call(controller, "get_scheduler");
    if (!scheduler) return {"等待调度器就绪", {}};
    auto* waves = runtime.Call(scheduler, "get_waves");
    const int total = Length(runtime, waves);
    const float now = BattleTime(runtime);
    const auto frame = BattleFrame(runtime);
    std::ostringstream out;
    out << "战斗 " << Number(now, 1) << " 秒";
    if (IsTrue(runtime, controller, "get_isPaused")) out << "（暂停）";
    if (active_wave_ >= 0) out << "\n当前第 " << active_wave_ + 1 << " / " << total << " 波";
    else out << "\n等待第一波（共 " << total << " 波）";
    if (extra_) out << "\n额外出场 " << extra_;
    out << "\n出怪组是一波内的调度分组，组内时间从该组开始计算";

    View result{out.str(), {}};
    const auto append_wave = [&](int wave_index, bool upcoming) {
        auto* wave = runtime.ArrayGetValue(waves, wave_index);
        if (!wave) return;
        result.rows.push_back({std::string(upcoming ? "接下来 · 第 " : "当前待出场 · 第 ")
            + std::to_string(wave_index + 1) + " 波", {}, {}, Table::None, true});
        const auto summary_index = result.rows.size();
        unsigned alive = 0, pending = 0, candidates = 0;
        if (!upcoming) {
            auto* manager = runtime.Call(controller, "get_unitManager");
            auto* live = manager ? runtime.Call(manager, "get_enemies") : nullptr;
            const int size = live ? Value<int>(runtime, runtime.Call(live, "get_count")) : 0;
            auto* enemy_type = runtime.FindClass("Torappu.Battle", "Enemy");
            for (int i = 0; i < size; ++i) {
                std::array<void*, 1> index{&i};
                auto* enemy = runtime.Call(live, "get_Item", index);
                if (!runtime.IsInstance(enemy, enemy_type) || !IsTrue(runtime, enemy, "get_isAlive")) continue;
                auto* options = runtime.Call(enemy, "get_options");
                auto* action = options ? runtime.GetField<Object*>(options, "actionData") : nullptr;
                if (action && runtime.GetField<Object*>(options, "sourceScheduler") == scheduler &&
                    !runtime.GetField<bool>(options, "isSummon") && Id(runtime, action).wave == wave_index) ++alive;
            }
            result.rows.push_back({"", {}});
        }
        const auto before = result.rows.size();
        auto* fragments = runtime.GetField<Object*>(wave, "fragments");
        const auto fragment_count = Length(runtime, fragments);
        for (int f = 0; f < fragment_count; ++f) {
            auto* fragment = runtime.ArrayGetValue(fragments, f);
            if (!fragment) continue;
            auto* actions = runtime.GetField<Object*>(fragment, "actions");
            const auto count = Length(runtime, actions);
            struct Entry { Object* action; Action id; float delay; std::string group; unsigned actual; };
            std::vector<Entry> entries;
            std::map<std::string, std::set<std::string>> groups;
            for (int a = 0; a < count; ++a) {
                auto* action = runtime.ArrayGetValue(actions, a);
                if (!action || runtime.GetField<int>(action, "actionType") != 0 ||
                    !runtime.GetField<bool>(action, "isValid")) continue;
                std::array<void*, 1> args{action};
                if (!Value<bool>(runtime, runtime.Call(scheduler, "CheckActionEnabled", args))) continue;
                const auto id = Id(runtime, action);
                const Action key{id.scheduler, id.wave, id.fragment, id.action};
                const auto found = spawned_.find(key);
                const unsigned actual = found == spawned_.end() ? 0 : found->second.count;
                const auto planned = runtime.GetField<int>(action, "count");
                if (planned <= 0 || actual >= static_cast<unsigned>(planned)) continue;
                const auto group = OptionalString(runtime, runtime.GetField<Object*>(action, "randomSpawnGroupKey"));
                auto pack = OptionalString(runtime, runtime.GetField<Object*>(action, "randomSpawnGroupPackKey"));
                if (!group.empty()) groups[group].insert(pack.empty() ? std::to_string(a) : pack);
                entries.push_back({action, key, runtime.GetField<float>(action, "preDelay")
                    + actual * runtime.GetField<float>(action, "interval"), group, actual});
            }
            if (entries.empty()) continue;
            std::ranges::stable_sort(entries, {}, &Entry::delay);
            result.rows.push_back({"出怪组 " + std::to_string(f + 1), {}, {}, Table::None, true});
            for (const auto& entry : entries) {
                auto* action = entry.action;
                auto* key = runtime.GetField<Object*>(action, "key");
                auto enemy_id = OptionalString(runtime, key);
                auto* enemy_map = runtime.GetField<Object*>(scheduler, "m_enemyMap");
                std::array<void*, 1> lookup{key};
                if (enemy_map && key && Value<bool>(runtime, runtime.Call(enemy_map, "ContainsKey", lookup))) {
                    auto* item = runtime.Call(enemy_map, "get_Item", lookup);
                    auto* data = runtime.GetField<Object*>(item, "data");
                    if (data) {
                        auto original_id = OptionalString(runtime, runtime.GetField<Object*>(data, "key"));
                        if (!original_id.empty()) enemy_id = std::move(original_id);
                    }
                }
                const bool candidate = !entry.group.empty() && groups[entry.group].size() > 1;
                const auto count_remaining = runtime.GetField<int>(action, "count") - entry.actual;
                if (candidate) ++candidates;
                else pending += count_remaining;
                std::string caption = EscapeText(EnemyName(runtime, scheduler, key)) + " ×" + std::to_string(count_remaining);
                caption += candidate ? "\n随机候选 · " : "\n";
                const auto waiting = std::ranges::find_if(waits_, [&](const auto& pair) {
                    return pair.second.action == entry.id && pair.second.remaining && frame - pair.second.frame <= 2;
                });
                if (waiting != waits_.end()) caption += "下一只 " + Number(*waiting->second.remaining, 1) + " 秒后";
                else caption += "本组开始后 " + Number(entry.delay, 1) + " 秒出场";
                result.rows.push_back({std::move(caption), std::move(enemy_id)});
            }
        }
        if (!upcoming) {
            result.rows[summary_index].text = "场上存活 " + std::to_string(alive) + " · 已确定待出场 " + std::to_string(pending);
            if (candidates) result.rows[summary_index].text += "\n另有随机候选 " + std::to_string(candidates) + " 批";
        }
        if (result.rows.size() != before) return;
        result.rows.push_back({"当前调度无已列出的批次", {}});
        if (!upcoming || static_cast<std::size_t>(wave_index) >= prepared_waves_.size()) return;
        for (const auto& entry : prepared_waves_[wave_index]) {
            auto* key = runtime.NewString(entry.enemy_id);
            const auto name = prepared_enemy_names_.find(entry.enemy_id);
            std::string caption = EscapeText(name == prepared_enemy_names_.end()
                ? EnemyName(runtime, scheduler, key) : name->second) + " ×" + std::to_string(entry.count);
            caption += entry.random ? "\n随机候选 · " : "\n条件批次 · ";
            caption += "出怪组 " + std::to_string(entry.fragment + 1)
                + " 开始后 " + Number(entry.delay, 1) + " 秒";
            result.rows.push_back({std::move(caption), entry.enemy_id});
        }
    };
    if (active_wave_ >= 0 && active_wave_ < total) append_wave(active_wave_, false);
    if (active_wave_ + 1 < total) append_wave(active_wave_ + 1, true);
    else result.heading += "\n无下一波";
    return result;
}

}  // namespace ark
