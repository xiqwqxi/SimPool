#include "verify_operations.h"

#include "../../src/arkrogue/player/native/battle.h"
#include "../../src/arkrogue/player/native/battle_inspection.h"
#include "../../src/arkrogue/player/native/bootstrap.h"
#include "../../src/arkrogue/player/native/configuration.h"
#include "../../src/arkrogue/player/native/native_bindings.h"
#include <shellapi.h>

#include <array>
#include <algorithm>
#include <cstring>
#include <initializer_list>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

namespace ark {
namespace {
using il2cpp::Object;

// 本帧返回对象只在本帧保留，等待期间不持有上一帧的角色或场景对象。
struct OriginalCalls {
    il2cpp::Runtime& runtime;
    std::vector<il2cpp::RootHandle> roots;
    ~OriginalCalls() {
        for (auto iterator = roots.rbegin(); iterator != roots.rend(); ++iterator) runtime.Unroot(*iterator);
    }
    Object* Keep(Object* object) {
        if (object != nullptr) roots.push_back(runtime.Root(object));
        return object;
    }
    Object* Call(Object* object, std::string_view name, std::initializer_list<void*> args = {}) {
        std::vector<void*> values(args);
        return Keep(runtime.Call(object, name, values));
    }
    Object* Static(std::string_view namesp, std::string_view type, std::string_view name,
                   std::initializer_list<void*> args = {}) {
        std::vector<void*> values(args);
        return Keep(runtime.CallStatic(runtime.FindClass(namesp, type), name, values));
    }
    Object* Bound(Object* object, native::MethodId method,
                  std::initializer_list<void*> args = {}) {
        std::vector<void*> values(args);
        return Keep(runtime.Call(object, runtime.FindBoundMethod(method), values));
    }
    template <typename T> T Value(Object* object) {
        if (object == nullptr) throw std::runtime_error("Verification expected an original boxed value");
        T value{};
        std::memcpy(&value, runtime.Unbox(object), sizeof(value));
        return value;
    }
    std::int32_t Enum(std::string_view namesp, std::string_view type, std::string_view name,
                      std::string_view image = "Assembly-CSharp") {
        return runtime.GetStaticField<std::int32_t>(runtime.FindClass(namesp, type, image), name);
    }
    Object* Singleton(std::string_view namesp, std::string_view type) {
        return Keep(runtime.GetStaticField<Object*>(runtime.FindClass(namesp, type), "s_instance"));
    }
    Object* FindActive(std::string_view type_name) {
        std::array<void*, 1> type_args{Keep(runtime.NewString(type_name))};
        auto* type = Keep(runtime.CallStatic("System", "Type", "GetType", type_args, "mscorlib"));
        if (!type) throw std::runtime_error("Verification object type is unavailable: " + std::string(type_name));
        bool include_inactive = false;
        std::array<void*, 2> find_args{type, &include_inactive};
        return Keep(runtime.CallStatic("UnityEngine", "Object", "FindObjectOfType", find_args, "UnityEngine.CoreModule"));
    }
};

void Require(bool condition, std::string_view message) {
    if (!condition) throw std::runtime_error(std::string(message));
}

#if defined(ARKROGUE_PLAYER_VERIFY_SWITCHING)
std::filesystem::path VerificationArgument(std::wstring_view name) {
    int count = 0;
    auto** arguments = CommandLineToArgvW(GetCommandLineW(), &count);
    if (arguments == nullptr) throw std::runtime_error("Cannot parse switching verification arguments");
    std::filesystem::path result;
    for (int index = 1; index + 1 < count; ++index) {
        if (std::wstring_view(arguments[index]) == name) result = arguments[index + 1];
    }
    LocalFree(arguments);
    Require(result.is_absolute(), "Switching verification requires explicit absolute preparation record paths");
    return result;
}
#endif

}  // namespace

struct OperationVerification::Impl {
    enum class Step { Start, CheckPaused, Resume, Fast, Deploy, ConfirmDeployment,
                      WaitSkill, ConfirmSkill, Withdraw, ConfirmWithdrawal,
                      FirstFinish, Restart, SecondStart, SecondFinish, End, Quit, Done };
    Step step = Step::Start;
    ULONGLONG started_ms = 0;
    ULONGLONG step_started_ms = 0;
    std::uint32_t card_uid = 0;
    std::int32_t skill_triggers = 0;
    std::uint32_t paused_frame = 0;
    std::uintptr_t manager_identity = 0;
    std::uintptr_t manifest_identity = 0;
    std::uint64_t first_session = 0;
    std::optional<std::int32_t> quit_code;
#if defined(ARKROGUE_PLAYER_VERIFY_SWITCHING)
    enum class SwitchingStep { FirstStart, Deploy, FirstActiveEnd, WaitEmpty, RejectInput,
                               StartNext, WaitPlaying, WaitNatural, EndNatural, LastEmpty, Done };
    SwitchingStep switching_step = SwitchingStep::FirstStart;
    std::size_t next_battle = 0;
    std::array<std::filesystem::path, 2> next_records;
    std::filesystem::path rejected_record;
    std::filesystem::path unavailable_record;
    std::string first_scene;
    std::string previous_scene;
    std::string first_snapshot;
    std::vector<std::string> original_roster;
#endif

    void Event(HANDLE log, BattleStartup& battle, std::string_view name) {
        PlayerLog(log, "verification=session:" + std::to_string(battle.SessionNumber()) +
                       " event:" + std::string(name) + " elapsed_ms:" +
                       std::to_string(GetTickCount64() - started_ms));
    }

    void Next(Step next) { step = next; step_started_ms = GetTickCount64(); }


    Object* Character(OriginalCalls& original, Object* controller) {
        auto* units = original.Call(controller, "get_unitManager");
        return original.Call(units, "GetFirstCharacterByUid", {&card_uid});
    }

    Object* Skill(OriginalCalls& original, Object* controller) {
        auto* character = Character(original, controller);
        Require(character != nullptr, "Deployed operator disappeared before the skill check");
        return original.Call(character, "get_skill");
    }

    void RecordResult(OriginalCalls& original, Object* controller, BattleStartup& battle, HANDLE log) {
        auto result = original.Value<std::int32_t>(original.Bound(controller, native::MethodId::GetBattleResult));
        auto win = original.Enum("Torappu.Battle", "BattleController+GameResult", "WIN");
        auto lose = original.Enum("Torappu.Battle", "BattleController+GameResult", "LOSE");
        Require(result == win || result == lose, "Finished battle has no original win/loss result");
        Event(log, battle, result == win ? "original_result_win" : "original_result_lose");
    }

    void CheckIndex(OriginalCalls& original, bool capture) {
        auto* manager_type = original.runtime.FindClass("Torappu.Resource.AB", "ABResourceManager");
        auto* manager = original.Keep(original.runtime.CallStatic(manager_type, "get_instance"));
        auto* manifest = original.Call(manager, "get_resManifest");
        Require(manager != nullptr && manifest != nullptr, "Original resource manager or manifest is missing");
        if (capture) {
            manager_identity = reinterpret_cast<std::uintptr_t>(manager);
            manifest_identity = reinterpret_cast<std::uintptr_t>(manifest);
        } else {
            Require(manager_identity == reinterpret_cast<std::uintptr_t>(manager) &&
                    manifest_identity == reinterpret_cast<std::uintptr_t>(manifest),
                    "Restart replaced the original resource manager or complete index");
        }
    }

#if defined(ARKROGUE_PLAYER_VERIFY_FIRST_DEPLOY_COST)
    struct DeploymentCost {
        int raw;
        int quoted;
        int points;
        int one_shot_count;
    };
    std::optional<DeploymentCost> before_deployment;
    bool deployment_verified = false;
    bool window_paused = false;
    bool ended_on_timeout = false;

    DeploymentCost Cost(OriginalCalls& original, Object* controller, Object* card, int side) {
        auto* buffs = original.runtime.GetField<Object*>(card, "m_cardBuffs");
        const int count = buffs ? original.Value<int>(original.Call(buffs, "get_Count")) : 0;
        const int next_spawn = original.Enum("Torappu.Battle", "Deck+Card+CardBuff+LifeType", "UNTIL_NEXT_SPAWN");
        int one_shot = 0;
        for (int index = 0; index < count; ++index) {
            auto* buff = original.Call(buffs, "get_Item", {&index});
            if (buff && original.Value<int>(original.Call(buff, "get_lifeType")) == next_spawn) ++one_shot;
        }
        return {original.Value<int>(original.Call(card, "get_rawCost")),
                original.Value<int>(original.Call(card, "get_cost")),
                original.Value<int>(original.Call(controller, "GetCost", {&side})), one_shot};
    }
#endif


#if defined(ARKROGUE_PLAYER_VERIFY_SWITCHING)
    void CheckRelicInstances(OriginalCalls& original, BattleStartup& battle, Object* controller, HANDLE log) {
        auto& runtime = original.runtime;
        const auto& expected = battle.Configuration();
        auto* mode = original.Call(controller, "get_gameMode");
        auto* manager = original.Keep(runtime.GetField<Object*>(mode, "m_roguelikeManager"));
        auto* input = original.Keep(runtime.GetField<Object*>(manager, "m_input"));
        auto* submitted = original.Keep(runtime.GetField<Object*>(input, "relicBuffs"));
        auto* active = original.Call(manager, "get_relics");
        auto* player = original.Keep(runtime.GetField<Object*>(manager, "m_playerData"));
        auto* characters = original.Keep(runtime.GetField<Object*>(player, "characters"));

        auto expected_relics = expected.relics;
        if (expected.squad) expected_relics.push_back(*expected.squad);
        const auto submitted_count = original.Value<std::int32_t>(original.Call(submitted, "get_Count"));
        Require(static_cast<std::size_t>(submitted_count) == expected_relics.size(),
                "Original relic list retained another session's input");
        std::vector<Object*> definitions;
        for (std::int32_t index = 0; index < submitted_count; ++index) {
            auto* buff = original.Call(submitted, "get_Item", {&index});
            auto* definition = original.Keep(runtime.GetField<Object*>(buff, "relicData"));
            const auto& expected_relic = expected_relics[static_cast<std::size_t>(index)];
            Require(runtime.ReadString(original.Keep(runtime.GetField<Object*>(definition, "id"))) == expected_relic.id &&
                    runtime.GetField<std::int32_t>(buff, "layer") == expected_relic.layer,
                    "Original relic ID, layer or list order differs");
            definitions.push_back(definition);
        }

        const auto active_count = original.Value<std::int32_t>(original.Call(active, "get_Count"));
        for (const auto& choice : expected.entry.random_targets) {
            const auto& requested = expected_relics.at(static_cast<std::size_t>(choice.relic_index));
            auto* definition = definitions.at(static_cast<std::size_t>(choice.relic_index));
            auto* buffs = original.Keep(runtime.GetField<Object*>(definition, "buffs"));
            auto feature_index = choice.feature_index;
            auto* feature = original.Call(buffs, "get_Item", {&feature_index});
            Require(runtime.ReadString(original.Keep(runtime.GetField<Object*>(feature, "key"))) == choice.feature_key,
                    "Original effect slot has a different key");

            std::size_t ordinal = 0;
            std::size_t expected_matches = 0;
            for (std::size_t index = 0; index < definitions.size(); ++index) {
                if (definitions[index] != definition || expected_relics[index].layer != requested.layer) continue;
                if (index < static_cast<std::size_t>(choice.relic_index)) ++ordinal;
                ++expected_matches;
            }
            std::vector<Object*> matches;
            for (std::int32_t index = 0; index < active_count; ++index) {
                auto* relic = original.Call(active, "get_Item", {&index});
                if (original.Call(relic, "get_data") == feature &&
                    original.Value<std::int32_t>(original.Call(relic, "get_stackLayer")) == requested.layer) {
                    matches.push_back(relic);
                }
            }
            Require(matches.size() == expected_matches, "Original effect instances differ from the submitted duplicates");
            auto* cached = original.Keep(runtime.GetField<Object*>(matches.at(ordinal), "m_cachedCharacters"));
            Require(original.Value<std::int32_t>(original.Call(cached, "get_Count")) ==
                    static_cast<std::int32_t>(choice.operators.size()), "Original selected target count differs");
            for (std::size_t index = 0; index < choice.operators.size(); ++index) {
                auto target_index = static_cast<std::int32_t>(index);
                auto* target = original.Call(cached, "get_Item", {&target_index});
                Require(runtime.ReadString(original.Keep(runtime.GetField<Object*>(target, "id"))) == choice.operators[index],
                        "Original effect instance selected a different operator");
                bool current = false;
                for (std::size_t slot = 0; slot < runtime.ArrayLength(characters); ++slot) {
                    if (runtime.ArrayGetValue(characters, slot) == target) current = true;
                }
                Require(current, "Original effect retained an operator object from another battle");
                const auto uid = runtime.GetField<std::uint32_t>(target, "uniqueId");
                Event(log, battle, "relic_target index=" + std::to_string(choice.relic_index) +
                    " feature=" + std::to_string(feature_index) + " layer=" + std::to_string(requested.layer) +
                    " operator=" + choice.operators[index] + " uid=" + std::to_string(uid));
            }
        }
        const auto seed = expected.seed;
        const auto original_seed = original.Value<std::int32_t>(original.Call(controller, "get_randomSeed"));
        Require(original_seed == seed, "Original battle controller used a different seed");
        Event(log, battle, "relic_instances_checked inputs=" + std::to_string(submitted_count) +
            " active=" + std::to_string(active_count) + " seed=" + std::to_string(original_seed));
    }
#endif



#if defined(ARKROGUE_PLAYER_VERIFY_FIRST_DEPLOY_COST)
    Object* FirstDeployableTile(OriginalCalls& original, Object* controller, Object* card,
                                BattleStartup& battle, HANDLE log) {
        auto* map = original.Call(controller, "get_map");
        const int width = original.Value<int>(original.Call(map, "get_width"));
        const int height = original.Value<int>(original.Call(map, "get_height"));
        Require(width > 0 && height > 0 && width <= 64 && height <= 64, "Unexpected battle map dimensions");
        bool check_host = true, manual = true, ignore_advanced = false;
        for (int row = 0; row < height; ++row) {
            for (int col = 0; col < width; ++col) {
                auto* candidate = original.Call(map, "GetTile", {&row, &col});
                if (candidate && original.Value<bool>(original.Call(card, "CheckBuildable",
                        {candidate, &check_host, &manual, &ignore_advanced}))) {
                    Event(log, battle, "deploy_tile_" + std::to_string(row) + "_" + std::to_string(col));
                    return candidate;
                }
            }
        }
        throw std::runtime_error("The original card has no deployable tile");
    }
#endif


#if defined(ARKROGUE_PLAYER_VERIFY_FIRST_DEPLOY_COST)
    void TickFirstDeployCost(il2cpp::Runtime& runtime, BattleStartup& battle, HANDLE log) {
        if (deployment_verified) {
            if (ended_on_timeout && battle.State() == BattleStartupState::EnvironmentReady) quit_code = 0;
            if (!window_paused && GetTickCount64() - step_started_ms >= 900 &&
                battle.State() == BattleStartupState::Running) {
                OriginalCalls original{runtime, {}};
                auto* controller = original.Singleton("Torappu.Battle", "BattleController");
                bool paused = true;
                auto key = original.Enum("Torappu.Battle", "Consts+BattlePauseKey", "UI_CONTROLLER");
                original.Call(controller, "SetPaused", {&paused, &key});
                window_paused = true;
                Event(log, battle, "paused_with_operator_visible");
            }
            if (GetTickCount64() - step_started_ms > 90000 &&
                battle.State() == BattleStartupState::Running) {
                Require(battle.End(), "Could not end the verified deployment battle");
                ended_on_timeout = true;
            }
            return;
        }
        if (battle.State() != BattleStartupState::Running) return;
        if (!started_ms) started_ms = GetTickCount64();
        Require(GetTickCount64() - started_ms < 20000, "First-deployment check exceeded its battle time bound");
        const auto& relics = battle.Configuration().relics;
        Require(std::ranges::any_of(relics, [](const auto& relic) { return relic.id == "rogue_6_relic_book_3"; }),
                "The frozen battle must include Iron Guard's first-deployment discount");

        OriginalCalls original{runtime, {}};
        auto* controller = original.Singleton("Torappu.Battle", "BattleController");
        Require(controller, "Original battle controller is unavailable");
        auto side = original.Enum("Torappu", "PlayerSide", "DEFAULT", "Torappu.Common");
        auto* deck = original.Bound(controller, native::MethodId::GetSideDeck, {&side});
        auto* id = original.Keep(runtime.NewString("char_196_sunbr"));
        auto* card = original.Call(deck, "FindCardById", {id});
        Require(card, "The frozen battle must include Gummy");
        card_uid = original.Value<std::uint32_t>(original.Call(card, "get_uniqueId"));
        auto* manager = original.Call(controller, "get_unitManager");
        auto* unit = original.Call(manager, "GetFirstCharacterByUid", {&card_uid});
        if (!before_deployment) {
            Require(!unit, "Gummy was already deployed before the first-deployment check");
            if (!original.Value<bool>(original.Call(card, "get_readyToSpawn"))) return;
            auto* tile = FirstDeployableTile(original, controller, card, battle, log);
            const auto before = Cost(original, controller, card, side);
            Require(before.quoted < before.raw && before.one_shot_count > 0,
                    "The original card did not have a first-deployment discount");
            auto direction = original.Enum("Torappu", "SharedConsts+Direction", "RIGHT", "Torappu.Common");
            Require(original.Value<bool>(original.Call(controller, "PlayerOp_Spawn", {&card_uid, &direction, tile})),
                    "The original game rejected the deployment");
            const auto queued = Cost(original, controller, card, side);
            Require(queued.quoted == before.quoted && queued.one_shot_count == before.one_shot_count,
                    "The discount was consumed before the queued deployment executed");
            before_deployment = before;
            Event(log, battle, "deployment_queued raw=" + std::to_string(before.raw) +
                  " quoted=" + std::to_string(before.quoted) + " points=" + std::to_string(before.points) +
                  " first_spawn_effects=" + std::to_string(before.one_shot_count));
            return;
        }
        if (!unit) return;
        const auto after = Cost(original, controller, card, side);
        const auto paid = before_deployment->points - after.points;
        Event(log, battle, "deployment_confirmed paid=" + std::to_string(paid) +
              " points=" + std::to_string(after.points) + " raw=" + std::to_string(after.raw) +
              " next_cost=" + std::to_string(after.quoted) +
              " first_spawn_effects=" + std::to_string(after.one_shot_count));
        Require(paid == before_deployment->quoted, "Observed deployment points differ from the original card quote");
        Require(after.one_shot_count < before_deployment->one_shot_count && after.quoted > before_deployment->quoted,
                "The first-deployment discount was not consumed when the deployment completed");
        Event(log, battle, "first_deployment_cost_verified_waiting_for_window_check");
        deployment_verified = true;
        step_started_ms = GetTickCount64();
    }
#endif

#if defined(ARKROGUE_PLAYER_VERIFY_SWITCHING)
    void CheckConfiguredInput(OriginalCalls& original, BattleStartup& battle, Object* controller, HANDLE log) {
        const auto& expected = battle.Configuration();
        auto* input = original.Call(original.Singleton("Torappu.Battle", "BattleInOut"), "get_input");
        auto* level = original.Keep(original.runtime.GetField<Object*>(input, "levelData"));
        auto* expected_scene = original.Static("Torappu.Battle", "LevelUtils", "GetSceneName", {level});
        auto* scene = original.Keep(original.runtime.CallStatic("UnityEngine.SceneManagement", "SceneManager",
            "GetActiveScene", {}, "UnityEngine.CoreModule"));
        const auto actual_scene = original.runtime.ReadString(original.Call(scene, "get_name"));
        auto expected_name = original.runtime.ReadString(expected_scene);
        expected_name = expected_name.substr(expected_name.find_last_of('/') + 1);
        if (expected_name.ends_with(".unity")) expected_name.resize(expected_name.size() - 6);
        Require(actual_scene == expected_name, "Actual Unity scene differs from configured original level: actual=" +
                actual_scene + " expected=" + expected_name);
        if (battle.SessionNumber() == 1) first_scene = actual_scene;
        else {
            Require(previous_scene != actual_scene, "Switching retained the preceding map scene");
            if (battle.SessionNumber() == 3) Require(actual_scene == first_scene, "A-to-B-to-A did not return to the original map");
        }
        previous_scene = actual_scene;

        auto side = original.Enum("Torappu", "PlayerSide", "DEFAULT", "Torappu.Common");
        auto* cards = original.Call(original.Bound(controller, native::MethodId::GetSideDeck, {&side}), "get_cards");
        const auto count = original.Value<std::int32_t>(original.Call(cards, "get_Length"));
        Require(static_cast<std::size_t>(count) == expected.operators.size(), "New original deck retained a preceding roster size");
        std::vector<std::string> ids;
        for (std::int32_t index = 0; index < count; ++index) {
            auto* card = original.Keep(original.runtime.ArrayGetValue(cards, static_cast<std::size_t>(index)));
            auto* data = original.Call(card, "get_data");
            ids.push_back(original.runtime.ReadString(original.Keep(original.runtime.GetField<Object*>(data, "id"))));
        }
        std::vector<std::string> expected_ids;
        for (const auto& character : expected.operators) expected_ids.push_back(character.id);
        std::sort(ids.begin(), ids.end());
        std::sort(expected_ids.begin(), expected_ids.end());
        Require(ids == expected_ids, "Original deck does not contain the new configuration's operators");
        if (battle.SessionNumber() == 1) original_roster = ids;
        if (battle.SessionNumber() == 2) Require(ids != original_roster, "Representative B configuration did not change the roster");

        auto* mode = original.Keep(original.runtime.GetFieldValue(input, "gameModeMeta"));
        Require(mode != nullptr, "Original input lost its game mode metadata");
        auto* rogue = original.Keep(original.runtime.GetField<Object*>(mode, "extraData"));
        auto* meta = original.Keep(original.runtime.GetFieldValue(rogue, "meta"));
        Require(original.runtime.GetField<std::int32_t>(rogue, "hp") == expected.hp &&
                original.runtime.GetField<std::int32_t>(rogue, "maxHp") == expected.max_hp &&
                original.runtime.GetField<std::int32_t>(rogue, "shield") == expected.shield &&
                original.runtime.GetField<std::int32_t>(meta, "seed") == expected.seed &&
                original.runtime.GetField<std::int32_t>(meta, "gold") == expected.gold,
                "Original roguelike input retained preceding session values");
        const auto& entry = expected.entry;
        const auto& inventory = expected.topic_entry.scrap_inventory;
        Require(inventory && original.runtime.GetField<std::int32_t>(meta, "scrapInventoryCount") == inventory->count &&
                original.runtime.GetField<std::int32_t>(meta, "scrapInventoryLimit") == inventory->limit &&
                original.runtime.GetField<std::int32_t>(meta, "scrapInventoryValue") == inventory->value,
                "Original scrap inventory differs from the frozen entry state");
        auto* emergency = original.Keep(original.runtime.GetField<Object*>(meta, "employCharDict"));
        Require(original.Value<std::int32_t>(original.Call(emergency, "get_Count")) ==
                static_cast<std::int32_t>(entry.emergency_operators.size()), "Original emergency identities retained preceding state");
        std::int32_t one = 1;
        for (const auto& id : entry.emergency_operators) {
            auto* key = original.Keep(original.runtime.NewString(id));
            Require(original.Value<std::int32_t>(original.Call(emergency, "get_Item", {key})) == one,
                    "Original emergency identity differs from the selected operator");
        }
        auto* char_buffs = original.Keep(original.runtime.GetField<Object*>(meta, "charBuffs"));
        Require(original.Value<std::int32_t>(original.Call(char_buffs, "get_Count")) ==
                static_cast<std::int32_t>(entry.char_buffs.size()), "Original character buffs retained preceding state");
        auto* topic = original.Static("Torappu", "RoguelikeTopicDB", "get_data");
        auto* details = original.Keep(original.runtime.GetField<Object*>(topic, "details"));
        auto* topic_key = original.Keep(original.runtime.NewString("rogue_6"));
        auto* detail = original.Call(details, "get_Item", {topic_key});
        auto* definitions = original.Keep(original.runtime.GetField<Object*>(detail, "charBuffData"));
        for (std::size_t index = 0; index < entry.char_buffs.size(); ++index) {
            auto ordinal = static_cast<std::int32_t>(index);
            auto* buff = original.Call(char_buffs, "get_Item", {&ordinal});
            const auto& requested = entry.char_buffs[index];
            Require(original.runtime.ReadString(original.Keep(original.runtime.GetField<Object*>(buff, "charBuffId"))) == requested.id,
                    "Original character buff ID differs from the selected catalog record");
            auto* key = original.Keep(original.runtime.NewString(requested.id));
            auto* definition = original.Call(definitions, "get_Item", {key});
            Require(original.runtime.GetField<Object*>(buff, "buffs") == original.runtime.GetField<Object*>(definition, "buffs"),
                    "Character buff parameters were not taken from the original table");
            auto* targets = original.Keep(original.runtime.GetField<Object*>(buff, "charUniqueIds"));
            Require(original.Value<std::int32_t>(original.Call(targets, "get_Count")) ==
                    static_cast<std::int32_t>(requested.operators.size()), "Original character buff target count differs");
            for (std::size_t target = 0; target < requested.operators.size(); ++target) {
                auto target_index = static_cast<std::int32_t>(target);
                const auto uid = original.Value<std::uint32_t>(original.Call(targets, "get_Item", {&target_index}));
                bool found = false;
                for (std::int32_t card_index = 0; card_index < count; ++card_index) {
                    auto* data = original.Call(original.Keep(original.runtime.ArrayGetValue(cards, card_index)), "get_data");
                    if (original.runtime.GetField<std::uint32_t>(data, "uniqueId") == uid) {
                        found = original.runtime.ReadString(original.Keep(original.runtime.GetField<Object*>(data, "id"))) == requested.operators[target];
                    }
                }
                Require(found, "Character buff target is not the configured operator's actual battle instance");
            }
        }
        Event(log, battle, "original_inventory_emergency_and_bound_character_buffs_confirmed");
        CheckRelicInstances(original, battle, controller, log);
        Event(log, battle, "original_scene_roster_seed_relics_and_entry_state_confirmed");
    }

    void TickSwitching(il2cpp::Runtime& runtime, BattleStartup& battle, HANDLE log) {
        if (switching_step == SwitchingStep::Done) return;
        if (started_ms == 0) {
            started_ms = GetTickCount64();
            next_records = {VerificationArgument(L"--verify-next-battle"), VerificationArgument(L"--verify-return-battle")};
            rejected_record = VerificationArgument(L"--verify-rejected-battle");
            unavailable_record = VerificationArgument(L"--verify-unavailable-battle");
            PlayerLog(log, "verification=started method:original_api bounded_sessions:3 switching");
        }
        Require(GetTickCount64() - started_ms < 300000, "Three-session switching verification exceeded 300 seconds");
        Require(battle.State() != BattleStartupState::Failed, "Player failed during switching verification");
        OriginalCalls original{runtime, {}};
        auto* controller = original.Singleton("Torappu.Battle", "BattleController");
        switch (switching_step) {
        case SwitchingStep::FirstStart:
            if (battle.State() != BattleStartupState::Running) return;
            Require(battle.Configuration().stage_id == "ro6_n_1_1", "Switching case must start with representative map A");
            first_snapshot = battle.Configuration().snapshot_sha256;
            CheckIndex(original, true);
            CheckConfiguredInput(original, battle, controller, log);
            step_started_ms = GetTickCount64();
            switching_step = SwitchingStep::Deploy;
            break;
        case SwitchingStep::Deploy: {
            auto side = original.Enum("Torappu", "PlayerSide", "DEFAULT", "Torappu.Common");
            auto* deck = original.Bound(controller, native::MethodId::GetSideDeck, {&side});
            auto* cards = original.Call(deck, "get_cards");
            auto* card = original.Keep(runtime.ArrayGetValue(cards, 0));
            if (!original.Value<bool>(original.Call(card, "get_readyToSpawn"))) {
                Require(GetTickCount64() - step_started_ms < 30000, "First card did not naturally become deployable");
                return;
            }
            auto* map = original.Call(controller, "get_map");
            const auto width = original.Value<std::int32_t>(original.Call(map, "get_width"));
            const auto height = original.Value<std::int32_t>(original.Call(map, "get_height"));
            Require(width > 0 && height > 0 && width <= 64 && height <= 64, "Map exceeds bounded switching case dimensions");
            Object* tile = nullptr;
            bool check_host = true, manually = true, ignore_advanced = false;
            for (std::int32_t row = 0; row < height && tile == nullptr; ++row) {
                for (std::int32_t col = 0; col < width; ++col) {
                    auto* candidate = original.Bound(map, native::MethodId::GetMapTile, {&row, &col});
                    if (candidate != nullptr && original.Value<bool>(original.Bound(card, native::MethodId::CardCheckBuildable,
                            {candidate, &check_host, &manually, &ignore_advanced}))) { tile = candidate; break; }
                }
            }
            Require(tile != nullptr, "Original card found no valid deployment tile in map A");
            card_uid = original.Value<std::uint32_t>(original.Call(card, "get_uniqueId"));
            auto direction = original.Enum("Torappu", "SharedConsts+Direction", "RIGHT", "Torappu.Common");
            Require(original.Value<bool>(original.Bound(controller, native::MethodId::PlayerOpSpawn,
                {&card_uid, &direction, tile})), "Original deployment in map A was rejected");
            step_started_ms = GetTickCount64();
            switching_step = SwitchingStep::FirstActiveEnd;
            break;
        }
        case SwitchingStep::FirstActiveEnd:
            if (Character(original, controller) == nullptr) {
                Require(GetTickCount64() - step_started_ms < 5000, "Map A deployment did not become active");
                return;
            }
            Require(battle.End(), "Active-session end was rejected");
            Require(battle.LastRecordedSession() == 1 && !battle.LastRecordPath().empty(), "Active-session end did not archive its configuration and reason");
            Event(log, battle, "active_deployment_end_and_record_confirmed");
            switching_step = SwitchingStep::WaitEmpty;
            break;
        case SwitchingStep::WaitEmpty:
            if (battle.State() != BattleStartupState::EnvironmentReady) return;
            CheckIndex(original, false);
            switching_step = next_battle == 0 ? SwitchingStep::RejectInput : SwitchingStep::StartNext;
            break;
        case SwitchingStep::RejectInput: {
            const auto number = battle.SessionNumber();
            for (const auto& path : {rejected_record, unavailable_record}) {
                Require(!battle.Start(path), "Invalid or unprepared next configuration was accepted");
                Require(!battle.LastRequestError().empty() && battle.State() == BattleStartupState::EnvironmentReady &&
                        battle.SessionNumber() == number && battle.Configuration().snapshot_sha256 == first_snapshot,
                        "Rejected configuration damaged the idle environment or preceding configuration");
                Event(log, battle, "next_configuration_rejected_without_state_change");
            }
            switching_step = SwitchingStep::StartNext;
            break;
        }
        case SwitchingStep::StartNext:
            Require(battle.Start(next_records[next_battle]), "Prepared next configuration was rejected");
            Event(log, battle, "next_configuration_start_accepted");
            switching_step = SwitchingStep::WaitPlaying;
            break;
        case SwitchingStep::WaitPlaying:
            if (battle.State() != BattleStartupState::Running) return;
            Require(battle.SessionNumber() == next_battle + 2, "New configuration has the wrong session identity");
            Require(battle.Configuration().stage_id == (next_battle == 0 ? "ro6_n_1_2" : "ro6_n_1_1"), "Next prepared configuration selected the wrong stage");
            CheckIndex(original, false);
            CheckConfiguredInput(original, battle, controller, log);
            Require(Character(original, controller) == nullptr, "New scene retained the preceding deployed operator");
            { auto speed = original.Enum("Torappu.Battle", "SpeedLevel", "FAST");
              original.Bound(controller, native::MethodId::SetSpeedLevel, {&speed}); }
            Event(log, battle, "new_configuration_playing_same_process_and_index");
            switching_step = SwitchingStep::WaitNatural;
            break;
        case SwitchingStep::WaitNatural:
            if (!battle.PresentationComplete()) return;
            RecordResult(original, controller, battle, log);
            switching_step = SwitchingStep::EndNatural;
            break;
        case SwitchingStep::EndNatural:
            Require(battle.End(), "Natural end before switching was rejected");
            Require(battle.LastRecordedSession() == battle.SessionNumber(), "Natural end did not archive the correct session");
            ++next_battle;
            switching_step = next_battle == next_records.size() ? SwitchingStep::LastEmpty : SwitchingStep::WaitEmpty;
            break;
        case SwitchingStep::LastEmpty:
            if (battle.State() != BattleStartupState::EnvironmentReady) return;
            CheckIndex(original, false);
            Event(log, battle, "passed_a_b_a_changed_configuration_and_cleaned");
            switching_step = SwitchingStep::Done;
            quit_code = 0;
            break;
        case SwitchingStep::Done:
            break;
        }
    }
#endif

    void Tick(il2cpp::Runtime& runtime, BattleStartup& battle, HANDLE log,
              const std::filesystem::path& configuration) {
        if (step == Step::Done) return;
        if (started_ms == 0) {
            started_ms = GetTickCount64();
            step_started_ms = started_ms;
#if defined(ARKROGUE_PLAYER_VERIFY_SHUTDOWN)
            PlayerLog(log, "verification=started method:original_api bounded_sessions:1 shutdown_check");
#else
            PlayerLog(log, "verification=started method:original_api bounded_sessions:2");
#endif
        }
        Require(GetTickCount64() - started_ms < 300000, "Two-session API verification exceeded 300 seconds");
        Require(battle.State() != BattleStartupState::Failed, "Player session failed during API verification");
        OriginalCalls original{runtime, {}};
        auto* controller = original.Singleton("Torappu.Battle", "BattleController");
        const bool playing = battle.State() == BattleStartupState::Running;
        switch (step) {
        case Step::Start: {
            if (!playing) return;
            auto input = ReadBattleConfiguration(runtime, configuration);
            Require(input.stage_id == "ro6_n_1_2" && input.operators.size() == 3 &&
                    input.operators[2].id == "char_208_melan", "API verification requires its frozen representative configuration");
            first_session = battle.SessionNumber();
            CheckIndex(original, true);
            auto key = original.Enum("Torappu.Battle", "Consts+BattlePauseKey", "UI_CONTROLLER");
            bool paused = true;
            original.Call(controller, "SetPaused", {&paused, &key});
            paused_frame = original.Value<std::uint32_t>(original.Static("Torappu.Battle", "BattleController", "get_fixedFrameCnt"));
            Event(log, battle, "pause_requested");
            Next(Step::CheckPaused);
            break;
        }
        case Step::CheckPaused:
            Require(original.Value<bool>(original.Call(controller, "get_isPaused")),
                    "Original pause request did not pause the battle");
            Require(original.Value<std::uint32_t>(original.Static("Torappu.Battle", "BattleController", "get_fixedFrameCnt")) == paused_frame,
                    "Original simulation frame advanced during pause");
            if (GetTickCount64() - step_started_ms < 250) return;
            Event(log, battle, "pause_confirmed");
            Next(Step::Resume);
            break;
        case Step::Resume: {
            bool paused = false;
            auto key = original.Enum("Torappu.Battle", "Consts+BattlePauseKey", "UI_CONTROLLER");
            original.Call(controller, "SetPaused", {&paused, &key});
            Next(Step::Fast);
            break;
        }
        case Step::Fast: {
            Require(!original.Value<bool>(original.Call(controller, "get_isPaused")),
                    "Original resume request did not resume the battle");
            auto speed = original.Enum("Torappu.Battle", "SpeedLevel", "FAST");
            original.Bound(controller, native::MethodId::SetSpeedLevel, {&speed});
            Require(original.Value<std::int32_t>(original.Bound(controller, native::MethodId::GetSpeedLevel)) == speed,
                    "Original speed request was not applied");
            auto standard = original.Enum("Torappu.Battle", "SpeedLevel", "STANDARD");
            Require(standard != speed, "Original standard and fast enum values must differ");
            original.Bound(controller, native::MethodId::SetSpeedLevel, {&standard});
            Require(original.Value<std::int32_t>(original.Bound(controller, native::MethodId::GetSpeedLevel)) == standard,
                    "Original standard-speed request was not applied");
            original.Bound(controller, native::MethodId::SetSpeedLevel, {&speed});
            Event(log, battle, "resume_standard_and_fast_confirmed");
            Next(Step::Deploy);
            break;
        }
        case Step::Deploy: {
            auto side = original.Enum("Torappu", "PlayerSide", "DEFAULT", "Torappu.Common");
            auto* deck = original.Bound(controller, native::MethodId::GetSideDeck, {&side});
            auto* cards = original.Call(deck, "get_cards");
            auto count = original.Value<std::int32_t>(original.Call(cards, "get_Length"));
            Object* card = nullptr;
            for (std::int32_t index = 0; index < count; ++index) {
                auto* candidate = original.Keep(runtime.ArrayGetValue(cards, static_cast<std::size_t>(index)));
                auto* data = original.Call(candidate, "get_data");
                auto* id = original.Keep(runtime.GetField<Object*>(data, "id"));
                if (runtime.ReadString(id) == "char_208_melan") { card = candidate; break; }
            }
            Require(card != nullptr, "Original deck did not contain the selected operator card");
            if (!original.Value<bool>(original.Call(card, "get_readyToSpawn"))) {
                Require(GetTickCount64() - step_started_ms < 30000, "Original operator card did not naturally become ready to deploy");
                return;
            }
            card_uid = original.Value<std::uint32_t>(original.Call(card, "get_uniqueId"));
            auto* map = original.Call(controller, "get_map");
            const auto width = original.Value<std::int32_t>(original.Call(map, "get_width"));
            const auto height = original.Value<std::int32_t>(original.Call(map, "get_height"));
            Require(width > 0 && height > 0 && width <= 64 && height <= 64,
                    "Representative map dimensions exceed the bounded integration case");
            Object* tile = nullptr;
            bool check_host = true;
            bool spawn_manually = true;
            bool ignore_advanced = false;
            for (std::int32_t row = 0; row < height && tile == nullptr; ++row) {
                for (std::int32_t column = 0; column < width; ++column) {
                    auto* candidate = original.Bound(map, native::MethodId::GetMapTile, {&row, &column});
                    if (candidate != nullptr && original.Value<bool>(original.Bound(card, native::MethodId::CardCheckBuildable,
                            {candidate, &check_host, &spawn_manually, &ignore_advanced}))) {
                        tile = candidate;
                        Event(log, battle, "original_build_condition_confirmed_row_" + std::to_string(row) +
                              "_col_" + std::to_string(column));
                        break;
                    }
                }
            }
            Require(tile != nullptr, "Original build condition found no deployable tile for the selected operator");
            auto direction = original.Enum("Torappu", "SharedConsts+Direction", "RIGHT", "Torappu.Common");
            Require(original.Value<bool>(original.Bound(controller, native::MethodId::PlayerOpSpawn,
                    {&card_uid, &direction, tile})), "Original deployment request was rejected");
            Event(log, battle, "deployment_accepted");
            Next(Step::ConfirmDeployment);
            break;
        }
        case Step::ConfirmDeployment: {
            auto* character = Character(original, controller);
            if (character == nullptr) {
                Require(GetTickCount64() - step_started_ms < 5000, "Accepted deployment did not create an on-field operator");
                return;
            }
            Require(runtime.ReadString(original.Call(character, "get_characterId")) == "char_208_melan",
                    "Deployed operator identity differs from the requested card");
            Require(original.Value<std::uint32_t>(original.Call(character, "get_cardUid")) == card_uid,
                    "Deployed card UID differs from the accepted request");
            if (original.Call(character, "get_rootTile") == nullptr) {
                Require(GetTickCount64() - step_started_ms < 5000, "Deployed operator has no original root tile");
                return;
            }
            Event(log, battle, "deployment_confirmed");
            Next(Step::WaitSkill);
            break;
        }
        case Step::WaitSkill: {
            Require(playing, "Battle finished before manual skill became available");
            auto* skill = Skill(original, controller);
            auto side = original.Enum("Torappu", "PlayerSide", "DEFAULT", "Torappu.Common");
            if (!original.Value<bool>(original.Bound(skill, native::MethodId::SkillIsOpTriggerable, {&side}))) {
                Require(GetTickCount64() - step_started_ms < 90000, "Manual skill did not naturally become triggerable within 90 seconds");
                return;
            }
            skill_triggers = original.Value<std::int32_t>(original.Call(skill, "get_triggerCnt"));
            Require(original.Value<bool>(original.Bound(controller, native::MethodId::PlayerOpTrigSkill,
                    {Character(original, controller), nullptr})), "Original manual skill request was rejected");
            Event(log, battle, "skill_accepted");
            Next(Step::ConfirmSkill);
            break;
        }
        case Step::ConfirmSkill: {
            auto* skill = Skill(original, controller);
            if (original.Value<std::int32_t>(original.Call(skill, "get_triggerCnt")) <= skill_triggers ||
                !original.Value<bool>(original.Call(skill, "get_isAffecting"))) {
                Require(GetTickCount64() - step_started_ms < 5000, "Accepted skill request did not enter its original effect state");
                return;
            }
            Event(log, battle, "skill_effect_confirmed");
            Next(Step::Withdraw);
            break;
        }
        case Step::Withdraw:
            Require(original.Value<bool>(original.Bound(controller, native::MethodId::PlayerOpWithdraw,
                    {Character(original, controller)})), "Original withdrawal request was rejected");
            Event(log, battle, "withdrawal_accepted");
            Next(Step::ConfirmWithdrawal);
            break;
        case Step::ConfirmWithdrawal:
            if (Character(original, controller) != nullptr) {
                Require(GetTickCount64() - step_started_ms < 5000, "Accepted withdrawal did not remove the on-field operator");
                return;
            }
            Event(log, battle, "withdrawal_confirmed");
            Next(Step::FirstFinish);
            break;
        case Step::FirstFinish:
            if (!battle.PresentationComplete()) return;
            Require(battle.State() == BattleStartupState::Finished, "Presentation completed without original natural finish");
            RecordResult(original, controller, battle, log);
            Event(log, battle, "first_natural_finish_and_presentation_complete");
            Next(Step::Restart);
            break;
        case Step::Restart:
#if defined(ARKROGUE_PLAYER_VERIFY_SHUTDOWN)
            Next(Step::End);
#else
            Require(battle.Restart(), "Finished session restart was rejected");
            Event(log, battle, "restart_accepted");
            Next(Step::SecondStart);
#endif
            break;
        case Step::SecondStart:
            if (!playing) return;
            Require(battle.SessionNumber() == first_session + 1, "Restart did not create the next session identity");
            CheckIndex(original, false);
            Require(Character(original, controller) == nullptr, "Restart retained the previous on-field operator");
            Event(log, battle, "second_session_playing_same_process_and_index");
            Next(Step::SecondFinish);
            break;
        case Step::SecondFinish:
            if (!battle.PresentationComplete()) return;
            Require(battle.State() == BattleStartupState::Finished, "Second session did not finish naturally");
            RecordResult(original, controller, battle, log);
            Event(log, battle, "second_natural_finish_and_presentation_complete");
            Next(Step::End);
            break;
        case Step::End:
            Require(battle.End(), "Finished session end was rejected");
            Event(log, battle, "end_accepted");
            Next(Step::Quit);
            break;
        case Step::Quit:
            if (battle.State() != BattleStartupState::EnvironmentReady) return;
            CheckIndex(original, false);
#if defined(ARKROGUE_PLAYER_VERIFY_SHUTDOWN)
            Event(log, battle, "passed_single_session_cleaned_for_shutdown");
#else
            Event(log, battle, "passed_two_sessions_cleaned");
#endif
            step = Step::Done;
            quit_code = 0;
            break;
        case Step::Done:
            break;
        }
    }
};

OperationVerification::OperationVerification() : impl_(std::make_unique<Impl>()) {}
OperationVerification::~OperationVerification() = default;

std::optional<std::int32_t> OperationVerification::Tick(
    il2cpp::Runtime& runtime, BattleStartup& battle, HANDLE log,
    const std::filesystem::path& configuration) {
    try {
#if defined(ARKROGUE_PLAYER_VERIFY_FIRST_DEPLOY_COST)
        static_cast<void>(configuration);
        impl_->TickFirstDeployCost(runtime, battle, log);
#elif defined(ARKROGUE_PLAYER_VERIFY_SWITCHING)
        static_cast<void>(configuration);
        impl_->TickSwitching(runtime, battle, log);
#else
        impl_->Tick(runtime, battle, log, configuration);
#endif
    } catch (const std::exception& error) {
        PlayerLog(log, "verification=failed reason:" + std::string(error.what()));
        impl_->step = Impl::Step::Done;
        impl_->quit_code = 3;
    }
    return impl_->quit_code;
}
}  // namespace ark
