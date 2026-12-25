#include "session_control.h"
#include "control_wire.h"

#include "battle.h"
#include "configuration.h"
#include "bootstrap.h"

#include <array>
#include <charconv>
#include <stdexcept>
#include <string>

namespace ark {
struct SessionControl::Impl {
    HANDLE pipe = INVALID_HANDLE_VALUE;
    DWORD host_pid = 0;
    HANDLE host_process = nullptr;
    std::wstring pipe_token;

    Impl() {
        wchar_t pid[32]{}, token[65]{};
        const DWORD pid_length = GetEnvironmentVariableW(L"ARKROGUE_HOST_PID", pid, 32);
        const DWORD token_length = GetEnvironmentVariableW(L"ARKROGUE_PIPE_TOKEN", token, 65);
        if (!pid_length && !token_length) return;
        if (!pid_length || pid_length >= 32 || token_length != 64)
            throw std::runtime_error("Invalid Player host identity");
        for (auto c : std::wstring_view(pid, pid_length))
            if (c < L'0' || c > L'9') throw std::runtime_error("Invalid Player host PID");
        wchar_t* end = nullptr;
        const auto value = wcstoull(pid, &end, 10);
        if (end == pid || *end || !value || value > MAXDWORD || pid[0] < L'0' || pid[0] > L'9')
            throw std::runtime_error("Invalid Player host PID");
        for (auto c : std::wstring_view(token, 64))
            if (!((c >= L'0' && c <= L'9') || (c >= L'a' && c <= L'f')))
                throw std::runtime_error("Invalid Player pipe token");
        host_pid = static_cast<DWORD>(value);
        host_process = OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, host_pid);
        if (!host_process || WaitForSingleObject(host_process, 0) != WAIT_TIMEOUT) {
            if (host_process) CloseHandle(host_process);
            host_process = nullptr;
            throw std::runtime_error("Player host process is unavailable");
        }
        pipe_token.assign(token, 64);
    }
    bool connected = false;
    bool announced = false;
    ULONGLONG connected_ms = 0;
    std::uint64_t last_sequence = 0;

    ~Impl() { if (pipe != INVALID_HANDLE_VALUE) CloseHandle(pipe); if (host_process) CloseHandle(host_process); }

    std::string Reply(BattleStartup& battle, std::string_view result) const {
        return "{\"protocol_version\":" + std::to_string(PlayerProtocolVersion) + ",\"state_name\":" + QuoteJson(PlayerStateName(battle.State())) + ",\"result\":\"" + std::string(result) + "\",\"pid\":" +
               std::to_string(GetCurrentProcessId()) + ",\"session\":" +
               std::to_string(battle.SessionNumber()) + ",\"state\":" +
               std::to_string(static_cast<int>(battle.State())) + ",\"phase\":\"" +
               std::string(battle.LastStep()) + "\",\"presentation_complete\":" +
               (battle.PresentationComplete() ? "true" : "false") + ",\"next_sequence\":" +
               std::to_string(last_sequence + 1) + ",\"stage_id\":" + QuoteJson(battle.Configuration().stage_id) +
               ",\"snapshot_sha256\":" + QuoteJson(battle.Configuration().snapshot_sha256) +
               ",\"last_record_session\":" + std::to_string(battle.LastRecordedSession()) +
               ",\"last_record\":" + QuoteJson(battle.LastRecordPath()) +
               ",\"request_error\":" + QuoteJson(battle.LastRequestError()) +
               ",\"record_decision\":" + QuoteJson(battle.RecordDecision()) +
               ",\"record_error\":" + QuoteJson(battle.RecordError()) +
               ",\"operation_record\":" + QuoteJson(battle.OperationRecordPath()) +
               ",\"failure_confirmation_ready\":" + (battle.FailureConfirmationReady() ? "true" : "false") + "}\n";
    }

    std::string Execute(std::string_view request, BattleStartup& battle, bool& quit) {
        ControlRequest parsed;
        if (!ParseControlRequest(request, parsed)) return Reply(battle, "invalid_request");
        const auto [command, session, sequence, record] = parsed;
        // Restore the short inter-case polling interval at the first real
        // host request, before the setup round trips for the next session.
        battle.WakeForControl();
        if (command == "status") return Reply(battle, "ok");
        const auto identity_error = CheckControlIdentity(parsed, battle.SessionNumber(), last_sequence + 1);
        if (!identity_error.empty()) return Reply(battle, identity_error);
        bool accepted = false;
        if (command == "restart") accepted = battle.Restart();
        else if (command == "confirm_failure") accepted = battle.ConfirmFailure();
        else if (command == "save_record") accepted = battle.DecideRecord(true);
        else if (command == "discard_record") accepted = battle.DecideRecord(false);
        else if (command == "start" || command == "resources") {
            std::filesystem::path path;
            try {
                if (!record.empty()) {
                    path = PathFromUtf8(record);
                    if (!path.is_absolute()) return Reply(battle, "invalid_request");
                }
            } catch (const std::exception&) { return Reply(battle, "invalid_request"); }
            if (command == "resources" && path.empty()) return Reply(battle, "invalid_request");
            accepted = command == "start" ? battle.Start(path) : battle.ExtendResources(path);
        }
        else if (command == "end") accepted = battle.End();
        else if (command == "quit") {
            accepted = battle.State() == BattleStartupState::EnvironmentReady ||
                       battle.State() == BattleStartupState::Failed;
            quit = accepted;
        } else return Reply(battle, "invalid_command");
        // 已处理但未接受的请求同样消耗序号，避免迟到请求再次改变状态。
        last_sequence = sequence;
        return Reply(battle, accepted ? "accepted" :
            ((command == "start" || command == "resources") && !battle.LastRequestError().empty() ? "configuration_rejected" : "invalid_state"));
    }

    void Disconnect() {
        DisconnectNamedPipe(pipe);
        connected = false;
    }

    bool Tick(BattleStartup& battle, HANDLE log) {
        if (pipe == INVALID_HANDLE_VALUE) {
            auto name = L"\\\\.\\pipe\\ArkRogue." + std::to_wstring(GetCurrentProcessId());
            if (!pipe_token.empty()) name += L"." + pipe_token;
            pipe = CreateNamedPipeW(name.c_str(), PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
                PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_NOWAIT | PIPE_REJECT_REMOTE_CLIENTS,
                1, 32768, 16384, 0, nullptr);
            if (pipe == INVALID_HANDLE_VALUE) {
                throw std::runtime_error("Cannot create Player control pipe: " + std::to_string(GetLastError()));
            }
        }
        if (!announced) {
            PlayerLog(log, "session_control=local_pipe pid=" + std::to_string(GetCurrentProcessId()));
            announced = true;
        }
        if (!connected) {
            if (!ConnectNamedPipe(pipe, nullptr)) {
                const auto error = GetLastError();
                if (error == ERROR_PIPE_LISTENING) return false;
                if (error == ERROR_NO_DATA) { Disconnect(); return false; }
                if (error != ERROR_PIPE_CONNECTED) {
                    throw std::runtime_error("Player pipe connection failed: " + std::to_string(error));
                }
            }
            if (host_pid) {
                ULONG client_pid = 0;
                if (WaitForSingleObject(host_process, 0) != WAIT_TIMEOUT ||
                    !GetNamedPipeClientProcessId(pipe, &client_pid) || client_pid != host_pid) {
                    Disconnect();
                    return false;
                }
            }
            connected = true;
            connected_ms = GetTickCount64();
        }
        std::array<char, 16384> buffer{};
        DWORD count = 0;
        if (!ReadFile(pipe, buffer.data(), static_cast<DWORD>(buffer.size()), &count, nullptr)) {
            const auto error = GetLastError();
            if (error == ERROR_NO_DATA && GetTickCount64() - connected_ms < 2000) return false;
            if (error == ERROR_NO_DATA || error == ERROR_BROKEN_PIPE || error == ERROR_MORE_DATA) { Disconnect(); return false; }
            throw std::runtime_error("Player pipe read failed: " + std::to_string(error));
        }
        bool quit = false;
        const auto reply = Execute({buffer.data(), count}, battle, quit);
        DWORD written = 0;
        if (!WriteFile(pipe, reply.data(), static_cast<DWORD>(reply.size()), &written, nullptr) || written != reply.size()) {
            const auto error = GetLastError();
            Disconnect();
            if (error != ERROR_BROKEN_PIPE && error != ERROR_NO_DATA) {
                throw std::runtime_error("Player pipe reply failed: " + std::to_string(error));
            }
        } else {
            // 等客户端读完或超时再断开；不在 Unity 主线程 FlushFileBuffers 等待。
            connected_ms = GetTickCount64();
        }
        return quit;
    }
};

SessionControl::SessionControl() : impl_(std::make_unique<Impl>()) {}
SessionControl::~SessionControl() = default;
bool SessionControl::Tick(BattleStartup& battle, HANDLE log) {
    return impl_->Tick(battle, log);
}
}  // namespace ark
