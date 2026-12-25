#include "observation.h"

#include "battle.h"
#include "battle_inspection.h"
#include "bootstrap.h"
#include "configuration.h"

#include <array>
#include <charconv>
#include <cmath>
#include <deque>
#include <optional>
#include <stdexcept>
#include <string>

namespace ark {
namespace {
constexpr std::size_t kHistory = 256;
constexpr std::size_t kPage = 32;
constexpr DWORD kResponseBytes = 32768;
constexpr DWORD kRequestBytes = 256;
constexpr ULONGLONG kClientTimeoutMs = 250;

template <typename T>
std::string NullableInteger(std::optional<T> value) {
    return value ? std::to_string(*value) : "null";
}

std::string Number(float value) {
    if (!std::isfinite(value)) return "null";
    char buffer[32];
    const auto encoded = std::to_chars(buffer, buffer + sizeof(buffer), value);
    if (encoded.ec != std::errc{}) throw std::runtime_error("Cannot encode observation number");
    return {buffer, encoded.ptr};
}

template <typename T>
std::optional<T> ParseNumber(std::string_view value) {
    T number{};
    const auto result = std::from_chars(value.data(), value.data() + value.size(), number);
    if (result.ec != std::errc{} || result.ptr != value.data() + value.size()) return std::nullopt;
    return number;
}
}  // namespace

struct PlayerObservation::Impl {
    struct Event {
        std::uint64_t sequence;
        std::uint64_t session;
        std::optional<std::uint32_t> frame;
        std::string_view name;
        std::string fields;
    };

    HANDLE pipe = INVALID_HANDLE_VALUE;
    bool connected = false;
    bool answered = false;
    bool failure_logged = false;
    bool request_failure_logged = false;
    bool hook_failed = false;
    ULONGLONG connected_ms = 0;
    std::deque<Event> events;
    std::uint64_t sequence = 0;
    std::uint64_t observed_session = 0;
    std::uint64_t archived_session = 0;
    bool ready = false;
    bool started = false;
    bool finished = false;
    bool failed = false;
    const std::string pid = std::to_string(GetCurrentProcessId());
    const std::string stream_id = pid + "-" + std::to_string(GetTickCount64());

    ~Impl() { if (pipe != INVALID_HANDLE_VALUE) CloseHandle(pipe); }

    void Push(std::uint64_t session, std::optional<std::uint32_t> frame,
              std::string_view name, std::string fields = {}) {
        events.push_back({sequence + 1, session, frame, name, std::move(fields)});
        ++sequence;
        if (events.size() > kHistory) events.pop_front();
    }

    void NewSession(std::uint64_t session) {
        if (observed_session == session) return;
        observed_session = session;
        ready = started = finished = failed = false;
    }

    void Ready(std::uint64_t session, std::uint32_t frame) {
        NewSession(session);
        if (!ready) {
            Push(session, frame, "session_ready");
            ready = true;
        }
    }

    void Started(std::uint64_t session, std::uint32_t frame) {
        Ready(session, frame);
        if (!started) {
            Push(session, frame, "battle_started");
            started = true;
        }
    }

    void UpdateLifecycle(BattleStartup& battle, il2cpp::Runtime& runtime) {
        const auto session = battle.SessionNumber();
        NewSession(session);
        const auto state = battle.State();
        if (session && battle.ObservedController()) {
            if (state == BattleStartupState::Ready && !ready) {
                Ready(session, BattleInspection::FrameNumber(runtime));
            } else if (state == BattleStartupState::Running && !started) {
                Started(session, BattleInspection::FrameNumber(runtime));
            } else if (state == BattleStartupState::Finished && !finished) {
                const auto frame = BattleInspection::FrameNumber(runtime);
                Started(session, frame);
                Push(session, frame, "battle_finished");
                finished = true;
            }
        }
        if (session && state == BattleStartupState::Failed && !failed) {
            Push(session, std::nullopt, "session_failed");
            failed = true;
        }
        if (battle.LastRecordedSession() != archived_session) {
            archived_session = battle.LastRecordedSession();
            Push(archived_session, std::nullopt, "session_archived",
                ",\"outcome\":" + QuoteJson(battle.LastRecordedOutcome()));
        }
    }

    std::string Header(std::string_view kind) const {
        auto header = "{\"schema\":" + QuoteJson(PlayerObservationSchema);
        header += ",\"api\":{\"major\":1,\"minor\":0}";
        return header + ",\"kind\":" + QuoteJson(kind) + ",\"pid\":" + pid +
            ",\"stream_id\":" + QuoteJson(stream_id);
    }

    std::string Error(std::string_view error) const {
        return Header("error") + ",\"code\":" + QuoteJson(error) + "}\n";
    }

    std::string Snapshot(BattleStartup& battle, il2cpp::Runtime& runtime,
                         const BattleInspection& inspection) const {
        auto reply = Header("snapshot") + ",\"session\":" + std::to_string(battle.SessionNumber()) +
            ",\"state\":" + QuoteJson(PlayerStateName(battle.State())) +
            ",\"stage_id\":" + QuoteJson(battle.Configuration().stage_id) +
            ",\"snapshot_sha256\":" + QuoteJson(battle.Configuration().snapshot_sha256) +
            ",\"presentation_complete\":" + (battle.PresentationComplete() ? "true" : "false") +
            ",\"frame\":";
        if (auto* controller = battle.ObservedController()) {
            const auto frame = inspection.ReadFrame(runtime, controller);
            reply += "{\"number\":" + std::to_string(frame.number) +
                ",\"elapsed_seconds\":" + Number(frame.elapsed_seconds) +
                ",\"paused\":" + (frame.paused ? "true" : "false") +
                ",\"wave_count\":" + std::to_string(frame.wave_count) +
                ",\"active_wave\":" + NullableInteger(frame.active_wave) + "}";
        } else {
            reply += "null";
        }
        reply += ",\"last_result\":";
        if (battle.LastRecordedSession()) {
            reply += "{\"session\":" + std::to_string(battle.LastRecordedSession()) +
                ",\"outcome\":" + QuoteJson(battle.LastRecordedOutcome()) + "}";
        } else {
            reply += "null";
        }
        return reply + "}\n";
    }

    std::string Units(BattleStartup& battle, il2cpp::Runtime& runtime,
                        const BattleInspection& inspection, std::string_view collection, int offset) const {
        auto* controller = battle.ObservedController();
        if (!controller) return Error("battle_unavailable");
        static constexpr std::array<std::string_view, 10> names{
            "max_hp", "attack", "defense", "magic_resistance", "block_count",
            "move_speed", "attack_speed", "attack_interval", "cost", "base_attack_interval"
        };
        const auto page = inspection.ReadUnitDetails(runtime, controller, collection == "character", offset);
        auto reply = Header("units") + ",\"session\":" + std::to_string(battle.SessionNumber()) +
            ",\"frame\":" + std::to_string(page.frame) + ",\"collection\":" + QuoteJson(collection) +
            ",\"offset\":" + std::to_string(offset) + ",\"total\":" + std::to_string(page.total) +
            ",\"units\":[";
        auto next_offset = page.next_offset;
        bool first = true;
        for (const auto& detail : page.units) {
            std::string row = "{\"instance_uid\":" + std::to_string(detail.unit.uid) +
                ",\"id\":" + QuoteJson(detail.unit.id) +
                ",\"collection\":" + QuoteJson(collection) +
                ",\"hp\":" + Number(detail.unit.hp) +
                ",\"max_hp\":" + Number(detail.unit.max_hp) +
                ",\"attributes\":{";
            for (std::size_t i = 0; i < names.size(); ++i) {
                if (i) row += ',';
                row += QuoteJson(names[i]) + ":" + (detail.attributes[i] ? Number(*detail.attributes[i]) : "null");
            }
            row += "},\"baseline_attributes\":{";
            for (std::size_t i = 0; i < names.size(); ++i) {
                if (i) row += ',';
                row += QuoteJson(names[i]) + ":" + (detail.baseline[i] ? Number(*detail.baseline[i]) : "null");
            }
            row += "},\"effects_available\":false,\"effects\":[]}";
            if (reply.size() + row.size() > kResponseBytes - 64) {
                if (first) return Error("response_too_large");
                next_offset = detail.unit.collection_index;
                break;
            }
            if (!first) reply += ',';
            first = false;
            reply += row;
        }
        return reply + "],\"next_offset\":" + NullableInteger(next_offset) + "}\n";
    }

    std::string Waves(BattleStartup& battle, il2cpp::Runtime& runtime,
                        const BattleInspection& inspection) const {
        auto* controller = battle.ObservedController();
        if (!controller) return Error("battle_unavailable");
        const auto schedule = inspection.ReadWaveSchedule(runtime, controller);
        const auto frame = inspection.ReadFrame(runtime, controller);
        std::string reply = Header("waves") + ",\"session\":" +
            std::to_string(battle.SessionNumber()) + ",\"frame\":" + std::to_string(schedule.frame) +
            ",\"elapsed_seconds\":" + Number(schedule.elapsed_seconds) +
            ",\"active_wave\":" + NullableInteger(schedule.active_wave) + ",\"wave_count\":" +
            std::to_string(frame.wave_count) + ",\"waves\":[";
        for (int wave = 0; wave < frame.wave_count; ++wave) {
            if (wave) reply += ',';
            reply += "{\"index\":" + std::to_string(wave) + ",\"groups\":[";
            bool first = true;
            for (const auto& spawn : schedule.spawns) {
                if (spawn.wave != wave) continue;
                std::string group = "{\"group\":" + std::to_string(spawn.group) +
                    ",\"offset_seconds\":" + Number(spawn.offset_seconds) +
                    ",\"enemy_id\":" + QuoteJson(spawn.enemy_id) +
                    ",\"enemy_name\":" + QuoteJson(spawn.enemy_name) +
                    ",\"count\":" + std::to_string(spawn.count) +
                    ",\"spawned\":" + std::to_string(spawn.spawned) +
                    ",\"random\":" + std::string(spawn.random ? "true" : "false") + "}";
                if (reply.size() + group.size() > kResponseBytes - 128) return Error("response_too_large");
                if (!first) reply += ',';
                first = false;
                reply += group;
            }
            reply += "]}";
            if (reply.size() > kResponseBytes - 128) return Error("response_too_large");
        }
        return reply + "]}\n";
    }

    std::string Events(std::uint64_t after) const {
        if (after > sequence) return Error("invalid_cursor");
        const auto oldest = events.empty() ? 0 : events.front().sequence;
        const bool gap = oldest && after < oldest - 1;
        auto reply = Header("events") + ",\"oldest_sequence\":" + std::to_string(oldest) +
            ",\"latest_sequence\":" + std::to_string(sequence) +
            ",\"gap\":" + (gap ? "true" : "false") + ",\"events\":[";
        std::uint64_t next = after;
        std::size_t count = 0;
        for (const auto& event : events) {
            if (event.sequence <= after) continue;
            if (count == kPage) break;
            if (count++) reply += ',';
            next = event.sequence;
            reply += "{\"sequence\":" + std::to_string(next) + ",\"session\":" +
                std::to_string(event.session) + ",\"frame\":" + NullableInteger(event.frame) +
                ",\"event\":" + QuoteJson(event.name) + event.fields + "}";
        }
        return reply + "],\"next_cursor\":" + std::to_string(next) + "}\n";
    }

    std::string Reply(std::string_view request, BattleStartup& battle, il2cpp::Runtime& runtime,
                      const BattleInspection& inspection) const {
        if (request.empty() || request.back() != '\n') return Error("invalid_request");
        request.remove_suffix(1);
        if (request == "snapshot") return Snapshot(battle, runtime, inspection);
        if (request == "waves") return Waves(battle, runtime, inspection);
        if (request.starts_with("events ")) {
            const auto cursor = ParseNumber<std::uint64_t>(request.substr(7));
            if (cursor) return Events(*cursor);
        }
        if (request.starts_with("units ")) {
            const auto separator = request.find(' ', 6);
            if (separator != request.npos) {
                const auto collection = request.substr(6, separator - 6);
                const auto offset = ParseNumber<int>(request.substr(separator + 1));
                if ((collection == "character" || collection == "enemy") && offset && *offset >= 0) {
                    return Units(battle, runtime, inspection, collection, *offset);
                }
            }
        }
        return Error("invalid_request");
    }

    void Disconnect() {
        DisconnectNamedPipe(pipe);
        connected = answered = false;
    }

    void Serve(BattleStartup& battle, il2cpp::Runtime& runtime, const BattleInspection& inspection, HANDLE log) {
        if (pipe == INVALID_HANDLE_VALUE) {
            const auto name = L"\\\\.\\pipe\\ArkRogueObserve." + std::to_wstring(GetCurrentProcessId());
            pipe = CreateNamedPipeW(name.c_str(), PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
                PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_NOWAIT | PIPE_REJECT_REMOTE_CLIENTS,
                1, kResponseBytes, kRequestBytes, 0, nullptr);
            if (pipe == INVALID_HANDLE_VALUE) throw std::runtime_error("Cannot create observation pipe");
        }
        if (!connected) {
            if (!ConnectNamedPipe(pipe, nullptr)) {
                const auto error = GetLastError();
                if (error == ERROR_PIPE_LISTENING) return;
                if (error == ERROR_NO_DATA) { Disconnect(); return; }
                if (error != ERROR_PIPE_CONNECTED) throw std::runtime_error("Cannot connect observation pipe");
            }
            connected = true;
            connected_ms = GetTickCount64();
        }
        std::array<char, kRequestBytes> bytes{};
        DWORD read = 0;
        if (!ReadFile(pipe, bytes.data(), static_cast<DWORD>(bytes.size()), &read, nullptr)) {
            if (GetLastError() == ERROR_NO_DATA && GetTickCount64() - connected_ms < kClientTimeoutMs) return;
            Disconnect();
            return;
        }
        if (answered) { Disconnect(); return; }
        std::string reply;
        try {
            reply = Reply({bytes.data(), read}, battle, runtime, inspection);
        } catch (const std::exception& error) {
            if (!request_failure_logged) {
                PlayerLog(log, "observation_request_error=" + std::string(error.what()));
                request_failure_logged = true;
            }
            reply = Error("observation_unavailable");
        }
        if (reply.size() > kResponseBytes) reply = Error("response_too_large");
        DWORD written = 0;
        if (!WriteFile(pipe, reply.data(), static_cast<DWORD>(reply.size()), &written, nullptr) ||
                written != reply.size()) {
            Disconnect();
            return;
        }
        answered = true;
        connected_ms = GetTickCount64();
    }
};

PlayerObservation::PlayerObservation() : impl_(std::make_unique<Impl>()) {}
PlayerObservation::~PlayerObservation() = default;

void PlayerObservation::Tick(BattleStartup& battle, il2cpp::Runtime& runtime,
                             const BattleInspection& inspection, HANDLE log) {
    const auto report = [&](const std::exception& error) {
        if (impl_->failure_logged) return;
        impl_->failure_logged = true;
        PlayerLog(log, "observation_error=" + std::string(error.what()));
    };
    try {
        impl_->UpdateLifecycle(battle, runtime);
        if (impl_->hook_failed) {
            impl_->Push(battle.SessionNumber(), std::nullopt, "capture_failed");
            impl_->hook_failed = false;
        }
    } catch (const std::exception& error) {
        report(error);
    }
    try {
        impl_->Serve(battle, runtime, inspection, log);
    } catch (const std::exception& error) {
        report(error);
    }
}

void PlayerObservation::WaveStarted(std::uint64_t session, il2cpp::Runtime& runtime, int wave) noexcept {
    try {
        const auto frame = BattleInspection::FrameNumber(runtime);
        impl_->Started(session, frame);
        impl_->Push(session, frame, "wave_started", ",\"wave\":" + std::to_string(wave));
    } catch (...) {
        impl_->hook_failed = true;
    }
}

void PlayerObservation::EnemyBorn(std::uint64_t session, il2cpp::Runtime& runtime, il2cpp::Object* enemy) noexcept {
    try {
        const auto frame = BattleInspection::FrameNumber(runtime);
        const auto uid = BattleInspection::UnitIdentity(runtime, enemy);
        impl_->Started(session, frame);
        impl_->Push(session, frame, "enemy_born", ",\"instance_uid\":" + std::to_string(uid));
    } catch (...) {
        impl_->hook_failed = true;
    }
}
}  // namespace ark
