#include "battle_dev_channel.h"

#include "battle.h"
#include "battle_deployment.h"
#include "battle_diagnostics.h"
#include "bootstrap.h"
#include "configuration.h"
#include "il2cpp.h"
#include "native_bindings.h"
#include "protocol.h"
#include "screen_inbox.h"
#include "screen_stride.h"

#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <limits>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace ark {
namespace {

constexpr DWORD kRequestBufferBytes = 16384;
constexpr DWORD kResponseBufferBytes = 131072;
constexpr ULONGLONG kIdleDisconnectMs = 2000;
using StepInbox = ScreenInbox<kRequestBufferBytes, kIdleDisconnectMs>;

std::string EncodeFloat(float value) {
    if (!std::isfinite(value)) return "null";
    char buffer[32];
    const auto encoded = std::to_chars(buffer, buffer + sizeof(buffer), value);
    if (encoded.ec != std::errc{}) return "null";
    return {buffer, encoded.ptr};
}

template <typename T>
T UnboxValue(il2cpp::Runtime& runtime, il2cpp::Object* value) {
    if (value == nullptr) throw std::runtime_error("Missing managed value");
    return *static_cast<const T*>(runtime.Unbox(value));
}

std::string OptionalManagedString(il2cpp::Runtime& runtime, il2cpp::Object* value) {
    return value ? runtime.ReadString(value) : std::string{};
}

float FixedAsFloat(il2cpp::Runtime& runtime, il2cpp::Object* boxed_fp) {
    if (boxed_fp == nullptr) return 0.0f;
    return UnboxValue<float>(runtime, runtime.Call(boxed_fp, "AsFloat"));
}

std::int32_t PlayerSideDefault(il2cpp::Runtime& runtime) {
    auto* side_type = runtime.FindClass("Torappu", "PlayerSide", "Torappu.Common");
    return runtime.GetStaticField<std::int32_t>(side_type, "DEFAULT");
}

std::int32_t PauseKeyUiController(il2cpp::Runtime& runtime) {
    auto* key_type = runtime.FindClass("Torappu.Battle", "Consts+BattlePauseKey");
    return runtime.GetStaticField<std::int32_t>(key_type, "UI_CONTROLLER");
}

void SetControllerPaused(il2cpp::Runtime& runtime, il2cpp::Object* controller, bool paused) {
    auto key = PauseKeyUiController(runtime);
    std::array<void*, 2> args{&paused, &key};
    runtime.Call(controller, "SetPaused", args);
}

std::string_view DirectionName(std::int32_t value) noexcept {
    switch (value) {
    case 0: return "up";
    case 1: return "right";
    case 2: return "down";
    case 3: return "left";
    default: return "invalid";
    }
}

std::optional<std::int32_t> ParseDirection(il2cpp::Runtime& runtime, std::string_view text) {
    const char* field = nullptr;
    if (text == "up" || text == "UP") field = "UP";
    else if (text == "right" || text == "RIGHT") field = "RIGHT";
    else if (text == "down" || text == "DOWN") field = "DOWN";
    else if (text == "left" || text == "LEFT") field = "LEFT";
    else return std::nullopt;
    auto* dir_type = runtime.FindClass("Torappu", "SharedConsts+Direction", "Torappu.Common");
    return runtime.GetStaticField<std::int32_t>(dir_type, field);
}

std::string_view SpeedLevelName(std::int32_t value) noexcept {
    switch (value) {
    case 0: return "slow_motion";
    case 1: return "standard";
    case 2: return "fast";
    case 3: return "super_fast";
    default: return "unknown";
    }
}

std::string_view CardStateName(std::int32_t value) noexcept {
    switch (value) {
    case 0: return "NONE";
    case 1: return "READY";
    case 2: return "USING";
    case 3: return "RESPAWNING";
    case 4: return "QUEUING";
    default: return "UNKNOWN";
    }
}

std::string_view BuildableTypeName(std::int32_t value) noexcept {
    switch (value) {
    case 0: return "NONE";
    case 1: return "MELEE";
    case 2: return "RANGED";
    case 3: return "ALL";
    default: return "UNKNOWN";
    }
}

std::string_view PassableMaskName(std::int32_t value) noexcept {
    switch (value) {
    case 0: return "NONE";
    case 1: return "WALK_ONLY";
    case 2: return "FLY_ONLY";
    case 3: return "ALL";
    default: return "UNKNOWN";
    }
}

class RootScope final {
public:
    explicit RootScope(il2cpp::Runtime& runtime) : runtime_(runtime) {}
    ~RootScope() {
        for (auto it = roots_.rbegin(); it != roots_.rend(); ++it) {
            try {
                runtime_.Unroot(*it);
            } catch (...) {
            }
        }
    }
    RootScope(const RootScope&) = delete;
    RootScope& operator=(const RootScope&) = delete;

    il2cpp::Object* Hold(il2cpp::Object* object) {
        if (object != nullptr) roots_.push_back(runtime_.Root(object));
        return object;
    }

private:
    il2cpp::Runtime& runtime_;
    std::vector<il2cpp::RootHandle> roots_;
};

class RequestJson final {
public:
    RequestJson(il2cpp::Runtime& runtime, std::string_view text)
        : runtime_(runtime), scope_(runtime) {
        auto* type = runtime_.FindClass("Newtonsoft.Json.Linq", "JObject", "Newtonsoft.Json");
        std::array<void*, 1> args{scope_.Hold(runtime_.NewString(text))};
        root_ = scope_.Hold(runtime_.CallStatic(type, "Parse", args));
        if (root_ == nullptr || Kind(root_) != KindValue("Object")) {
            throw std::runtime_error("Request must be a JSON object");
        }
    }

    bool Has(std::string_view name) {
        return GetToken(name) != nullptr;
    }

    std::optional<std::string> OptionalString(std::string_view name) {
        auto* token = GetToken(name);
        if (token == nullptr || Kind(token) == KindValue("Null")) return std::nullopt;
        if (Kind(token) != KindValue("String")) {
            throw std::runtime_error("Expected string for field: " + std::string(name));
        }
        return runtime_.ReadString(runtime_.Call(token, "get_Value"));
    }

    std::string RequiredString(std::string_view name) {
        auto value = OptionalString(name);
        if (!value || value->empty()) {
            throw std::runtime_error("Missing required string field: " + std::string(name));
        }
        return *value;
    }

    std::optional<std::int64_t> OptionalInt64(std::string_view name) {
        auto* token = GetToken(name);
        if (token == nullptr || Kind(token) == KindValue("Null")) return std::nullopt;
        if (Kind(token) != KindValue("Integer")) {
            throw std::runtime_error("Expected integer for field: " + std::string(name));
        }
        const auto text = runtime_.ReadString(scope_.Hold(runtime_.Call(token, "ToString")));
        std::int64_t value = 0;
        const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
        if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size()) {
            throw std::runtime_error("Invalid integer for field: " + std::string(name));
        }
        return value;
    }

    std::optional<std::uint64_t> OptionalUInt64(std::string_view name) {
        auto* token = GetToken(name);
        if (token == nullptr || Kind(token) == KindValue("Null")) return std::nullopt;
        if (Kind(token) != KindValue("Integer")) {
            throw std::runtime_error("Expected unsigned integer for field: " + std::string(name));
        }
        const auto text = runtime_.ReadString(scope_.Hold(runtime_.Call(token, "ToString")));
        std::uint64_t value = 0;
        const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
        if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size()) {
            throw std::runtime_error("Invalid unsigned integer for field: " + std::string(name));
        }
        return value;
    }

    std::optional<double> OptionalDouble(std::string_view name) {
        auto* token = GetToken(name);
        if (token == nullptr || Kind(token) == KindValue("Null")) return std::nullopt;
        const auto kind = Kind(token);
        if (kind != KindValue("Integer") && kind != KindValue("Float")) {
            throw std::runtime_error("Expected number for field: " + std::string(name));
        }
        std::array<void*, 1> args{token};
        auto* boxed = scope_.Hold(
            runtime_.Call(nullptr, runtime_.FindBoundMethod(native::MethodId::JsonNumber), args));
        const double value = UnboxValue<double>(runtime_, boxed);
        if (!std::isfinite(value)) {
            throw std::runtime_error("Non-finite number for field: " + std::string(name));
        }
        return value;
    }

private:
    il2cpp::Object* GetToken(std::string_view name) {
        std::array<void*, 1> args{scope_.Hold(runtime_.NewString(name))};
        return runtime_.Call(root_, "GetValue", args);
    }

    std::int32_t KindValue(std::string_view name) {
        auto* type = runtime_.FindClass("Newtonsoft.Json.Linq", "JTokenType", "Newtonsoft.Json");
        return runtime_.GetStaticField<std::int32_t>(type, name);
    }

    std::int32_t Kind(il2cpp::Object* token) {
        return UnboxValue<std::int32_t>(runtime_, runtime_.Call(token, "get_Type"));
    }

    il2cpp::Runtime& runtime_;
    RootScope scope_;
    il2cpp::Object* root_ = nullptr;
};

struct CommandFailure : std::runtime_error {
    std::string code;
    CommandFailure(std::string code_value, std::string message)
        : std::runtime_error(std::move(message)), code(std::move(code_value)) {}
};

std::int32_t PendingOpsCount(il2cpp::Runtime& runtime, il2cpp::Object* controller) {
    if (controller == nullptr) return 0;
    auto* op_queue = runtime.GetField<il2cpp::Object*>(controller, "m_playerOpQueue");
    if (op_queue == nullptr) return 0;
    auto* queue = runtime.GetField<il2cpp::Object*>(op_queue, "m_queue");
    if (queue == nullptr) return 0;
    return UnboxValue<std::int32_t>(runtime, runtime.Call(queue, "get_Count"));
}

bool ControllerPlaying(il2cpp::Runtime& runtime, il2cpp::Object* controller) {
    return controller != nullptr && UnboxValue<bool>(runtime, runtime.Call(controller, "get_isPlaying"));
}

std::string SerializeDiagnosticsSummary(const BattleDiagnostics::SummaryData& summary) {
    return "{\"current_bgm\":" + QuoteJson(summary.current_bgm) +
           ",\"bgm_switch_count\":" + std::to_string(summary.bgm_switch_count) +
           ",\"log_error_count\":" + std::to_string(summary.log_error_count) +
           ",\"log_exception_count\":" + std::to_string(summary.log_exception_count) +
           ",\"resource_failure_count\":" + std::to_string(summary.resource_failure_count) +
           ",\"dropped_count\":" + std::to_string(summary.dropped_count) +
           ",\"latest_sequence\":" + std::to_string(summary.latest_sequence) + "}";
}

}  // namespace

struct BattleDevChannel::Impl {
    bool commands_enabled = false;
    bool diagnostics_enabled = false;
    HANDLE pipe = INVALID_HANDLE_VALUE;
    std::unique_ptr<StepInbox> inbox;
    bool connected = false;
    bool announced = false;
    bool answered = false;
    ULONGLONG connected_ms = 0;

    // A single outstanding request owns the dev pipe. Unity continues to
    // run its normal FixedUpdate loop and the separate control pipe stays live.
    struct StepReply {
        std::string header;
        std::uint64_t session;
        ULONGLONG deadline;
        bool has_command;
        std::uint32_t cursor;
        bool clock_error = false;
    };
    std::optional<StepReply> pending_step;
    bool step_active = false;
    unsigned step_batch = 1;
    bool scripted = false;
    bool screen_opening = false;
    std::optional<std::uint64_t> opened_session;
    std::optional<std::uint64_t> hold_session;
    std::optional<std::uint64_t> pause_after_fixed;
    std::optional<std::int32_t> observed_seed;
    std::uint64_t observed_session = 0;
    std::uint64_t step_session = 0;
    std::optional<std::uint32_t> step_target_frame;
    std::optional<float> step_target_time;
    bool until_exit = false;
    std::string until_left;
    std::string_view screen_hit;

    ~Impl() {
        inbox.reset();
        if (pipe != INVALID_HANDLE_VALUE) CloseHandle(pipe);
    }

    bool Enabled() const noexcept { return commands_enabled || diagnostics_enabled; }

    void ClearStep() noexcept {
        step_active = false;
        step_session = 0;
        step_target_frame.reset();
        step_target_time.reset();
        until_exit = false;
        until_left.clear();
    }

    std::string Header(bool ok, std::string_view cmd) const {
        return "{\"schema\":" + QuoteJson(PlayerDevChannelSchema) +
               ",\"ok\":" + (ok ? "true" : "false") +
               ",\"cmd\":" + QuoteJson(cmd) +
               ",\"pid\":" + std::to_string(GetCurrentProcessId());
    }

    std::string ErrorReply(std::string_view cmd, std::string_view error,
                           std::string_view message) const {
        return Header(false, cmd) +
               ",\"error\":" + QuoteJson(error) +
               ",\"message\":" + QuoteJson(message) + "}\n";
    }

    il2cpp::Object* RequirePlayingController(BattleStartup& battle, il2cpp::Runtime& runtime) const {
        auto* controller = battle.ObservedController();
        if (battle.State() != BattleStartupState::Running || !ControllerPlaying(runtime, controller)) {
            throw CommandFailure("battle_not_playing",
                                 "Battle is not in Running/PLAYING state");
        }
        return controller;
    }

    il2cpp::Object* FindDeckCard(il2cpp::Runtime& runtime, il2cpp::Object* controller,
                                 std::optional<std::uint32_t> card_uid,
                                 const std::optional<std::string>& char_id) const {
        auto side = PlayerSideDefault(runtime);
        std::array<void*, 1> side_args{&side};
        auto* deck = runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetSideDeck),
                                  side_args);
        if (deck == nullptr) throw CommandFailure("deck_unavailable", "Battle deck is unavailable");

        if (card_uid) {
            std::uint32_t uid = *card_uid;
            std::array<void*, 1> args{&uid};
            auto* card = runtime.Call(deck, "FindCard", args);
            if (card == nullptr) {
                throw CommandFailure("card_not_found",
                                     "No card with unique_id=" + std::to_string(uid));
            }
            return card;
        }
        if (!char_id || char_id->empty()) {
            throw CommandFailure("invalid_request", "deploy requires card_uid or char_id");
        }
        auto* cards = runtime.Call(deck, "get_cards");
        const auto len = runtime.ArrayLength(cards);
        il2cpp::Object* matched = nullptr;
        std::size_t match_count = 0;
        for (std::size_t i = 0; i < len; ++i) {
            auto* card = runtime.ArrayGetValue(cards, i);
            if (card == nullptr) continue;
            if (OptionalManagedString(runtime, runtime.Call(card, "get_key")) == *char_id) {
                matched = card;
                ++match_count;
            }
        }
        if (match_count == 0) {
            throw CommandFailure("card_not_found", "No card with char_id=" + *char_id);
        }
        if (match_count > 1) {
            throw CommandFailure("ambiguous_card",
                                 "Multiple cards share char_id=" + *char_id + "; specify card_uid");
        }
        return matched;
    }

    il2cpp::Object* FindAliveCharacter(il2cpp::Runtime& runtime, il2cpp::Object* controller,
                                       std::optional<std::uint32_t> unit_uid,
                                       const std::optional<std::string>& char_id) const {
        auto* manager = runtime.Call(controller, "get_unitManager");
        auto* collection = manager ? runtime.Call(manager, "get_characters") : nullptr;
        if (collection == nullptr) {
            throw CommandFailure("unit_not_found", "Character collection is unavailable");
        }
        auto* char_class = runtime.FindClass("Torappu.Battle", "Character");
        const auto count = UnboxValue<std::int32_t>(runtime, runtime.Call(collection, "get_count"));

        if (unit_uid) {
            for (std::int32_t i = 0; i < count; ++i) {
                std::array<void*, 1> index{&i};
                auto* unit = runtime.Call(collection, "get_Item", index);
                if (!runtime.IsInstance(unit, char_class) ||
                    !UnboxValue<bool>(runtime, runtime.Call(unit, "get_alive"))) {
                    continue;
                }
                const auto uid = UnboxValue<std::uint32_t>(
                    runtime, runtime.Call(unit, "get_instanceUid"));
                if (uid == *unit_uid) return unit;
            }
            throw CommandFailure("unit_not_found",
                                 "No alive character with instance_uid=" + std::to_string(*unit_uid));
        }

        if (!char_id || char_id->empty()) {
            throw CommandFailure("invalid_request", "Command requires unit_uid or char_id");
        }

        il2cpp::Object* matched = nullptr;
        std::size_t match_count = 0;
        for (std::int32_t i = 0; i < count; ++i) {
            std::array<void*, 1> index{&i};
            auto* unit = runtime.Call(collection, "get_Item", index);
            if (!runtime.IsInstance(unit, char_class) ||
                !UnboxValue<bool>(runtime, runtime.Call(unit, "get_alive"))) {
                continue;
            }
            if (OptionalManagedString(runtime, runtime.Call(unit, "get_id")) == *char_id) {
                matched = unit;
                ++match_count;
            }
        }
        if (match_count == 0) {
            throw CommandFailure("unit_not_found", "No alive character with id=" + *char_id);
        }
        if (match_count > 1) {
            throw CommandFailure("ambiguous_unit",
                                 "Multiple alive units share id=" + *char_id + "; specify unit_uid");
        }
        return matched;
    }

    std::string HandleState(BattleStartup& battle, il2cpp::Runtime& runtime,
                            const BattleDiagnostics& diagnostics) {
        auto* controller = battle.ObservedController();
        const bool is_playing = ControllerPlaying(runtime, controller);
        const auto state = battle.State();
        if (observed_session != battle.SessionNumber()) {
            observed_seed.reset();
            observed_session = battle.SessionNumber();
            screen_hit = {};
        }
        if (is_playing && !observed_seed && scripted) {
            observed_seed = battle.ObservedInputSeed();
        }

        std::string reply = Header(true, "state") +
            ",\"session\":" + std::to_string(battle.SessionNumber()) +
            ",\"state\":" + QuoteJson(PlayerStateName(state)) +
            ",\"stage_id\":" + QuoteJson(battle.Configuration().stage_id) +
            ",\"observed_seed\":" + (observed_seed ? std::to_string(*observed_seed) : "null") +
            ",\"step_batch\":" + std::to_string(step_batch) +
            ",\"is_playing\":" + (is_playing ? "true" : "false") +
            ",\"stepping\":" + (step_active ? "true" : "false") +
            ",\"commands_enabled\":" + (commands_enabled ? "true" : "false") +
            ",\"diagnostics_enabled\":" + (diagnostics_enabled ? "true" : "false");
        if (!screen_hit.empty()) reply += ",\"screen_hit\":" + QuoteJson(screen_hit);

        if (controller != nullptr) {
            const auto frame = UnboxValue<std::uint32_t>(
                runtime, runtime.CallStatic("Torappu.Battle", "BattleController", "get_fixedFrameCnt"));
            const float elapsed = FixedAsFloat(
                runtime, runtime.CallStatic("Torappu.Battle", "BattleController", "get_userFixedPlayTime"));
            const bool paused = UnboxValue<bool>(runtime, runtime.Call(controller, "get_isPaused"));
            const auto speed_val = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetSpeedLevel)));
            const auto pending = PendingOpsCount(runtime, controller);

            auto side = PlayerSideDefault(runtime);
            std::array<void*, 1> side_args{&side};
            const auto cost = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetCost), side_args));
            const auto max_cost = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetMaxCost), side_args));
            const float cost_progress = FixedAsFloat(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetCostTimerProgress), side_args));
            const auto life_point = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetLifePoint), side_args));
            const auto temp_life_point = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetTempLifePoint), side_args));
            const auto char_limit = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetNumCharacterLimit), side_args));
            const auto rem_char_cnt = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::GetRemainingCharacterCnt), side_args));
            const auto rem_enemies = UnboxValue<std::int32_t>(
                runtime, runtime.Call(controller, "get_remainingEnemiesCnt"));

            reply += ",\"frame\":" + std::to_string(frame) +
                ",\"elapsed_seconds\":" + EncodeFloat(elapsed) +
                ",\"paused\":" + (paused ? "true" : "false") +
                ",\"speed_level\":" + QuoteJson(SpeedLevelName(speed_val)) +
                ",\"pending_ops\":" + std::to_string(pending) +
                ",\"cost\":" + std::to_string(cost) +
                ",\"max_cost\":" + std::to_string(max_cost) +
                ",\"cost_timer_progress\":" + EncodeFloat(cost_progress) +
                ",\"life_point\":" + std::to_string(life_point) +
                ",\"temp_life_point\":" + std::to_string(temp_life_point) +
                ",\"character_limit\":" + std::to_string(char_limit) +
                ",\"remaining_character_cnt\":" + std::to_string(rem_char_cnt) +
                ",\"remaining_enemies\":" + std::to_string(rem_enemies);

            // 手牌
            reply += ",\"hand\":[";
            auto* deck = runtime.Call(
                controller, runtime.FindBoundMethod(native::MethodId::GetSideDeck), side_args);
            if (deck != nullptr) {
                auto* cards = runtime.Call(deck, "get_cards");
                const auto card_len = runtime.ArrayLength(cards);
                bool first = true;
                for (std::size_t i = 0; i < card_len; ++i) {
                    auto* card = runtime.ArrayGetValue(cards, i);
                    if (card == nullptr) continue;
                    const auto uid = UnboxValue<std::uint32_t>(
                        runtime, runtime.Call(card, "get_uniqueId"));
                    const auto char_id = OptionalManagedString(runtime, runtime.Call(card, "get_key"));
                    const auto card_cost = UnboxValue<std::int32_t>(
                        runtime, runtime.Call(card, "get_cost"));
                    const auto card_state = UnboxValue<std::int32_t>(
                        runtime, runtime.Call(card, "get_state"));
                    const auto rem_cnt = UnboxValue<std::int32_t>(
                        runtime, runtime.Call(card, "get_remainingCnt"));
                    const float respawn = FixedAsFloat(
                        runtime, runtime.Call(card, "get_respawnRemainingTime"));
                    const bool ready = UnboxValue<bool>(
                        runtime, runtime.Call(card, "get_readyToSpawn"));
                    const bool ready_no_cost = UnboxValue<bool>(
                        runtime, runtime.Call(card, "get_readyToSpawnWithoutCheckCost"));
                    const bool hidden = UnboxValue<bool>(
                        runtime, runtime.Call(card, "get_isHidden"));
                    std::string row = "{\"unique_id\":" + std::to_string(uid) +
                        ",\"char_id\":" + QuoteJson(char_id) +
                        ",\"cost\":" + std::to_string(card_cost) +
                        ",\"state\":" + QuoteJson(CardStateName(card_state)) +
                        ",\"remaining_cnt\":" + std::to_string(rem_cnt) +
                        ",\"respawn_remaining\":" + EncodeFloat(respawn) +
                        ",\"ready_to_spawn\":" + (ready ? "true" : "false") +
                        ",\"ready_without_cost\":" + (ready_no_cost ? "true" : "false") +
                        ",\"hidden\":" + (hidden ? "true" : "false") + "}";
                    if (reply.size() + row.size() > kResponseBufferBytes - 256) {
                        return ErrorReply("state", "response_too_large",
                                          "State response exceeded 128 KiB buffer");
                    }
                    if (!first) reply += ',';
                    first = false;
                    reply += row;
                }
            }
            reply += "]";

            auto* manager = runtime.Call(controller, "get_unitManager");

            // 场上我方单位（含装置）
            reply += ",\"characters\":[";
            if (manager != nullptr) {
                auto* chars = runtime.Call(manager, "get_characters");
                auto* char_class = runtime.FindClass("Torappu.Battle", "Character");
                const auto count = chars ? UnboxValue<std::int32_t>(
                    runtime, runtime.Call(chars, "get_count")) : 0;
                bool first = true;
                for (std::int32_t i = 0; i < count; ++i) {
                    std::array<void*, 1> idx{&i};
                    auto* unit = runtime.Call(chars, "get_Item", idx);
                    if (!runtime.IsInstance(unit, char_class) ||
                        !UnboxValue<bool>(runtime, runtime.Call(unit, "get_alive"))) {
                        continue;
                    }
                    const auto uid = UnboxValue<std::uint32_t>(
                        runtime, runtime.Call(unit, "get_instanceUid"));
                    const auto card_uid = UnboxValue<std::uint32_t>(
                        runtime, runtime.Call(unit, "get_cardUid"));
                    const auto id = OptionalManagedString(runtime, runtime.Call(unit, "get_id"));
                    const bool is_token = UnboxValue<bool>(
                        runtime, runtime.Call(unit, "get_isToken"));
                    const bool is_player_char = UnboxValue<bool>(
                        runtime, runtime.Call(unit, "get_isPlayerCharacter"));
                    const float hp = FixedAsFloat(runtime, runtime.Call(unit, "get_hp"));
                    const float max_hp = FixedAsFloat(runtime, runtime.Call(unit, "get_maxHp"));
                    const auto grid = UnboxValue<native::GridPosition>(
                        runtime, runtime.Call(unit, "get_gridPosition"));
                    const auto dir = UnboxValue<std::int32_t>(
                        runtime, runtime.Call(unit, "get_direction"));
                    const bool withdrawable = UnboxValue<bool>(
                        runtime, runtime.Call(unit, "get_manuallyWithdrawable"));

                    auto* skill = runtime.Call(unit, "get_skill");
                    std::string skill_id_json = "null";
                    std::string sp_json = "null";
                    std::string max_sp_json = "null";
                    bool skill_ready = false;
                    bool in_skill = false;
                    if (skill != nullptr) {
                        auto* skill_data = runtime.Call(unit, "get_skillData");
                        if (skill_data != nullptr) {
                            const auto sid = OptionalManagedString(
                                runtime, runtime.GetField<il2cpp::Object*>(skill_data, "skillId"));
                            if (!sid.empty()) skill_id_json = QuoteJson(sid);
                        }
                        sp_json = EncodeFloat(FixedAsFloat(runtime, runtime.Call(unit, "get_sp")));
                        max_sp_json = std::to_string(UnboxValue<std::int32_t>(
                            runtime, runtime.Call(unit, "get_maxSp")));
                        skill_ready = UnboxValue<bool>(
                            runtime, runtime.Call(skill,
                                runtime.FindBoundMethod(native::MethodId::SkillIsOpTriggerable),
                                side_args));
                        in_skill = UnboxValue<bool>(
                            runtime, runtime.Call(unit, "get_isInSkillState"));
                    }

                    std::string row = "{\"instance_uid\":" + std::to_string(uid) +
                        ",\"card_uid\":" + std::to_string(card_uid) +
                        ",\"id\":" + QuoteJson(id) +
                        ",\"is_token\":" + (is_token ? "true" : "false") +
                        ",\"is_player_character\":" + (is_player_char ? "true" : "false") +
                        ",\"hp\":" + EncodeFloat(hp) +
                        ",\"max_hp\":" + EncodeFloat(max_hp) +
                        ",\"grid_pos\":{\"row\":" + std::to_string(grid.row) +
                        ",\"col\":" + std::to_string(grid.col) + "}" +
                        ",\"direction\":" + QuoteJson(DirectionName(dir)) +
                        ",\"withdrawable\":" + (withdrawable ? "true" : "false") +
                        ",\"skill_id\":" + skill_id_json +
                        ",\"sp\":" + sp_json +
                        ",\"max_sp\":" + max_sp_json +
                        ",\"skill_ready\":" + (skill_ready ? "true" : "false") +
                        ",\"in_skill\":" + (in_skill ? "true" : "false") + "}";
                    if (reply.size() + row.size() > kResponseBufferBytes - 256) {
                        return ErrorReply("state", "response_too_large",
                                          "State response exceeded 128 KiB buffer");
                    }
                    if (!first) reply += ',';
                    first = false;
                    reply += row;
                }
            }
            reply += "]";

            // 场上敌方单位
            reply += ",\"enemies\":[";
            if (manager != nullptr) {
                auto* enemies = runtime.Call(manager, "get_enemies");
                auto* enemy_class = runtime.FindClass("Torappu.Battle", "Enemy");
                const auto count = enemies ? UnboxValue<std::int32_t>(
                    runtime, runtime.Call(enemies, "get_count")) : 0;
                bool first = true;
                for (std::int32_t i = 0; i < count; ++i) {
                    std::array<void*, 1> idx{&i};
                    auto* unit = runtime.Call(enemies, "get_Item", idx);
                    if (!runtime.IsInstance(unit, enemy_class) ||
                        !UnboxValue<bool>(runtime, runtime.Call(unit, "get_isAlive"))) {
                        continue;
                    }
                    const auto uid = UnboxValue<std::uint32_t>(
                        runtime, runtime.Call(unit, "get_instanceUid"));
                    const auto id = OptionalManagedString(runtime, runtime.Call(unit, "get_id"));
                    const float hp = FixedAsFloat(runtime, runtime.Call(unit, "get_hp"));
                    const float max_hp = FixedAsFloat(runtime, runtime.Call(unit, "get_maxHp"));
                    const auto grid = UnboxValue<native::GridPosition>(
                        runtime, runtime.Call(unit, "get_gridPosition"));
                    const auto map_pos = UnboxValue<native::Vector2>(
                        runtime, runtime.Call(unit, "get_mapPosition"));
                    const auto mode_index = UnboxValue<std::int32_t>(
                        runtime, runtime.Call(unit, "get_currentModeIndex"));
                    const bool hidden = UnboxValue<bool>(
                        runtime, runtime.Call(unit, "get_isHidden"));
                    const bool disappeared = UnboxValue<bool>(
                        runtime, runtime.Call(unit, "get_isDisappeared"));

                    std::string row = "{\"instance_uid\":" + std::to_string(uid) +
                        ",\"id\":" + QuoteJson(id) +
                        ",\"hp\":" + EncodeFloat(hp) +
                        ",\"max_hp\":" + EncodeFloat(max_hp) +
                        ",\"grid_pos\":{\"row\":" + std::to_string(grid.row) +
                        ",\"col\":" + std::to_string(grid.col) + "}" +
                        ",\"map_pos\":{\"x\":" + EncodeFloat(map_pos.x) +
                        ",\"y\":" + EncodeFloat(map_pos.y) + "}" +
                        ",\"mode_index\":" + std::to_string(mode_index) +
                        ",\"is_hidden\":" + (hidden ? "true" : "false") +
                        ",\"is_disappeared\":" + (disappeared ? "true" : "false") + "}";
                    if (reply.size() + row.size() > kResponseBufferBytes - 256) {
                        return ErrorReply("state", "response_too_large",
                                          "State response exceeded 128 KiB buffer");
                    }
                    if (!first) reply += ',';
                    first = false;
                    reply += row;
                }
            }
            reply += "]";
        } else {
            reply += ",\"frame\":null,\"elapsed_seconds\":null,\"paused\":null,"
                "\"speed_level\":null,\"pending_ops\":0,"
                "\"cost\":null,\"max_cost\":null,\"cost_timer_progress\":null,"
                "\"life_point\":null,\"temp_life_point\":null,"
                "\"character_limit\":null,\"remaining_character_cnt\":null,"
                "\"remaining_enemies\":null,"
                "\"hand\":[],\"characters\":[],\"enemies\":[]";
        }

        if (diagnostics_enabled) {
            const auto summary_json = SerializeDiagnosticsSummary(diagnostics.Summary());
            if (reply.size() + summary_json.size() + 32 > kResponseBufferBytes) {
                return ErrorReply("state", "response_too_large",
                                  "State response exceeded 128 KiB buffer");
            }
            reply += ",\"diagnostics_summary\":" + summary_json;
        } else {
            reply += ",\"diagnostics_summary\":null";
        }
        return reply + "}\n";
    }

    std::string HandleMap(BattleStartup& battle, il2cpp::Runtime& runtime) const {
        auto* controller = battle.ObservedController();
        if (controller == nullptr) {
            throw CommandFailure("battle_unavailable", "No active BattleController");
        }
        auto* map = runtime.Call(controller, "get_map");
        if (map == nullptr) {
            throw CommandFailure("battle_unavailable", "Battle map is unavailable");
        }
        const auto width = UnboxValue<std::int32_t>(runtime, runtime.Call(map, "get_width"));
        const auto height = UnboxValue<std::int32_t>(runtime, runtime.Call(map, "get_height"));
        const auto* get_tile = runtime.FindBoundMethod(native::MethodId::GetMapTile);

        std::string reply = Header(true, "map") +
            ",\"session\":" + std::to_string(battle.SessionNumber()) +
            ",\"width\":" + std::to_string(width) +
            ",\"height\":" + std::to_string(height) +
            ",\"tiles\":[";

        bool first = true;
        for (std::int32_t row = 0; row < height; ++row) {
            for (std::int32_t col = 0; col < width; ++col) {
                std::array<void*, 2> args{&row, &col};
                auto* tile = runtime.Call(map, get_tile, args);
                if (tile == nullptr) continue;
                const auto tile_key = OptionalManagedString(runtime, runtime.Call(tile, "get_tileKey"));
                const auto buildable = UnboxValue<std::int32_t>(
                    runtime, runtime.Call(tile, "get_buildableType"));
                const auto passable = UnboxValue<std::int32_t>(
                    runtime, runtime.Call(tile, "get_passableMask"));
                const bool is_hidden = UnboxValue<bool>(
                    runtime, runtime.Call(tile, "get_isHidden"));
                const bool is_start = UnboxValue<bool>(
                    runtime, runtime.Call(tile, "get_isStartPosTile"));
                const bool is_end = UnboxValue<bool>(
                    runtime, runtime.Call(tile, "get_isEndPosTile"));
                auto* occupant = runtime.Call(tile, "GetCharacter");
                std::string occupied_json = "null";
                if (occupant != nullptr) {
                    const auto uid = UnboxValue<std::uint32_t>(
                        runtime, runtime.Call(occupant, "get_instanceUid"));
                    occupied_json = std::to_string(uid);
                }

                std::string item = "{\"row\":" + std::to_string(row) +
                    ",\"col\":" + std::to_string(col) +
                    ",\"tile_key\":" + QuoteJson(tile_key) +
                    ",\"buildable_type\":" + QuoteJson(BuildableTypeName(buildable)) +
                    ",\"passable_mask\":" + QuoteJson(PassableMaskName(passable)) +
                    ",\"is_hidden\":" + (is_hidden ? "true" : "false") +
                    ",\"is_start\":" + (is_start ? "true" : "false") +
                    ",\"is_end\":" + (is_end ? "true" : "false") +
                    ",\"occupied_uid\":" + occupied_json + "}";
                if (reply.size() + item.size() > kResponseBufferBytes - 64) {
                    return ErrorReply("map", "response_too_large",
                                      "Map response exceeded 128 KiB buffer");
                }
                if (!first) reply += ',';
                first = false;
                reply += item;
            }
        }
        return reply + "]}\n";
    }

    std::string HandleDiagnostics(const BattleDiagnostics& diagnostics, std::uint64_t after) const {
        if (!diagnostics_enabled) {
            throw CommandFailure("diagnostics_disabled",
                                 "Diagnostics channel requires --enable-diagnostics");
        }
        const auto current_summary = diagnostics.Summary();
        if (after > current_summary.latest_sequence) {
            throw CommandFailure("invalid_cursor", "Requested cursor exceeds latest sequence");
        }
        const auto page = diagnostics.ReadPage(after, 32);

        std::string head = Header(true, "diagnostics") +
            ",\"summary\":" + SerializeDiagnosticsSummary(page.summary) +
            ",\"oldest_sequence\":" + std::to_string(page.oldest_sequence) +
            ",\"latest_sequence\":" + std::to_string(page.latest_sequence) +
            ",\"gap\":" + (page.gap ? "true" : "false");

        std::string bgm_json = ",\"bgm_history\":[";
        for (std::size_t i = 0; i < page.bgm_history.size(); ++i) {
            const auto& entry = page.bgm_history[i];
            std::string item = "{\"session\":" + std::to_string(entry.session) +
                ",\"frame\":" + (entry.frame ? std::to_string(*entry.frame) : "null") +
                ",\"bank_name\":" + QuoteJson(entry.bank_name) +
                ",\"use_max_time\":" + (entry.use_max_time ? "true" : "false") +
                ",\"max_time\":" + EncodeFloat(entry.max_time) + "}";
            if (head.size() + bgm_json.size() + item.size() > kResponseBufferBytes - 512) {
                break;
            }
            if (i > 0) bgm_json += ',';
            bgm_json += item;
        }
        bgm_json += "]";

        // 逐条按 sequence 升序填充 logs 与 resource_failures，保证 128 KiB 余量且绝不截断或跳序。
        std::string logs_json;
        std::string res_json;
        bool first_log = true;
        bool first_res = true;
        std::size_t li = 0;
        std::size_t ri = 0;
        std::uint64_t effective_cursor = after;
        bool buffer_stopped = false;
        constexpr std::size_t kTailReserve = 128;

        while (li < page.logs.size() || ri < page.resource_failures.size()) {
            const bool take_log = ri >= page.resource_failures.size() ||
                (li < page.logs.size() && page.logs[li].sequence < page.resource_failures[ri].sequence);
            if (take_log) {
                const auto& entry = page.logs[li];
                std::string row = "{\"sequence\":" + std::to_string(entry.sequence) +
                    ",\"session\":" + std::to_string(entry.session) +
                    ",\"frame\":" + (entry.frame ? std::to_string(*entry.frame) : "null") +
                    ",\"type\":" + std::to_string(entry.type) +
                    ",\"level\":" + QuoteJson(entry.level) +
                    ",\"message\":" + QuoteJson(entry.message) +
                    ",\"stack\":" + QuoteJson(entry.stack) + "}";
                const std::size_t projected = head.size() + bgm_json.size() + logs_json.size() +
                    res_json.size() + row.size() + 64 + kTailReserve;
                if (projected > kResponseBufferBytes) {
                    buffer_stopped = true;
                    break;
                }
                if (!first_log) logs_json += ',';
                first_log = false;
                logs_json += row;
                effective_cursor = entry.sequence;
                ++li;
            } else {
                const auto& entry = page.resource_failures[ri];
                std::string row = "{\"sequence\":" + std::to_string(entry.sequence) +
                    ",\"session\":" + std::to_string(entry.session) +
                    ",\"frame\":" + (entry.frame ? std::to_string(*entry.frame) : "null") +
                    ",\"path\":" + QuoteJson(entry.path) +
                    ",\"source\":" + QuoteJson(entry.source) + "}";
                const std::size_t projected = head.size() + bgm_json.size() + logs_json.size() +
                    res_json.size() + row.size() + 64 + kTailReserve;
                if (projected > kResponseBufferBytes) {
                    buffer_stopped = true;
                    break;
                }
                if (!first_res) res_json += ',';
                first_res = false;
                res_json += row;
                effective_cursor = entry.sequence;
                ++ri;
            }
        }

        const bool has_more = page.has_more || buffer_stopped;
        return head + bgm_json +
            ",\"logs\":[" + logs_json + "]" +
            ",\"resource_failures\":[" + res_json + "]" +
            ",\"next_cursor\":" + std::to_string(effective_cursor) +
            ",\"has_more\":" + (has_more ? "true" : "false") + "}\n";
    }

    std::string HandlePause(BattleStartup& battle, il2cpp::Runtime& runtime, bool paused) {
        auto* controller = RequirePlayingController(battle, runtime);
        ClearStep();
        SetControllerPaused(runtime, controller, paused);
        if (paused && scripted) {
            hold_session = battle.SessionNumber();
            opened_session = hold_session;
        }
        else hold_session.reset();
        return Header(true, paused ? "pause" : "resume") +
            ",\"paused\":" + (paused ? "true" : "false") + "}\n";
    }

    std::string HandleSpeed(BattleStartup& battle, il2cpp::Runtime& runtime,
                            std::string_view level) {
        auto* controller = RequirePlayingController(battle, runtime);
        auto* speed_type = runtime.FindClass("Torappu.Battle", "SpeedLevel");
        std::int32_t speed_val = 0;
        if (level == "standard") {
            speed_val = runtime.GetStaticField<std::int32_t>(speed_type, "STANDARD");
        } else if (level == "fast") {
            speed_val = runtime.GetStaticField<std::int32_t>(speed_type, "FAST");
        } else {
            throw CommandFailure("invalid_request", "speed level must be 'standard' or 'fast'");
        }
        std::array<void*, 1> args{&speed_val};
        runtime.Call(controller, runtime.FindBoundMethod(native::MethodId::SetSpeedLevel), args);
        return Header(true, "speed") + ",\"speed_level\":" + QuoteJson(level) + "}\n";
    }

    std::string HandleStep(BattleStartup& battle, il2cpp::Runtime& runtime,
                           std::optional<std::int64_t> frames,
                           std::optional<double> seconds,
                           std::optional<std::uint64_t> exit_requested,
                           const std::optional<std::string>& left_requested,
                           std::optional<std::uint64_t> await_ms) {
        if (await_ms && (!scripted || !frames || step_active ||
                         hold_session != battle.SessionNumber() ||
                         *await_ms < 1 || *await_ms > 180000)) {
            throw CommandFailure("invalid_request", "A step reply requires a held experiment frame");
        }
        if ((exit_requested || left_requested) &&
            (!scripted || !frames || hold_session != battle.SessionNumber() ||
             (exit_requested && *exit_requested != 1) ||
             (left_requested && (left_requested->empty() || left_requested->size() > 256)))) {
            throw CommandFailure("invalid_request", "Screen guards require a held experiment frame");
        }
        if (frames.has_value() == seconds.has_value()) {
            throw CommandFailure("invalid_request",
                                 "step requires exactly one of 'frames' or 'seconds'");
        }
        auto* controller = RequirePlayingController(battle, runtime);
        const auto current_frame = UnboxValue<std::uint32_t>(
            runtime, runtime.CallStatic("Torappu.Battle", "BattleController", "get_fixedFrameCnt"));
        const float current_time = FixedAsFloat(
            runtime, runtime.CallStatic("Torappu.Battle", "BattleController", "get_userFixedPlayTime"));

        ClearStep();
        if (frames) {
            if (*frames < 1 || *frames > 18000) {
                throw CommandFailure("invalid_request", "step frames must be within 1..18000");
            }
            if (screen_opening && await_ms &&
                current_frame > (std::numeric_limits<std::uint32_t>::max)() - *frames)
                throw CommandFailure("invalid_request", "Screen step would overflow the frame clock");
            step_target_frame = current_frame + static_cast<std::uint32_t>(*frames);
        } else {
            if (*seconds < 0.03 || *seconds > 600.0) {
                throw CommandFailure("invalid_request", "step seconds must be within 0.03..600.0");
            }
            step_target_time = current_time + static_cast<float>(*seconds);
        }
        const bool has_command = await_ms && PendingOpsCount(runtime, controller) != 0;
        screen_hit = {};
        until_exit = exit_requested.has_value();
        if (left_requested) until_left = *left_requested;
        step_active = true;
        hold_session.reset();
        step_session = battle.SessionNumber();
        SetControllerPaused(runtime, controller, false);

        std::string reply = Header(true, "step") +
            ",\"stepping\":true,\"start_frame\":" + std::to_string(current_frame) +
            ",\"start_seconds\":" + EncodeFloat(current_time);
        if (step_target_frame) {
            reply += ",\"target_frame\":" + std::to_string(*step_target_frame);
        } else {
            reply += ",\"target_frame\":null";
        }
        if (step_target_time) {
            reply += ",\"target_seconds\":" + EncodeFloat(*step_target_time);
        } else {
            reply += ",\"target_seconds\":null";
        }
        if (await_ms) {
            pending_step = StepReply{std::move(reply), step_session, GetTickCount64() + *await_ms,
                                     has_command, current_frame};
            return {};
        }
        return reply + "}\n";
    }

    // A dependent group uses the paused UI path from its very first operation.
    // Never drain, replace, or replay a previously queued request here.
    std::string SubmitPlayerOp(BattleStartup& battle, il2cpp::Runtime& runtime,
                               il2cpp::Object* controller, native::MethodId method,
                               std::span<void*> args, const std::string& rejected,
                               std::optional<std::uint32_t> immediate_frame) {
        const auto submit = [&] {
            if (!UnboxValue<bool>(runtime, runtime.Call(controller, runtime.FindBoundMethod(method), args)))
                throw CommandFailure("operation_rejected", rejected);
        };
        if (!immediate_frame) {
            submit();
            return ",\"queued\":true,\"pending_ops\":" + std::to_string(PendingOpsCount(runtime, controller));
        }
        const auto session = battle.SessionNumber();
        const auto held = [&] {
            return scripted && !step_active && hold_session == session &&
                battle.SessionNumber() == session && battle.ObservedController() == controller &&
                battle.State() == BattleStartupState::Running && ControllerPlaying(runtime, controller) &&
                UnboxValue<bool>(runtime, runtime.Call(controller, "get_isPaused")) &&
                UnboxValue<std::uint32_t>(runtime, runtime.CallStatic(
                    "Torappu.Battle", "BattleController", "get_fixedFrameCnt")) == *immediate_frame;
        };
        if (!held())
            throw CommandFailure("invalid_request", "Immediate operation requires the specified held experiment frame");
        auto* queue = runtime.GetField<il2cpp::Object*>(controller, "m_playerOpQueue");
        if (!queue || PendingOpsCount(runtime, controller) != 0)
            throw CommandFailure("pending_operation_exists", "Immediate operation requires an empty player queue");
        {
            ImmediateDeployment immediate(runtime, queue);
            if (immediate.Blocked())
                throw CommandFailure("pending_operation_exists", "Another operation is already queued");
            submit();
        }
        if (!held() || PendingOpsCount(runtime, controller) != 0)
            throw CommandFailure("operation_rejected", "Immediate operation did not leave a stable held frame");
        // The caller checks the operation's visible effect against a fresh state.
        return ",\"queued\":false,\"pending_ops\":0,\"immediate\":true,\"applied_frame\":" +
               std::to_string(*immediate_frame);
    }

    std::string HandleDeploy(BattleStartup& battle, il2cpp::Runtime& runtime,
                             std::optional<std::uint32_t> card_uid,
                             const std::optional<std::string>& char_id,
                             std::int32_t row, std::int32_t col,
                             std::string_view direction_str,
                             std::optional<std::uint32_t> immediate_frame) {
        auto* controller = RequirePlayingController(battle, runtime);
        if (PendingOpsCount(runtime, controller) != 0) {
            throw CommandFailure("pending_operation_exists",
                                 "An un-drained player operation is already queued");
        }
        if (UnboxValue<bool>(runtime, runtime.Call(controller, "get_isAutoReplayOn"))) {
            throw CommandFailure("auto_replay_active",
                                 "Cannot deploy while auto replay is active");
        }
        const auto dir = ParseDirection(runtime, direction_str);
        if (!dir) {
            throw CommandFailure("invalid_request",
                                 "direction must be one of up, right, down, left");
        }
        auto* card = FindDeckCard(runtime, controller, card_uid, char_id);
        const auto actual_uid = UnboxValue<std::uint32_t>(
            runtime, runtime.Call(card, "get_uniqueId"));
        const auto actual_char = OptionalManagedString(runtime, runtime.Call(card, "get_key"));

        if (!UnboxValue<bool>(runtime, runtime.Call(card, "get_readyToSpawn"))) {
            if (UnboxValue<bool>(runtime, runtime.Call(card, "get_readyToSpawnWithoutCheckCost"))) {
                throw CommandFailure("insufficient_cost",
                                     "Not enough deployment cost for " + actual_char);
            }
            throw CommandFailure("card_not_ready",
                                 "Card is not ready to spawn: " + actual_char);
        }

        auto* map = runtime.Call(controller, "get_map");
        if (map == nullptr) throw CommandFailure("battle_unavailable", "Battle map is unavailable");
        const auto width = UnboxValue<std::int32_t>(runtime, runtime.Call(map, "get_width"));
        const auto height = UnboxValue<std::int32_t>(runtime, runtime.Call(map, "get_height"));
        if (row < 0 || row >= height || col < 0 || col >= width) {
            throw CommandFailure("invalid_tile",
                                 "Tile (" + std::to_string(row) + ", " + std::to_string(col) + ") is out of bounds");
        }
        std::array<void*, 2> tile_args{&row, &col};
        auto* tile = runtime.Call(map, runtime.FindBoundMethod(native::MethodId::GetMapTile), tile_args);
        if (tile == nullptr) {
            throw CommandFailure("invalid_tile",
                                 "Tile (" + std::to_string(row) + ", " + std::to_string(col) + ") does not exist");
        }
        bool check_host = true;
        bool manual = true;
        bool ignore_advanced = false;
        std::array<void*, 4> check_args{tile, &check_host, &manual, &ignore_advanced};
        if (!UnboxValue<bool>(runtime,
                runtime.Call(card, runtime.FindBoundMethod(native::MethodId::CardCheckBuildable), check_args))) {
            throw CommandFailure("tile_not_buildable",
                                 "Tile (" + std::to_string(row) + ", " + std::to_string(col) +
                                     ") is not buildable for " + actual_char);
        }

        auto uid_arg = actual_uid;
        auto dir_arg = *dir;
        std::array<void*, 3> spawn_args{&uid_arg, &dir_arg, tile};
        const auto receipt = SubmitPlayerOp(battle, runtime, controller, native::MethodId::PlayerOpSpawn,
                                            spawn_args, "PlayerOp_Spawn rejected deployment of " + actual_char, immediate_frame);
        return Header(true, "deploy") + receipt +
            ",\"card_uid\":" + std::to_string(actual_uid) +
            ",\"char_id\":" + QuoteJson(actual_char) +
            ",\"row\":" + std::to_string(row) +
            ",\"col\":" + std::to_string(col) +
            ",\"direction\":" + QuoteJson(DirectionName(*dir)) + "}\n";
    }

    std::string HandleSkill(BattleStartup& battle, il2cpp::Runtime& runtime,
                            std::optional<std::uint32_t> unit_uid,
                            const std::optional<std::string>& char_id,
                            const std::string& extra,
                            std::optional<std::uint32_t> immediate_frame) {
        auto* controller = RequirePlayingController(battle, runtime);
        if (UnboxValue<bool>(runtime, runtime.Call(controller, "get_isAutoReplayOn"))) {
            throw CommandFailure("auto_replay_active",
                                 "Cannot trigger skill while auto replay is active");
        }
        auto* unit = FindAliveCharacter(runtime, controller, unit_uid, char_id);
        const auto actual_uid = UnboxValue<std::uint32_t>(
            runtime, runtime.Call(unit, "get_instanceUid"));
        const auto actual_id = OptionalManagedString(runtime, runtime.Call(unit, "get_id"));

        auto* skill = runtime.Call(unit, "get_skill");
        if (skill == nullptr) {
            throw CommandFailure("skill_unavailable",
                                 "Unit " + actual_id + " has no active skill");
        }
        auto side = PlayerSideDefault(runtime);
        std::array<void*, 1> side_args{&side};
        // A scripted skill queues at N and the game checks SP at
        // consumption on N+1. The caller must verify the effect separately.
        // Immediate requests consume now and must pass the current skill check.
        if ((immediate_frame || !scripted || hold_session != battle.SessionNumber()) &&
            !UnboxValue<bool>(runtime,
                runtime.Call(skill, runtime.FindBoundMethod(native::MethodId::SkillIsOpTriggerable), side_args))) {
            throw CommandFailure("skill_not_ready",
                                 "Skill is not triggerable for " + actual_id);
        }

        RootScope scope(runtime);
        auto* extra_obj = scope.Hold(runtime.NewString(extra));
        std::array<void*, 2> trig_args{unit, extra_obj};
        const auto receipt = SubmitPlayerOp(battle, runtime, controller, native::MethodId::PlayerOpTrigSkill,
                                            trig_args, "PlayerOp_TrigSkill rejected for " + actual_id, immediate_frame);
        return Header(true, "skill") + receipt +
            ",\"instance_uid\":" + std::to_string(actual_uid) +
            ",\"char_id\":" + QuoteJson(actual_id) + "}\n";
    }

    std::string HandleWithdraw(BattleStartup& battle, il2cpp::Runtime& runtime,
                               std::optional<std::uint32_t> unit_uid,
                               const std::optional<std::string>& char_id,
                               std::optional<std::uint32_t> immediate_frame) {
        auto* controller = RequirePlayingController(battle, runtime);
        if (UnboxValue<bool>(runtime, runtime.Call(controller, "get_isAutoReplayOn"))) {
            throw CommandFailure("auto_replay_active",
                                 "Cannot withdraw while auto replay is active");
        }
        auto* unit = FindAliveCharacter(runtime, controller, unit_uid, char_id);
        const auto actual_uid = UnboxValue<std::uint32_t>(
            runtime, runtime.Call(unit, "get_instanceUid"));
        const auto actual_id = OptionalManagedString(runtime, runtime.Call(unit, "get_id"));

        if (!UnboxValue<bool>(runtime, runtime.Call(unit, "get_manuallyWithdrawable"))) {
            throw CommandFailure("not_withdrawable",
                                 "Unit " + actual_id + " is not manually withdrawable");
        }
        std::array<void*, 1> args{unit};
        const auto receipt = SubmitPlayerOp(battle, runtime, controller, native::MethodId::PlayerOpWithdraw,
                                            args, "PlayerOp_Withdraw rejected for " + actual_id, immediate_frame);
        return Header(true, "withdraw") + receipt +
            ",\"instance_uid\":" + std::to_string(actual_uid) +
            ",\"char_id\":" + QuoteJson(actual_id) + "}\n";
    }

    std::string Execute(std::string_view raw, BattleStartup& battle, il2cpp::Runtime& runtime,
                        const BattleDiagnostics& diagnostics) {
        std::string cmd_name;
        try {
            if (!raw.empty() && raw.back() == '\n') raw.remove_suffix(1);
            if (!raw.empty() && raw.back() == '\r') raw.remove_suffix(1);
            if (raw.empty()) {
                return ErrorReply("", "invalid_request", "Empty request");
            }
            const auto stride = screen_opening && !diagnostics_enabled && battle.ScreenEventPosesActive()
                ? ScreenStride(raw) : std::nullopt;
            std::optional<RequestJson> parsed;
            if (stride) {
                cmd_name = "step";
            } else {
                parsed.emplace(runtime, raw);
                cmd_name = parsed->RequiredString("cmd");
            }

            if (cmd_name == "state") {
                return HandleState(battle, runtime, diagnostics);
            }
            if (cmd_name == "map") {
                return HandleMap(battle, runtime);
            }
            if (cmd_name == "diagnostics") {
                const auto after = parsed->OptionalUInt64("after").value_or(0);
                return HandleDiagnostics(diagnostics, after);
            }

            if (!commands_enabled) {
                throw CommandFailure("commands_disabled",
                                     "Write commands require --enable-battle-commands");
            }

            if (battle.AxisOwnsBattleInputs()) {
                throw CommandFailure("axis_owns_inputs", "The active axis attempt owns battle inputs");
            }
            if (stride)
                return HandleStep(battle, runtime, stride, {}, {}, {}, 180000);
            auto& req = parsed.value();
            if (cmd_name == "lab_save" || cmd_name == "lab_restore" || cmd_name == "lab_release") {
                auto* controller = RequirePlayingController(battle, runtime);
                if (!scripted || step_active || hold_session != battle.SessionNumber() ||
                    !UnboxValue<bool>(runtime, runtime.Call(controller, "get_isPaused")) ||
                    PendingOpsCount(runtime,controller) != 0 ||
                    !GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0))
                    throw CommandFailure("not_ready", "Requires an isolated paused rewind experiment");
                const auto started = GetTickCount64();
                auto result = battle.ExperimentRewind(cmd_name);
                return Header(true,cmd_name) + result + ",\"duration_ms\":" +
                       std::to_string(GetTickCount64()-started) + "}\n";
            }
            if (cmd_name == "pause") {
                return HandlePause(battle, runtime, true);
            }
            if (cmd_name == "resume") {
                return HandlePause(battle, runtime, false);
            }
            if (cmd_name == "speed") {
                const auto level = req.RequiredString("level");
                return HandleSpeed(battle, runtime, level);
            }
            if (cmd_name == "step") {
                return HandleStep(battle, runtime, req.OptionalInt64("frames"),
                                  req.OptionalDouble("seconds"), req.OptionalUInt64("until_exit"),
                                  req.OptionalString("until_left"), req.OptionalUInt64("await_ms"));
            }
            std::optional<std::uint32_t> immediate_frame;
            if (req.Has("immediate_frame")) {
                const auto frame = req.OptionalUInt64("immediate_frame");
                if ((cmd_name != "deploy" && cmd_name != "skill" && cmd_name != "withdraw") || !frame ||
                    *frame > (std::numeric_limits<std::uint32_t>::max)()) {
                    throw CommandFailure("invalid_request", "immediate_frame requires deploy, skill or withdraw and a uint32 frame");
                }
                immediate_frame = static_cast<std::uint32_t>(*frame);
            }
            if (cmd_name == "deploy") {
                std::optional<std::uint32_t> card_uid;
                if (auto val = req.OptionalUInt64("card_uid")) {
                    if (*val > (std::numeric_limits<std::uint32_t>::max)()) {
                        throw CommandFailure("invalid_request", "card_uid out of uint32 range");
                    }
                    card_uid = static_cast<std::uint32_t>(*val);
                }
                auto char_id = req.OptionalString("char_id");
                const auto row = req.OptionalInt64("row");
                const auto col = req.OptionalInt64("col");
                const auto dir = req.RequiredString("direction");
                if (!row || !col ||
                    *row < (std::numeric_limits<std::int32_t>::min)() ||
                    *row > (std::numeric_limits<std::int32_t>::max)() ||
                    *col < (std::numeric_limits<std::int32_t>::min)() ||
                    *col > (std::numeric_limits<std::int32_t>::max)()) {
                    throw CommandFailure("invalid_request", "deploy requires integer row and col");
                }
                return HandleDeploy(battle, runtime, card_uid, char_id,
                                    static_cast<std::int32_t>(*row),
                                    static_cast<std::int32_t>(*col), dir, immediate_frame);
            }
            if (cmd_name == "skill") {
                std::optional<std::uint32_t> unit_uid;
                if (auto val = req.OptionalUInt64("unit_uid")) {
                    if (*val > (std::numeric_limits<std::uint32_t>::max)()) {
                        throw CommandFailure("invalid_request", "unit_uid out of uint32 range");
                    }
                    unit_uid = static_cast<std::uint32_t>(*val);
                }
                auto char_id = req.OptionalString("char_id");
                auto extra = req.OptionalString("extra").value_or(std::string{});
                return HandleSkill(battle, runtime, unit_uid, char_id, extra, immediate_frame);
            }
            if (cmd_name == "withdraw") {
                std::optional<std::uint32_t> unit_uid;
                if (auto val = req.OptionalUInt64("unit_uid")) {
                    if (*val > (std::numeric_limits<std::uint32_t>::max)()) {
                        throw CommandFailure("invalid_request", "unit_uid out of uint32 range");
                    }
                    unit_uid = static_cast<std::uint32_t>(*val);
                }
                auto char_id = req.OptionalString("char_id");
                return HandleWithdraw(battle, runtime, unit_uid, char_id, immediate_frame);
            }
            return ErrorReply(cmd_name, "invalid_command", "Unknown command: " + cmd_name);
        } catch (const CommandFailure& err) {
            return ErrorReply(cmd_name, err.code, err.what());
        } catch (const std::exception& err) {
            return ErrorReply(cmd_name, "invalid_request", err.what());
        }
    }

    void Disconnect() {
        pending_step.reset();
        DisconnectNamedPipe(pipe);
        connected = false;
        answered = false;
    }

    void Tick(BattleStartup& battle, il2cpp::Runtime& runtime,
              const BattleDiagnostics& diagnostics, HANDLE log) {
        if (!Enabled()) return;

        if (pause_after_fixed) {
            const bool same = *pause_after_fixed == battle.SessionNumber();
            pause_after_fixed.reset();
            if (same && battle.State() == BattleStartupState::Running &&
                ControllerPlaying(runtime, battle.ObservedController()))
                SetControllerPaused(runtime, battle.ObservedController(), true);
        }

        if (step_active) {
            auto* controller = battle.ObservedController();
            if (battle.State() != BattleStartupState::Running ||
                battle.SessionNumber() != step_session ||
                !ControllerPlaying(runtime, controller)) {
                ClearStep();
            }
        }

        if (pending_step) {
            if (pending_step->session != battle.SessionNumber()) {
                pending_step.reset();
                Reply(ErrorReply("step", "session_changed", "Battle changed during step"));
            } else if (pending_step->clock_error) {
                pending_step.reset();
                Reply(ErrorReply("step", "state_failed", "Screen step did not advance by one frame"));
            } else if (step_active) {
                if (GetTickCount64() >= pending_step->deadline) {
                    pending_step.reset();
                    Reply(ErrorReply("step", "step_timeout", "Timed out waiting for step"));
                }
            } else {
                auto header = std::move(pending_step->header);
                pending_step.reset();
                try {
                    auto state = HandleState(battle, runtime, diagnostics);
                    if (!state.empty() && state.back() == '\n') state.pop_back();
                    header += ",\"state\":";
                    header += state;
                    header += "}\n";
                } catch (const std::exception& err) {
                    header = ErrorReply("step", "state_failed", err.what());
                }
                Reply(std::move(header));
            }
            return;
        }

        if (pipe == INVALID_HANDLE_VALUE) {
            const auto name = L"\\\\.\\pipe\\ArkRogueDev." + std::to_wstring(GetCurrentProcessId());
            pipe = CreateNamedPipeW(
                name.c_str(),
                PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE | (screen_opening ? FILE_FLAG_OVERLAPPED : 0),
                PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_REJECT_REMOTE_CLIENTS |
                    (screen_opening ? PIPE_WAIT : PIPE_NOWAIT),
                1, kResponseBufferBytes, kRequestBufferBytes, 0, nullptr);
            if (pipe == INVALID_HANDLE_VALUE) {
                throw std::runtime_error("Cannot create Player dev pipe: " + std::to_string(GetLastError()));
            }
            if (screen_opening) inbox = std::make_unique<StepInbox>(pipe);
        }
        if (!announced) {
            PlayerLog(log, "dev_channel=local_pipe pid=" + std::to_string(GetCurrentProcessId()) +
                " commands=" + (commands_enabled ? "1" : "0") +
                " diagnostics=" + (diagnostics_enabled ? "1" : "0"));
            announced = true;
        }
        if (inbox) {
            if (const auto message = inbox->Advance()) {
                if (!message->data()) {
                    Reply(ErrorReply("", "request_too_large", "Request exceeded 16 KiB"));
                } else {
                    auto reply = Execute(*message, battle, runtime, diagnostics);
                    if (!pending_step) Reply(std::move(reply));
                }
            }
            return;
        }
        if (!connected) {
            if (!ConnectNamedPipe(pipe, nullptr)) {
                const auto error = GetLastError();
                if (error == ERROR_PIPE_LISTENING) return;
                if (error == ERROR_NO_DATA) { Disconnect(); return; }
                if (error != ERROR_PIPE_CONNECTED) {
                    throw std::runtime_error("Player dev pipe connect failed: " + std::to_string(error));
                }
            }
            connected = true;
            answered = false;
            connected_ms = GetTickCount64();
        }
        std::array<char, kRequestBufferBytes> buffer{};
        DWORD count = 0;
        if (!ReadFile(pipe, buffer.data(), static_cast<DWORD>(buffer.size()), &count, nullptr)) {
            const auto error = GetLastError();
            if (error == ERROR_NO_DATA && GetTickCount64() - connected_ms < kIdleDisconnectMs) return;
            if (error == ERROR_MORE_DATA) {
                const auto reply = ErrorReply("", "request_too_large", "Request exceeded 16 KiB");
                DWORD written = 0;
                WriteFile(pipe, reply.data(), static_cast<DWORD>(reply.size()), &written, nullptr);
                Disconnect();
                return;
            }
            if (error == ERROR_NO_DATA || error == ERROR_BROKEN_PIPE) {
                Disconnect();
                return;
            }
            throw std::runtime_error("Player dev pipe read failed: " + std::to_string(error));
        }
        if (answered) {
            Disconnect();
            return;
        }
        auto reply = Execute({buffer.data(), count}, battle, runtime, diagnostics);
        if (!pending_step) Reply(std::move(reply));
    }

    void Reply(std::string reply) {
        if (reply.size() > kResponseBufferBytes) {
            reply = ErrorReply("", "response_too_large", "Response exceeded 128 KiB");
        }
        if (inbox) {
            inbox->Reply(std::move(reply));
            return;
        }
        DWORD written = 0;
        if (!WriteFile(pipe, reply.data(), static_cast<DWORD>(reply.size()), &written, nullptr) ||
            written != reply.size()) {
            const auto error = GetLastError();
            Disconnect();
            if (error != ERROR_BROKEN_PIPE && error != ERROR_NO_DATA) {
                throw std::runtime_error("Player dev pipe reply failed: " + std::to_string(error));
            }
        } else {
            answered = true;
            connected_ms = GetTickCount64();
        }
    }

    void OnBattleFixedUpdate(const BattleStartup& battle, il2cpp::Runtime& runtime, il2cpp::Object* controller) {
        if (!Enabled() || !commands_enabled || !step_active || controller == nullptr) return;
        // Every synchronous fast step starts at the controller's reported
        // frame. Like the framework, require one tick per call even when the
        // whole batch would otherwise land exactly on its requested target.
        const bool checked = screen_opening && pending_step && step_target_frame;
        if (checked) {
            auto& request = *pending_step;
            bool valid = false;
            try {
                valid = request.session == battle.SessionNumber() &&
                        controller == battle.ObservedController() &&
                        request.cursor < *step_target_frame &&
                        runtime.ScreenFrame() == request.cursor + 1;
            } catch (const std::exception&) {
                // An unavailable counter cannot establish continuity.
            }
            if (!valid) {
                request.clock_error = true;
                hold_session = request.session;
                ClearStep();
                return;
            }
            ++request.cursor;
        }
        if (!ControllerPlaying(runtime, controller)) {
            ClearStep();
            return;
        }
        const bool reached_frame = step_target_frame && (checked
            ? pending_step->cursor == *step_target_frame
            : UnboxValue<std::uint32_t>(runtime, runtime.CallStatic(
                  "Torappu.Battle", "BattleController", "get_fixedFrameCnt")) >= *step_target_frame);
        const bool reached_time = step_target_time && FixedAsFloat(
            runtime, runtime.CallStatic("Torappu.Battle", "BattleController", "get_userFixedPlayTime"))
            >= *step_target_time;
        // The original update and the ordinary per-frame sample have both
        // completed. A guard may pause the step but can never replace settlement.
        if (until_exit && battle.FirstExperimentExit()) screen_hit = "enemy_exit";
        else if (!until_left.empty() && battle.ExperimentUnitLeft(until_left)) screen_hit = "unit_left";
        if (reached_frame || reached_time || !screen_hit.empty()) {
            // Pausing inside the controller prevents later fixed callbacks
            // (including recovery tweens) from finishing this frame. In a
            // full Unity step, hold the controller now and pause in Update
            // before replying to the client. No second logic tick is allowed.
            if (battle.ClientClock() && scripted) pause_after_fixed = step_session;
            else SetControllerPaused(runtime, controller, true);
            if (scripted) hold_session = step_session;
            ClearStep();
        }
    }
};

BattleDevChannel::BattleDevChannel() : impl_(std::make_unique<Impl>()) {}
BattleDevChannel::~BattleDevChannel() = default;

void BattleDevChannel::Configure(bool enable_commands, bool enable_diagnostics) {
    impl_->commands_enabled = enable_commands;
    impl_->diagnostics_enabled = enable_diagnostics;
    impl_->scripted = enable_commands && GetEnvironmentVariableW(L"ARKROGUE_EXPERIMENT", nullptr, 0);
    impl_->screen_opening = impl_->scripted && GetEnvironmentVariableW(L"ARKROGUE_SCREEN_FAST", nullptr, 0);
    char raw[4]{};
    const auto n = GetEnvironmentVariableA("ARKROGUE_STEP_BATCH", raw, sizeof(raw));
    if (enable_commands && n && n < sizeof(raw)) {
        unsigned batch = 0;
        auto parsed = std::from_chars(raw, raw + n, batch);
        if (parsed.ec == std::errc{} && parsed.ptr == raw + n && batch >= 1 && batch <= (impl_->screen_opening ? 256u : 64u))
            impl_->step_batch = batch;
    }
}

unsigned BattleDevChannel::StepBatch() const noexcept {
    return impl_->step_active && impl_->step_target_frame ? impl_->step_batch : 1;
}

bool BattleDevChannel::WaitingForOpening(const BattleStartup& battle, il2cpp::Runtime& runtime,
                                          il2cpp::Object* controller) const {
    if (!impl_->screen_opening || impl_->opened_session == battle.SessionNumber() ||
        controller != battle.ObservedController() || battle.Configuration().axis) return false;
    return (battle.State() == BattleStartupState::Ready || battle.State() == BattleStartupState::Running)
        && ControllerPlaying(runtime, controller);
}

bool BattleDevChannel::Holding(const BattleStartup& battle) const noexcept {
    return impl_->hold_session == battle.SessionNumber() &&
           battle.State() == BattleStartupState::Running;
}

bool BattleDevChannel::StepReplyReady(const BattleStartup& battle) const noexcept {
    return impl_->screen_opening && impl_->pending_step && !impl_->pending_step->has_command &&
           !impl_->step_active && Holding(battle);
}

bool BattleDevChannel::WaitForInput(HANDLE timeout) const noexcept {
    if (!impl_->inbox) return false;
    if (auto event = impl_->inbox->ReadyEvent()) {
        HANDLE handles[]{event, timeout};
        return WaitForMultipleObjects(2, handles, FALSE, 2) != WAIT_FAILED;
    }
    return impl_->inbox->NeedsPoll();
}

bool BattleDevChannel::MeasuringScreenFrame(const BattleStartup& battle) const noexcept {
    return impl_->screen_opening && impl_->step_active && impl_->step_target_frame &&
           impl_->step_session == battle.SessionNumber() && battle.State() == BattleStartupState::Running;
}

bool BattleDevChannel::CanContinueBatch() const noexcept {
    // A queued operation and its witness must start on a fresh Unity
    // boundary. Joining their enclosing batches can shift map positions.
    return impl_->pending_step && !impl_->pending_step->has_command && impl_->step_active;
}

bool BattleDevChannel::Enabled() const noexcept { return impl_->Enabled(); }
bool BattleDevChannel::CommandsEnabled() const noexcept { return impl_->commands_enabled; }
bool BattleDevChannel::DiagnosticsEnabled() const noexcept { return impl_->diagnostics_enabled; }

void BattleDevChannel::Tick(BattleStartup& battle, il2cpp::Runtime& runtime,
                            const BattleDiagnostics& diagnostics, HANDLE log) {
    impl_->Tick(battle, runtime, diagnostics, log);
}

void BattleDevChannel::OnBattleFixedUpdate(const BattleStartup& battle, il2cpp::Runtime& runtime, il2cpp::Object* controller) {
    impl_->OnBattleFixedUpdate(battle, runtime, controller);
}

}  // namespace ark
