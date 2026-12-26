#include "bootstrap.h"

#include "battle.h"
#include "screen_pose_runtime.h"
#include "battle_attribution.h"
#include "battle_deployment.h"
#include "battle_dev_channel.h"
#include "battle_diagnostics.h"
#include "battle_inspection.h"
#include "observation.h"
#include "battle_inspection_ui.h"
#include "configuration.h"
#include "il2cpp.h"
#include "native_bindings.h"
#include "protocol.h"
#include "session_control.h"
#include "standard_compat.h"
#if defined(ARKROGUE_PLAYER_VERIFY_OPERATIONS)
#include "../../../../tools/player/verify_operations.h"
#endif
#include <MinHook.h>
#include <windowsx.h>

#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace ark {
namespace {

struct KeyboardPreference {
    std::string_view name;
    const wchar_t* registry_name;
    std::string value;
};

void LoadKeyboardPreference(il2cpp::Runtime& runtime, HANDLE log, KeyboardPreference& preference) {
    // 固定版 Unity PlayerPrefs 使用带终止空字节的 UTF-8 REG_BINARY 字符串。
    constexpr wchar_t official_preferences[] = L"Software\\HyperGryph\\Arknights";
    DWORD bytes = 0;
    auto result = RegGetValueW(HKEY_CURRENT_USER, official_preferences, preference.registry_name,
                               RRF_RT_REG_BINARY, nullptr, nullptr, &bytes);
    if (result == ERROR_FILE_NOT_FOUND || result == ERROR_PATH_NOT_FOUND) return;
    if (result == ERROR_SUCCESS && bytes > 1 && bytes <= 1024 * 1024) {
        std::string value(bytes, '\0');
        result = RegGetValueW(HKEY_CURRENT_USER, official_preferences, preference.registry_name,
                              RRF_RT_REG_BINARY, nullptr, value.data(), &bytes);
        if (result == ERROR_SUCCESS && bytes > 1 && value[bytes - 1] == '\0') {
            value.resize(bytes - 1);
            if (value.find('\0') == std::string::npos &&
                MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                                    static_cast<int>(value.size()), nullptr, 0) != 0) {
                try {
                    auto* json = runtime.FindClass("Newtonsoft.Json.Linq", "JObject", "Newtonsoft.Json");
                    std::array<void*, 1> arguments{runtime.NewString(value)};
                    runtime.CallStatic(json, "Parse", arguments);
                    preference.value = std::move(value);
                    return;
                } catch (const std::exception&) {
                    // 诊断只记录字段与失败阶段，避免输出用户的键位数据。
                }
            }
        }
    }
    PlayerLog(log, "keyboard_preference_unavailable key=" + std::string(preference.name) +
        " reason=" + (result == ERROR_SUCCESS ? "invalid_data" : std::to_string(result)));
}

void CheckHook(MH_STATUS status, const char* operation) {
    if (status != MH_OK) {
        throw std::runtime_error(std::string(operation) + ": " + MH_StatusToString(status));
    }
}

}  // namespace

void PlayerLog(HANDLE log, std::string_view message) {
    DWORD written = 0;
    WriteFile(log, message.data(), static_cast<DWORD>(message.size()), &written, nullptr);
    WriteFile(log, "\r\n", 2, &written, nullptr);
    FlushFileBuffers(log);
}

namespace {
ULONGLONG startup_clock_ms = 0;
}

void SetStartupClock(ULONGLONG started_ms) { startup_clock_ms = started_ms; }

void StartupTiming(HANDLE log, std::string_view stage, ULONGLONG started_ms,
                   std::string_view details) {
    if (log == nullptr) return;
    const auto now = GetTickCount64();
    PlayerLog(log, "elapsed_ms=" + std::to_string(now - startup_clock_ms) +
        " stage=" + std::string(stage) + " duration_ms=" + std::to_string(now - started_ms) +
        std::string(details));
}

struct PlayerSession::Impl {
    using Object = il2cpp::Object;
    using Method = il2cpp::Method;
    using InitCallback = int (*)(const char*);
    using QuitCallback = void (*)(const Method*);
    using UpdateCallback = void (*)(Object*, const Method*);
    using ReadPreference = Object* (*)(Object*, const Method*);
    using ReadUserInt = std::int32_t (*)(Object*, std::int32_t, const Method*);
    using WriteUserInt = void (*)(Object*, std::int32_t, const Method*);
    using DirectionSelected = void (*)(Object*, bool, std::int32_t, const Method*);
    using BeginDrag = void (*)(Object*, Object*, const Method*);
    using ExitDrag = void (*)(Object*, std::int32_t, const Method*);
    using SpawnInternal = bool (*)(Object*, std::uint32_t, std::int32_t, Object*, bool, bool, std::int32_t, const Method*);
    using SpawnFromSignature = bool (*)(Object*, const native::BattleCardSignature*, std::int32_t, Object*, bool, bool, const Method*);
    // Win64 passes the scheduler snapshot and enemy options by temporary address.
    using IteratorStep = bool (*)(Object*, const Method*);
    using WaveStart = void (*)(Object*, Object*, const Method*);
    using SpawnByIndex = Object* (*)(Object*, Object*, Object*, const void*, int, const void*, bool, const Method*);
    using SpawnByRoute = Object* (*)(Object*, Object*, Object*, const void*, Object*, const void*, const Method*);
    using PreprocessCharacter = void (*)(Object*, Object*, Object*, const Method*);
    using AssignEnemySkillBlackboard = void (*)(Object*, native::RelicInOut*, const Method*);
    using StormInit = void (*)(Object*, Object*, const Method*);
    using EnemyDisappear = void (*)(Object*, bool, const Method*);
    using EnemyExit = void (*)(Object*, const Method*);
    using EnemyReachedExit = void (*)(Object*, Object*, Object*, const Method*);
    using EnemyRecycled = void (*)(Object*, Object*, const Method*);
    using SetHp = void (*)(Object*, std::int64_t, const Method*);
    using ApplyModifier = bool (*)(Object*, void*, bool, const Method*);
    using ExecuteSpell = bool (*)(Object*, Object*, const Method*);
    using HitTarget = void (*)(Object*, Object*, const Method*);
    static inline Impl* active = nullptr;

    HMODULE game;
    HMODULE engine;
    HANDLE log;
    std::filesystem::path data_directory;
    std::filesystem::path configuration_path;
    std::filesystem::path records_directory;
    DevChannelOptions dev_options;
    il2cpp::Runtime runtime;
    BattleStartup battle{log};
    SessionControl control;
    PlayerObservation observation;
    BattleDiagnostics diagnostics;
    BattleDevChannel dev_channel;
    HANDLE step_timer = nullptr;
    Object* (*original_sweep)(const Method*) = nullptr;
    static constexpr bool kEnableBattleInspectionUi = false;
    BattleInspection inspection;
    BattleInspectionUi inspection_ui;
    IteratorStep original_queue_advance = nullptr;
    IteratorStep original_queue_wait = nullptr;
    UpdateCallback original_checkpoint_move = nullptr;
    WaveStart original_wave_start = nullptr;
    SpawnByIndex original_spawn_by_index = nullptr;
    SpawnByRoute original_spawn_by_route = nullptr;
    PreprocessCharacter original_preprocess_character = nullptr;
    AssignEnemySkillBlackboard original_assign_enemy_skill_blackboard = nullptr;
    StormInit original_storm_init = nullptr;
    bool storm_init_active = false;
    EnemyDisappear original_enemy_disappear = nullptr;
    EnemyExit original_enemy_exit = nullptr;
    EnemyExit original_enemy_born = nullptr;
    EnemyReachedExit original_enemy_reached_exit = nullptr;
    EnemyRecycled original_enemy_recycled = nullptr;
    SetHp original_set_hp = nullptr;
    ApplyModifier original_apply_modifier = nullptr;
    ExecuteSpell original_execute_spell = nullptr;
    HitTarget original_hit_target = nullptr;
    ULONGLONG last_inspection = 0;
    std::string inspection_error;
    std::string unit_inspection_error;
    bool baseline_error_logged = false;
    bool input_baselines_captured = false;
    bool sample_error_logged = false;
    bool can_pick_unit = false;
#if defined(ARKROGUE_PLAYER_VERIFY_OPERATIONS)
    OperationVerification verification;
#endif
    il2cpp::RootHandle driver = 0;
    il2cpp::RootHandle local_preference_id = 0;
    il2cpp::Class* preference_wrapper = nullptr;
    InitCallback original_init = nullptr;
    void* init_address = nullptr;
    DWORD unity_thread = 0;
    QuitCallback original_quit = nullptr;
    UpdateCallback original_global_update = nullptr;
    ReadPreference original_read_preference = nullptr;
    ReadUserInt original_read_user_int = nullptr;
    WriteUserInt original_write_user_int = nullptr;
    BeginDrag original_begin_drag = nullptr;
    ExitDrag original_exit_drag = nullptr;
    UpdateCallback original_fixed_update = nullptr;
    SpawnInternal original_spawn_internal = nullptr;
    SpawnFromSignature original_spawn_from_signature = nullptr;
    BattleStartup::DuelConfirmCallback original_duel_confirmation = nullptr;
    DirectionSelected original_direction_selected = nullptr;
    std::array<KeyboardPreference, 2> keyboard_preferences{{
        {"KEYBOARD_SETTING_V2", L"KEYBOARD_SETTING_V2_h476498874", {}},
        {"KEYBOARD_SETTING", L"KEYBOARD_SETTING_h2904437537", {}},
    }};
    DWORD preference_thread = 0;
    Object* paused_drag_state = nullptr;
    std::uint64_t paused_drag_session = 0;
    bool hooks_initialized = false;
    bool started = false;
    bool runtime_ready = false;
    bool failed = false;
    bool quitting = false;
    bool quit_requested = false;
    bool window_shown = false;
    HWND battle_window = nullptr;
    WNDPROC original_window_proc = nullptr;
    std::optional<std::int32_t> requested_quit_code;
    bool window_close_end_requested = false;
    enum class QuitPhase { EndSession, DisposeEntry, Quit };
    QuitPhase quit_phase = QuitPhase::EndSession;
    std::string window_error;
    std::string last_progress;
    std::string last_record_reported;
    std::uint64_t last_session_reported = 0;

    using ScreenPoseAccess = screen_pose::ScreenPoseAccess;
    screen_pose::PoseReaders pose_readers;
    screen_pose::Counts pose_counts;
    bool in_pose_step = false;
    std::uint64_t pose_frames = 0;

    std::string PoseSummary() const {
        return "screen_pose_v1 pid=" + std::to_string(GetCurrentProcessId()) +
               " session=" + std::to_string(last_session_reported) +
               " frames=" + std::to_string(pose_frames) +
               " calls=" + std::to_string(pose_counts.calls) +
               " fallback=" + std::to_string(pose_counts.fallback) +
               " switched=" + std::to_string(pose_counts.switched) +
               " restored=" + std::to_string(pose_counts.restored) +
               " errors=" + std::to_string(pose_counts.errors);
    }

    void (*original_pose)(Object*, std::int64_t, const Method*) = nullptr;
    static void OnScreenPose(Object* obj, std::int64_t dt, const Method* method) {
        auto* s = active;
        if (GetCurrentThreadId() != s->unity_thread || !s->in_pose_step)
            return s->original_pose(obj, dt, method);
        ScreenPoseAccess access{s->pose_readers, s->runtime, obj, s->pose_counts};
        screen_pose::Mode mode(access, s->pose_counts);
        // Preserve the original animation update, event dispatch, followers
        // and baked muzzle processing. Never synthesize a frame or a hit.
        s->original_pose(obj, dt, method);
    }

    // Same clock domain as the framework's wallUs. No event I/O on the hot path.
    // Count only requested logic steps. Handoff, loading and teardown stay outside.
    struct ScreenTimings {
        using Clock = std::chrono::steady_clock;
        Clock::duration kernel{}, work{};
        Clock::time_point first{}, last{};
        std::uint64_t frames = 0;

        void Add(Clock::time_point start, Clock::time_point ran) noexcept {
            if (!frames) first = start;
            ++frames;
            last = Clock::now();
            kernel += ran - start;
            work += last - start;
        }

        std::string Summary(std::uint64_t session) const {
            const auto us = [](Clock::duration t) {
                return std::to_string(std::chrono::duration_cast<std::chrono::microseconds>(t).count());
            };
            return "screen_timings_v1 pid=" + std::to_string(GetCurrentProcessId()) +
                   " session=" + std::to_string(session) + " frames=" + std::to_string(frames) +
                   " kernel_us=" + us(kernel) + " work_us=" + us(work) + " span_us=" + us(last - first);
        }
    } timings;
    std::uint64_t last_diag_session = 0;

    Impl(HMODULE module, HMODULE engine_module, HANDLE output, const std::filesystem::path& data,
         const std::filesystem::path& configuration, const std::filesystem::path& records,
         const DevChannelOptions& options)
        : game(module), engine(engine_module), log(output), data_directory(data),
          configuration_path(configuration), records_directory(records), dev_options(options) {
        dev_channel.Configure(dev_options.enable_commands, dev_options.enable_diagnostics);
    }


    void LogProgress() {
        if (battle.State() != BattleStartupState::Running) paused_drag_state = nullptr;
        if (battle.SessionNumber() != last_session_reported) {
            PlayerLog(log, "battle_input_loaded session=" + std::to_string(battle.SessionNumber()) +
                " stage=" + battle.Configuration().stage_id + " snapshot_sha256=" + battle.Configuration().snapshot_sha256);
            timings = {};
            if (align_clock) StartClock();
            pose_readers.clips.Clear(runtime);
            pose_counts = {};
            pose_frames = 0;
            last_session_reported = battle.SessionNumber();
        }
        if (battle.LastRecordPath() != last_record_reported) {
            if (timings.frames && battle.LastRecordedSession() == last_session_reported)
                PlayerLog(log, timings.Summary(last_session_reported));
            if (align_clock && battle.LastRecordedSession() == last_session_reported) ResetClock();
            pose_readers.clips.Clear(runtime);
            if (pose_frames && battle.LastRecordedSession() == last_session_reported)
                PlayerLog(log, PoseSummary());
            last_record_reported = battle.LastRecordPath();
            PlayerLog(log, "session_record=" + last_record_reported);
        }
        const std::string progress = std::to_string(static_cast<int>(battle.State())) + ":" +
                                     std::string(battle.LastStep());
        if (progress != last_progress) {
            PlayerLog(log, "elapsed_ms=" + std::to_string(GetTickCount64() - startup_clock_ms) + " battle_state=" + progress);
            last_progress = progress;
            if (battle.State() == BattleStartupState::Failed) {
                PlayerLog(log, "battle_error=" + std::string(battle.LastError()));
            }
        }
        if (battle.State() == BattleStartupState::Failed && !quit_requested) {
            quit_requested = true;
            RequestQuit(2);
            return;
        }
        if (GetEnvironmentVariableW(L"ARKROGUE_QUIET", nullptr, 0)) return;
        if (window_shown && battle.State() == BattleStartupState::EnvironmentReady) {
            ShowWindow(battle_window, SW_HIDE);
            window_shown = false;
        }
        const bool battle_visible =
            battle.State() == BattleStartupState::Ready || battle.State() == BattleStartupState::Running;
        if (!window_shown && battle_window != nullptr && battle_visible) {
            ShowWindow(battle_window, SW_SHOWNOACTIVATE);
            window_shown = true;
        }
        if (!window_shown && battle_window == nullptr &&
                (battle_visible || battle.State() == BattleStartupState::Finished)) {
            EnumThreadWindows(GetCurrentThreadId(), &ShowBattleWindow,
                              reinterpret_cast<LPARAM>(this));
            if (!window_error.empty()) throw std::runtime_error(window_error);
        }
    }

    void RequestQuit(std::int32_t code) {
        if (requested_quit_code) return;
        requested_quit_code = code;
        quit_phase = QuitPhase::EndSession;
        PlayerLog(log, "stage=quit_requested exit_code=" + std::to_string(code));
    }

    void EndCurrentBattle() {
        if (battle.FailureConfirmationReady()) {
            battle.ConfirmFailure();
            return;
        }
        if (battle.RecordDecision() == "pending") battle.DecideRecord(false);
        battle.End();
    }

    void TickWindowClose() {
        if (!window_close_end_requested) return;
        const auto state = battle.State();
        if (state == BattleStartupState::EnvironmentReady || state == BattleStartupState::Failed) {
            window_close_end_requested = false;
        } else if (state == BattleStartupState::Ready || state == BattleStartupState::Running ||
                   state == BattleStartupState::Finished) {
            EndCurrentBattle();
        }
    }

    void TickQuit() {
        if (quit_phase == QuitPhase::EndSession) {
            battle.Tick();
            observation.Tick(battle, runtime, inspection, log);
            const auto state = battle.State();
            if (state == BattleStartupState::Ready || state == BattleStartupState::Running ||
                state == BattleStartupState::Finished) {
                EndCurrentBattle();
                LogProgress();
                return;
            }
            if (state != BattleStartupState::EnvironmentReady && state != BattleStartupState::Failed) {
                LogProgress();
                return;
            }
            if (align_clock) ResetClock();
            battle.Shutdown();
            quit_phase = QuitPhase::DisposeEntry;
            PlayerLog(log, "stage=host_battle_bindings_released_before_quit");
            return;
        }
        if (quit_phase == QuitPhase::DisposeEntry) {
            auto* manager_type = runtime.FindClass("Torappu.Lua", "LuaManager");
            auto* manager = runtime.CallStatic(manager_type, "get_instance");
            // 原版随后仍执行 LuaEnv.Dispose。提前完成入口清理并返回 Unity，
            // 避免入口委托与环境销毁处在同一原生调用栈。
            runtime.Call(manager, runtime.FindBoundMethod(native::MethodId::DisposeLuaEntry));
            auto* entry = runtime.FindClass("Torappu.Lua", "LuaEntry");
            for (auto name : {"Init", "Update", "Dispose"}) {
                if (runtime.GetStaticField<Object*>(entry, name) != nullptr) {
                    throw std::runtime_error("Original Lua entry callback survived its disposal: " + std::string(name));
                }
            }
            quit_phase = QuitPhase::Quit;
            PlayerLog(log, "stage=original_lua_entry_disposed_before_quit");
            return;
        }
        std::array<void*, 1> arguments{&*requested_quit_code};
        runtime.CallStatic("UnityEngine", "Application", "Quit", arguments,
                           "UnityEngine.CoreModule");
    }

    static LRESULT CALLBACK BattleWindowProc(HWND handle, UINT message, WPARAM wparam, LPARAM lparam) {
        auto* self = active;
        if (self == nullptr || self->original_window_proc == nullptr) return DefWindowProcW(handle, message, wparam, lparam);
        if (message == WM_CLOSE && self->quit_phase != QuitPhase::Quit && !self->quitting) {
            if (!self->configuration_path.empty()) {
                self->RequestQuit(0);
            } else if (!self->requested_quit_code && !self->window_close_end_requested) {
                self->window_close_end_requested = true;
                PlayerLog(self->log, "stage=window_close_end_session_requested");
            }
            return 0;
        }
        if constexpr (kEnableBattleInspectionUi) {
            if (self->battle.RecordDecision() != "pending" && !self->PausedDragActive() &&
                self->inspection_ui.Input(handle, message, wparam, lparam, self->inspection, self->can_pick_unit)) {
                return 0;
            }
        }
        const auto result = CallWindowProcW(self->original_window_proc, handle, message, wparam, lparam);
        if (message == WM_NCDESTROY) {
            self->battle_window = nullptr;
            self->original_window_proc = nullptr;
        }
        return result;
    }

    bool PlaceBattleWindow(HWND window) {
        MONITORINFO monitor{sizeof(MONITORINFO)};
        RECT bounds{};
        if (!GetMonitorInfoW(MonitorFromWindow(window, MONITOR_DEFAULTTONEAREST), &monitor) ||
            !GetWindowRect(window, &bounds)) {
            window_error = "Cannot read battle window bounds: " + std::to_string(GetLastError());
            return false;
        }
        const auto& work = monitor.rcWork;
        const auto width = (std::min)(bounds.right - bounds.left, work.right - work.left);
        const auto height = (std::min)(bounds.bottom - bounds.top, work.bottom - work.top);
        if (width <= 0 || height <= 0) {
            window_error = "Battle window has invalid dimensions";
            return false;
        }
        if (bounds.left < work.left || bounds.top < work.top ||
            bounds.right > work.right || bounds.bottom > work.bottom) {
            const auto left = work.left + (work.right - work.left - width) / 2;
            const auto top = work.top + (work.bottom - work.top - height) / 2;
            if (!SetWindowPos(window, nullptr, left, top, width, height,
                              SWP_NOACTIVATE | SWP_NOZORDER)) {
                window_error = "Cannot place battle window in work area: " + std::to_string(GetLastError());
                return false;
            }
        }
        PlayerLog(log, "window_dpi=" + std::to_string(GetDpiForWindow(window)));
        return true;
    }

    static BOOL CALLBACK ShowBattleWindow(HWND window, LPARAM parameter) {
        auto* self = reinterpret_cast<Impl*>(parameter);
        DWORD process = 0;
        GetWindowThreadProcessId(window, &process);
        wchar_t name[64];
        if (process == GetCurrentProcessId() && GetClassNameW(window, name, 64) != 0 &&
            lstrcmpW(name, L"UnityWndClass") == 0) {
            if (!self->PlaceBattleWindow(window)) return FALSE;
            SetLastError(0);
            const auto previous = SetWindowLongPtrW(window, GWLP_WNDPROC,
                reinterpret_cast<LONG_PTR>(&BattleWindowProc));
            if (previous == 0) {
                self->window_error = "Cannot bind battle window close: " + std::to_string(GetLastError());
                return FALSE;
            }
            self->battle_window = window;
            self->original_window_proc = reinterpret_cast<WNDPROC>(previous);
            SetWindowTextW(window, L"ArkRogue — 战斗");
            ShowWindow(window, SW_SHOWNOACTIVATE);
            self->window_shown = true;
            PlayerLog(self->log, "stage=battle_window_visible");
        }
        return TRUE;
    }

    void RequireRuntimeReady() const {
        if (GetCurrentThreadId() != unity_thread || !runtime_ready) {
            PlayerLog(log, "startup_error=Player native bindings require completed startup on the Unity thread");
            ExitProcess(2);
        }
    }

    void Begin(Object* bootstrap) {
        RequireRuntimeReady();
        started = true;
        if (dev_options.enable_diagnostics) {
            diagnostics.ActivateOnUnityThread(runtime);
            PlayerLog(log, "stage=diagnostics_activated");
        }

        auto* application = runtime.FindClass("UnityEngine", "Application", "UnityEngine.CoreModule");
        if (runtime.ReadString(runtime.CallStatic(application, "get_productName")) != "ArkRogue") {
            throw std::runtime_error("Unity PlayerPrefs does not have the independent ArkRogue identity");
        }
        for (auto& preference : keyboard_preferences) LoadKeyboardPreference(runtime, log, preference);
        preference_wrapper = runtime.FindClass("Torappu", "PlayerPrefsWrapper", "Torappu.Common");
        local_preference_id = runtime.Root(runtime.NewString("arkrogue-local"));
        preference_thread = GetCurrentThreadId();

        // 独立空场景只含本项目驱动。保留该对象跨场，不加载原版启动页。
        Object* go = runtime.Call(bootstrap, "get_gameObject");
        std::array<void*, 1> name{runtime.NewString("ArkRoguePlayer.BattleSession")};
        runtime.Call(go, "set_name", name);
        driver = runtime.Root(bootstrap);
        std::array<void*, 1> persistent{go};
        runtime.CallStatic("UnityEngine", "Object", "DontDestroyOnLoad", persistent,
                           "UnityEngine.CoreModule");

        // 组件由 Unity 调度，每次调用都在原版主线程；不从工作线程创建战斗。
        const auto data_utf8 = data_directory.u8string();
        battle.Begin(runtime, {reinterpret_cast<const char*>(data_utf8.data()), data_utf8.size()},
                     configuration_path, records_directory);
        if (!configuration_path.empty()) PlayerLog(log, "battle_input_sha256=" + FileSha256(configuration_path));
        LogProgress();
    }

    void Shutdown() {
        quitting = true;
        if (runtime_ready) {
            if (align_clock) ResetClock();
            battle.Shutdown();
            if (driver != 0) {
                runtime.Unroot(driver);
                driver = 0;
            }
            if (local_preference_id != 0) {
                runtime.Unroot(local_preference_id);
                local_preference_id = 0;
            }
            PlayerLog(log, "stage=managed_session_released");
        }
    }

    static void OnSplashStart(Object* object, const Method*) {
        auto* self = active;
        if (self == nullptr || self->started || self->failed || self->quitting) return;
        try {
            self->Begin(object);
        } catch (const std::exception& error) {
            self->failed = true;
            PlayerLog(self->log, "startup_error=" + std::string(error.what()));
            std::int32_t code = 2;
            std::array<void*, 1> arguments{&code};
            self->runtime.CallStatic("UnityEngine", "Application", "Quit", arguments,
                                     "UnityEngine.CoreModule");
        }
    }

    static void OnGlobalAwake(Object* object, const Method*) {
        auto* self = active;
        if (self == nullptr) return;
        try {
            // 保留原版公共实例身份；账号、更新器与反作弊初始化不属于离线战斗。
            self->RequireRuntimeReady();
            auto* type = self->runtime.GetObjectClass(object);
            auto* existing = self->runtime.GetStaticField<Object*>(type, "s_instance");
            if (existing != nullptr && existing != object) {
                // 原版场景也含此组件；保持本项目公共实例，按原版规则移除重复根。
                auto* transform = self->runtime.Call(object, "get_transform");
                auto* root = self->runtime.Call(transform, "get_root");
                auto* duplicate = self->runtime.Call(root, "get_gameObject");
                std::array<void*, 1> target{duplicate};
                self->runtime.CallStatic("UnityEngine", "Object", "DestroyImmediate", target,
                                         "UnityEngine.CoreModule");
                PlayerLog(self->log, "stage=duplicate_global_instance_removed");
                return;
            }
            self->runtime.SetStaticField(type, "s_instance", object);
            PlayerLog(self->log, "stage=global_instance_registered");
        } catch (const std::exception& error) {
            self->failed = true;
            PlayerLog(self->log, "global_init_error=" + std::string(error.what()));
        }
    }

    static void OnGlobalUpdate(Object* object, const Method* method) {
        auto* self = active;
        if (self == nullptr || self->failed || self->quitting) return;
        // 清理与空闲期间仍由原版推进 Lua、时间和协程。
        if (self->battle.EnvironmentReady()) self->original_global_update(object, method);
    }

    bool InspectionActive() const {
        return battle.State() == BattleStartupState::Ready ||
               battle.State() == BattleStartupState::Running;
    }

    bool InspectionRetained() const {
        return InspectionActive() || battle.State() == BattleStartupState::PreparingInput ||
               battle.State() == BattleStartupState::LoadingBattleScene ||
               battle.State() == BattleStartupState::CreatingBattle;
    }

    void ResetInspection() {
        inspection_ui.Reset(runtime);
        inspection.Reset();
        inspection_error.clear();
        unit_inspection_error.clear();
        baseline_error_logged = false;
        input_baselines_captured = false;
        sample_error_logged = false;
        can_pick_unit = false;
        last_inspection = 0;
    }

    void SyncInspectionSession() {
        if (inspection.Session() != battle.SessionNumber()) {
            ResetInspection();
            inspection.Reset(battle.SessionNumber());
        }
    }

    void ReportInspectionFailure(const std::exception& error) {
        if (!inspection_error.empty()) return;
        inspection_error = error.what();
        PlayerLog(log, "battle_inspection_error=" + inspection_error);
    }

    void UpdateUnitPickAvailability() {
        can_pick_unit = false;
        if (!inspection_ui.InspectingUnits() || !unit_inspection_error.empty() ||
            battle.State() != BattleStartupState::Running) return;
        try {
            auto* ui = runtime.GetStaticField<Object*>(runtime.FindClass("Torappu.Battle.UI", "UIController"), "s_instance");
            auto* states = runtime.FindClass("Torappu.Battle.UI", "UIStateEnum");
            const auto state = ui ? *static_cast<const std::int32_t*>(runtime.Unbox(runtime.Call(ui, "get_currentState"))) : -1;
            // 暂停不改变 PLAYING 界面状态；只读点选不解除暂停，也不打开原版干员菜单。
            can_pick_unit = state == runtime.GetStaticField<std::int32_t>(states, "PLAYING");
        } catch (const std::exception& error) {
            ReportUnitInspectionFailure(error);
        }
    }

    void TickInspection() {
        if (battle.State() == BattleStartupState::PreparingInput) {
            SyncInspectionSession();
            if (!input_baselines_captured && battle.InspectionInput()) {
                input_baselines_captured = true;
                try {
                    inspection.CaptureInputBaselines(runtime, battle.InspectionInput(), battle.InspectionOriginalLevel());
                } catch (const std::exception& error) {
                    baseline_error_logged = true;
                    PlayerLog(log, "unit_baseline_error=" + std::string(error.what()));
                }
            }
            return;
        }
        if (battle.State() == BattleStartupState::LoadingBattleScene ||
            battle.State() == BattleStartupState::CreatingBattle) return;
        if (!InspectionActive()) {
            if (inspection.Session()) ResetInspection();
            return;
        }
        SyncInspectionSession();
        UpdateUnitPickAvailability();
        const auto refresh_ms = inspection_ui.InspectingUnits() ? 75 : 250;
        if ((battle.State() != BattleStartupState::Running && battle.State() != BattleStartupState::Ready) ||
            !battle_window ||
            GetTickCount64() - last_inspection < static_cast<ULONGLONG>(refresh_ms)) return;
        last_inspection = GetTickCount64();
        try {
            auto* controller = CurrentBattleController();
            if (controller && !sample_error_logged) {
                try {
                    inspection.SampleEnemies(runtime, controller);
                } catch (const std::exception& error) {
                    sample_error_logged = true;
                    PlayerLog(log, "unit_trace_error=" + std::string(error.what()));
                }
            }
            if constexpr (!kEnableBattleInspectionUi) return;
            const auto was_open = inspection_ui.Opened();
            const auto was_units = inspection_ui.InspectingUnits();
            const auto open = inspection_ui.Open(runtime, battle);
            if (was_open != open || was_units != inspection_ui.InspectingUnits()) inspection.ClearSelection();
            if (!inspection_ui.InspectingUnits()) can_pick_unit = false;
            if (open) {
                if (controller && inspection_ui.InspectingUnits()) TickUnitInspection(controller);
                else if (!inspection_error.empty()) {
                    inspection_ui.Show(runtime, battle, "波次数据不可用");
                } else if (controller) {
                    inspection_ui.Show(runtime, battle, inspection.Waves(runtime, controller));
                }
            }
        } catch (const std::exception& error) {
            ReportInspectionFailure(error);
        }
    }

    void ReportUnitInspectionFailure(const std::exception& error) {
        if (!unit_inspection_error.empty()) return;
        unit_inspection_error = error.what();
        can_pick_unit = false;
        PlayerLog(log, "unit_inspection_error=" + unit_inspection_error);
    }

    void TickUnitInspection(Object* controller) {
        if (!unit_inspection_error.empty()) {
            inspection_ui.Show(runtime, battle, "单位数据不可用");
            return;
        }
        try {
            inspection.ReadTargets(runtime, controller);
            if (auto selection = inspection_ui.TakeSelection(); selection && can_pick_unit) {
                inspection.Select((*selection)[0], (*selection)[1]);
                inspection_ui.RevealSelection(runtime, inspection.HasSelection());
            }
            const auto view = inspection.Unit(runtime, controller);
            if (!inspection.HasSelection()) inspection_ui.RevealSelection(runtime, false);
            inspection_ui.Show(runtime, battle, view);
        } catch (const std::exception& error) {
            ReportUnitInspectionFailure(error);
        }
    }

    static void OnCheckpointMove(Object* cursor, const Method* method) {
        auto* self = active;
        std::optional<int> previous;
        if (self->InspectionActive() && self->unit_inspection_error.empty()) {
            try {
                auto* enemy = self->runtime.GetField<Object*>(cursor, "m_obj");
                if (self->runtime.IsInstance(enemy, self->runtime.FindClass("Torappu.Battle", "Enemy"))) {
                    previous = self->runtime.GetField<int>(cursor, "m_cursor");
                }
            } catch (const std::exception& error) {
                self->ReportUnitInspectionFailure(error);
            }
        }
        self->original_checkpoint_move(cursor, method);
        if (!previous || !self->InspectionActive()) return;
        try {
            self->SyncInspectionSession();
            self->inspection.CheckpointAdvanced(self->runtime, cursor, *previous);
        } catch (const std::exception& error) {
            self->ReportUnitInspectionFailure(error);
        }
    }

    std::optional<BattleInspection::AttributeValues> CaptureBaseline(Object* data, bool enemy) {
        if (!data || !inspection.Session() || inspection.Session() != battle.SessionNumber()) return std::nullopt;
        try {
            return inspection.BaselineFor(runtime, data, enemy);
        } catch (const std::exception& error) {
            baseline_error_logged = true;
            PlayerLog(log, "unit_baseline_error=" + std::string(error.what()));
            return std::nullopt;
        }
    }

    void ObserveBaseline(Object* unit, const std::optional<BattleInspection::AttributeValues>& values) {
        if (!unit || !values) return;
        try {
            inspection.RememberBaseline(runtime, unit, *values);
        } catch (const std::exception& error) {
            if (!baseline_error_logged) PlayerLog(log, "unit_baseline_error=" + std::string(error.what()));
            baseline_error_logged = true;
        }
    }

    static void OnPreprocessCharacter(Object* mode, Object* data, Object* character, const Method* method) {
        auto* self = active;
        self->ObserveBaseline(character, self->CaptureBaseline(data, false));
        self->original_preprocess_character(mode, data, character, method);
    }

    static void OnAssignEnemySkillBlackboard(Object* relic, native::RelicInOut* input, const Method* method) {
        auto* self = active;
        // 由原版 Unity 主线程在选择器命中后传入本场的未装箱结构。
        // 固定版 87830 遍历 skills，空引用与长度为零的数组都没有可赋值的技能。
        if (input && input->enemy_data &&
                !self->runtime.GetField<Object*>(input->enemy_data, "skills") &&
                !self->runtime.GetStaticField<Object*>(self->runtime.GetObjectClass(relic), "__Hotfix0_DoPreProcess")) {
            return;
        }
        self->original_assign_enemy_skill_blackboard(relic, input, method);
    }

    static void OnStormInit(Object* manager, Object* system, const Method* method) {
        auto* self = active;
        if (self->storm_init_active) {
            self->original_storm_init(manager, system, method);
            return;
        }
        const auto assigned = self->battle.PopulateOpeningWind(system);
        auto* storm = assigned ? self->runtime.GetObjectClass(manager) : nullptr;
        auto* original_fix = storm ? self->runtime.GetStaticField<Object*>(storm, "__Hotfix0_Init") : nullptr;
        self->storm_init_active = true;
        // 原版入口继续分派到官方 Lua 修复；其内部回调仍走同一原生入口。
        // Assign 是幂等输入写入，不持有对象，也不改变官方补丁的安装与释放。
        self->original_storm_init(manager, system, method);
        self->storm_init_active = false;
        if (assigned) {
            auto* current_fix = self->runtime.GetStaticField<Object*>(storm, "__Hotfix0_Init");
            const auto& configuration = self->battle.Configuration();
            const auto& wind = configuration.topic_entry.wind_direction;
            PlayerLog(self->log, "storm_opening_input direction=" + wind +
                " actual=" + std::to_string(self->runtime.GetField<std::int32_t>(manager, "m_stormDirection")) +
                " official_hotfix_before=" + (original_fix ? "1" : "0") +
                " official_hotfix_after=" + (current_fix ? "1" : "0") +
                " official_hotfix_preserved=" + (original_fix == current_fix ? "1" : "0"));
        }
    }

    static void OnEnemyDisappear(Object* enemy, bool disappeared, const Method* method) {
        auto* self = active;
        self->original_enemy_disappear(enemy, disappeared, method);
        if (!disappeared || !self->InspectionActive() || self->sample_error_logged) return;
        try {
            self->inspection.EnemyDisappeared(self->runtime, enemy);
        } catch (const std::exception& error) {
            self->sample_error_logged = true;
            PlayerLog(self->log, "unit_trace_error=" + std::string(error.what()));
        }
    }

    static void OnEnemyReachedExit(Object* controller, Object* enemy, Object* tile, const Method* method) {
        auto* self = active;
        const bool observe = GetCurrentThreadId() == self->unity_thread && enemy;
        if (observe) {
            self->battle.ObserveExperimentEnemy(enemy, "enemy_exit");
            self->battle.ObserveScoutExit(controller, enemy, true);
        }
        self->original_enemy_reached_exit(controller, enemy, tile, method);
        if (observe) self->battle.ObserveScoutExit(controller, nullptr, false);
    }

    static void OnEnemyRecycled(Object* controller, Object* enemy, const Method* method) {
        auto* self = active;
        if (GetCurrentThreadId() == self->unity_thread && enemy)
            self->battle.ObserveExperimentEnemy(enemy, "enemy_recycled");
        self->original_enemy_recycled(controller, enemy, method);
    }

    static bool OnApplyModifier(Object* entity, void* modifier, bool force, const Method* method) {
        experiment::ModifierScope scope(entity, modifier);
        return active->original_apply_modifier(entity, modifier, force, method);
    }

    static bool OnExecuteSpell(Object* ability, Object* owner, const Method* method) {
        experiment::AbilityScope scope(experiment::AbilityScope::Origin::Spell, ability, owner);
        return active->original_execute_spell(ability, owner, method);
    }

    static void OnHitTarget(Object* projectile, Object* target, const Method* method) {
        experiment::AbilityScope scope(experiment::AbilityScope::Origin::Projectile, projectile, target);
        active->original_hit_target(projectile, target, method);
    }

    // Win64 passes Torappu.FP as one eight-byte integer. Read actual HP after
    // the original setter; the requested value can be clamped or ignored.
    static void OnSetHp(Object* entity, std::int64_t requested, const Method* method) {
        auto* self = active;
        std::optional<std::int64_t> before;
        if (GetCurrentThreadId() == self->unity_thread && entity)
            before = self->battle.ExperimentHpBefore(entity);
        self->original_set_hp(entity, requested, method);
        if (before) self->battle.ObserveExperimentHp(entity, *before, requested);
    }

    static void OnEnemyExit(Object* enemy, const Method* method) {
        auto* self = active;
        if (self->InspectionActive() && self->unit_inspection_error.empty()) {
            try {
                self->inspection.EnemyReachedExit(self->runtime, enemy);
            } catch (const std::exception& error) {
                self->ReportUnitInspectionFailure(error);
            }
        }
        self->original_enemy_exit(enemy, method);
    }

    static void OnEnemyBorn(Object* enemy, const Method* method) {
        auto* self = active;
        self->original_enemy_born(enemy, method);
        self->battle.ObserveExperimentEnemy(enemy, "enemy_born");
        if (!self->InspectionActive()) return;
        self->observation.EnemyBorn(self->battle.SessionNumber(), self->runtime, enemy);
        if (self->sample_error_logged) return;
        try {
            self->inspection.EnemyBorn(self->runtime, enemy);
        } catch (const std::exception& error) {
            self->sample_error_logged = true;
            PlayerLog(self->log, "unit_trace_error=" + std::string(error.what()));
        }
    }

    void ObserveEnemy(Object* enemy) {
        if (enemy && GetCurrentThreadId() == unity_thread) battle.ObserveScoutSpawn(enemy);
        if (!InspectionActive() || !inspection_error.empty()) return;
        try {
            SyncInspectionSession();
            inspection.EnemySpawned(runtime, enemy);
        } catch (const std::exception& error) {
            ReportInspectionFailure(error);
        }
    }

    static bool OnQueueAdvance(Object* queue, const Method* method) {
        auto* self = active;
        const bool yielded = self->original_queue_advance(queue, method);
        if (self->InspectionActive() && self->inspection_error.empty()) {
            try {
                self->SyncInspectionSession();
                self->inspection.QueueAdvanced(self->runtime, queue, yielded);
            } catch (const std::exception& error) {
                self->ReportInspectionFailure(error);
            }
        }
        return yielded;
    }

    static bool OnQueueWait(Object* wait, const Method* method) {
        auto* self = active;
        const bool yielded = self->original_queue_wait(wait, method);
        if (self->InspectionActive() && self->inspection_error.empty()) {
            try {
                self->inspection.QueueWaitTick(self->runtime, wait, yielded);
            } catch (const std::exception& error) {
                self->ReportInspectionFailure(error);
            }
        }
        return yielded;
    }

    static void OnWaveStart(Object* controller, Object* wave, const Method* method) {
        auto* self = active;
        self->original_wave_start(controller, wave, method);
        if (!self->InspectionActive()) return;
        try {
            self->SyncInspectionSession();
            if (auto index = self->inspection.WaveStarted(self->runtime, controller, wave)) {
                self->battle.ObserveExperimentWave(*index);
                self->observation.WaveStarted(self->battle.SessionNumber(), self->runtime, *index);
            }
        } catch (const std::exception& error) {
            self->ReportInspectionFailure(error);
        }
    }

    static Object* OnSpawnByIndex(Object* controller, Object* data, Object* handbook,
                                  const void* snapshot, int route, const void* options,
                                  bool extra, const Method* method) {
        auto* self = active;
        const auto baseline = self->CaptureBaseline(data, true);
        auto* enemy = self->original_spawn_by_index(controller, data, handbook, snapshot,
                                                   route, options, extra, method);
        self->ObserveBaseline(enemy, baseline);
        self->ObserveEnemy(enemy);
        return enemy;
    }

    static Object* OnSpawnByRoute(Object* controller, Object* data, Object* handbook,
                                  const void* snapshot, Object* route, const void* options,
                                  const Method* method) {
        auto* self = active;
        const auto baseline = self->CaptureBaseline(data, true);
        auto* enemy = self->original_spawn_by_route(controller, data, handbook, snapshot,
                                                   route, options, method);
        self->ObserveBaseline(enemy, baseline);
        self->ObserveEnemy(enemy);
        return enemy;
    }

    std::uint64_t last_finish_handoff = 0;

    void TickChannels() {
        const auto poll = [this]() {
            if (dev_channel.Enabled()) dev_channel.Tick(battle, runtime, diagnostics, log);
            if (control.Tick(battle, log)) {
                RequestQuit(0);
                return false;
            }
            return dev_channel.Holding(battle);
        };
        // Only a held scripted battle can wait for another command. Service
        // both pipes so a status/end request never queues behind the whole
        // dev-command poll. Always return to Unity if the client goes away.
        if (!poll()) {
            // A completed scripted session can hand off the terminal receipt and End.
            // Do not wait through loading, cleanup, quit or a new session.
            if (step_timer && !requested_quit_code && battle.State()==BattleStartupState::Finished &&
                !battle.Configuration().axis && battle.LastRecordedSession()==battle.SessionNumber() &&
                last_finish_handoff != battle.SessionNumber()) {
                last_finish_handoff = battle.SessionNumber();
                const auto stop=std::chrono::steady_clock::now()+std::chrono::milliseconds(8);
                while (!requested_quit_code && battle.State()==BattleStartupState::Finished &&
                       std::chrono::steady_clock::now()<stop) {
                    WaitForStepRequest();
                    if (poll()) break;
                }
            }
            return;
        }
        // A queued action and its witness still require separate Unity updates.
        // Spend less of the held interval waiting for each pipe turnaround.
        if (step_timer) {
            const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(20);
            for (int i = 0; i < 80 && std::chrono::steady_clock::now() < deadline; ++i) {
                WaitForStepRequest();
                if (!poll()) break;
            }
            return;
        }
        const auto deadline = GetTickCount64() + 20;
        for (int i = 0; i < 20 && GetTickCount64() < deadline; ++i) {
            Sleep(1);
            if (!poll()) break;
        }
    }

    static void OnSplashUpdate(Object* object, const Method*) {
        auto* self = active;
        if (self == nullptr || !self->started || self->failed || self->quitting || self->driver == 0) return;
        try {
            if (object != self->runtime.GetRoot(self->driver)) return;
            if (self->requested_quit_code) {
                self->ResetInspection();
                self->TickQuit();
                return;
            }
            if (!self->InspectionRetained() && self->inspection.Session()) self->ResetInspection();
            self->battle.Tick();
            self->TickWindowClose();
            self->LogProgress();
            if (self->dev_options.enable_diagnostics) {
                const auto cur_session = self->battle.SessionNumber();
                if (cur_session != self->last_diag_session) {
                    self->diagnostics.OnSessionChanged(cur_session);
                    self->last_diag_session = cur_session;
                }
                std::optional<std::uint32_t> cur_frame;
                if (self->battle.ObservedController() != nullptr) {
                    cur_frame = BattleInspection::FrameNumber(self->runtime);
                }
                self->diagnostics.SetCurrentContext(cur_session, cur_frame);
            }
            self->observation.Tick(self->battle, self->runtime, self->inspection, self->log);
            self->TickInspection();
            self->TickChannels();
#if defined(ARKROGUE_PLAYER_VERIFY_OPERATIONS)
            if (auto code = self->verification.Tick(self->runtime, self->battle, self->log, self->configuration_path)) {
                self->RequestQuit(*code);
            }
#endif
        } catch (const std::exception& error) {
            PlayerLog(self->log, "battle_tick_error=" + std::string(error.what()));
            if (self->requested_quit_code) {
                self->quitting = true;
                std::int32_t code = 2;
                std::array<void*, 1> arguments{&code};
                self->runtime.CallStatic("UnityEngine", "Application", "Quit", arguments,
                                         "UnityEngine.CoreModule");
            } else {
                self->RequestQuit(2);
            }
        }
    }

    static void OnApplicationQuit(const Method* method) {
        auto* self = active;
        if (self == nullptr) return;
        try {
            self->Shutdown();
        } catch (const std::exception& error) {
            PlayerLog(self->log, "shutdown_error=" + std::string(error.what()));
        }
        self->original_quit(method);
    }

    static Object* OnReadPreference(Object* key, const Method* method) {
        auto* self = active;
        if (key != nullptr && GetCurrentThreadId() == self->preference_thread) {
            const auto name = self->runtime.ReadString(key);
            for (const auto& preference : self->keyboard_preferences) {
                if (name == preference.name) return self->runtime.NewString(preference.value);
            }
        }
        return self->original_read_preference(key, method);
    }

    static std::int32_t OnReadUserInt(Object* key, std::int32_t fallback, const Method* method) {
        auto* self = active;
        if (GetCurrentThreadId() != self->preference_thread || self->local_preference_id == 0) {
            return self->original_read_user_int(key, fallback, method);
        }
        try {
            std::array<void*, 3> args{self->runtime.GetRoot(self->local_preference_id), key, &fallback};
            auto* result = self->runtime.CallStatic(self->preference_wrapper, "GetUserInt", args);
            return *static_cast<const std::int32_t*>(self->runtime.Unbox(result));
        } catch (const std::exception& error) {
            PlayerLog(self->log, "local_preference_read_error=" + std::string(error.what()));
            return fallback;
        }
    }

    static void OnWriteUserInt(Object* key, std::int32_t value, const Method* method) {
        auto* self = active;
        if (GetCurrentThreadId() != self->preference_thread || self->local_preference_id == 0) {
            self->original_write_user_int(key, value, method);
            return;
        }
        try {
            std::array<void*, 3> args{self->runtime.GetRoot(self->local_preference_id), key, &value};
            self->runtime.CallStatic(self->preference_wrapper, "SetUserInt", args);
        } catch (const std::exception& error) {
            PlayerLog(self->log, "local_preference_write_error=" + std::string(error.what()));
        }
    }

    Object* CurrentBattleController() {
        auto* type = runtime.FindClass("Torappu.Battle", "BattleController");
        return runtime.GetStaticField<Object*>(type, "s_instance");
    }

    bool ReadBoolean(Object* object, std::string_view method) {
        return *static_cast<const bool*>(runtime.Unbox(runtime.Call(object, method)));
    }

    bool PausedDragActive() const {
        return paused_drag_state != nullptr &&
            paused_drag_session == battle.SessionNumber() &&
            battle.State() == BattleStartupState::Running;
    }

#if defined(ARKROGUE_PLAYER_VERIFY_AXIS_TIMING)
    struct AxisTimingSample {
        std::uint64_t session;
        std::uint32_t frame;
        bool playing;
        bool paused;
        std::optional<std::int32_t> pending;
    };
    std::uint64_t axis_timing_session = 0;
    unsigned axis_timing_samples = 0;

    std::optional<AxisTimingSample> ReadAxisTiming(Object* controller) noexcept {
        try {
            if (!controller || controller != CurrentBattleController() || battle.AxisOwnsBattleInputs()) {
                return std::nullopt;
            }
            std::optional<std::int32_t> pending;
            if (auto* queue = runtime.GetField<Object*>(controller, "m_playerOpQueue")) {
                if (auto* entries = runtime.GetField<Object*>(queue, "m_queue")) {
                    pending = *static_cast<const std::int32_t*>(runtime.Unbox(runtime.Call(entries, "get_Count")));
                }
            }
            return AxisTimingSample{battle.SessionNumber(), BattleInspection::FrameNumber(runtime),
                ReadBoolean(controller, "get_isPlaying"), ReadBoolean(controller, "get_isPaused"), pending};
        } catch (...) {
            return std::nullopt;
        }
    }

    void LogAxisTiming(std::string_view phase, const std::optional<AxisTimingSample>& before,
                       const std::optional<AxisTimingSample>& after,
                       bool blocked = false) noexcept {
        if (!before && !after) return;
        try {
            const auto session = after ? after->session : before->session;
            if (session != axis_timing_session) {
                axis_timing_session = session;
                axis_timing_samples = 0;
            }
            const bool changed = !before || !after || before->session != after->session ||
                before->playing != after->playing || before->paused != after->paused ||
                before->pending != after->pending || after->frame < before->frame ||
                after->frame - before->frame > 1;
            if (phase == "fixed_update" && !changed && axis_timing_samples >= 64) return;
            if (phase == "fixed_update" && axis_timing_samples < 64 &&
                    ((before && before->playing) || (after && after->playing))) ++axis_timing_samples;
            if (phase == "fixed_update" && !changed &&
                    !(before && before->playing) && !(after && after->playing)) return;

            const auto frame = [](const std::optional<AxisTimingSample>& sample) {
                return sample ? std::to_string(sample->frame) : std::string("unknown");
            };
            const auto pending = [](const std::optional<AxisTimingSample>& sample) {
                return sample && sample->pending ? std::to_string(*sample->pending) : std::string("unknown");
            };
            const auto flag = [](const std::optional<AxisTimingSample>& sample,
                                 bool AxisTimingSample::* member) -> const char* {
                return sample ? ((*sample).*member ? "1" : "0") : "unknown";
            };
            // These are callback boundary samples, not logical tick/consumption receipts.
            PlayerLog(log, "axis_timing_reference phase=" + std::string(phase) +
                " session=" + std::to_string(session) + " frame_before=" + frame(before) +
                " frame_after=" + frame(after) + " queue_before=" + pending(before) +
                " queue_after=" + pending(after) + " playing_before=" + flag(before, &AxisTimingSample::playing) +
                " playing_after=" + flag(after, &AxisTimingSample::playing) +
                " paused_before=" + flag(before, &AxisTimingSample::paused) +
                " paused_after=" + flag(after, &AxisTimingSample::paused) + " blocked=" + (blocked ? "1" : "0"));
        } catch (...) {
            // An unavailable sample does not change the original input/control path.
        }
    }
#endif

    static void OnBeginDrag(Object* state, Object* card, const Method* method) {
        auto* self = active;
        if (self->battle.State() != BattleStartupState::Running) {
            self->original_begin_drag(state, card, method);
            return;
        }
        auto* controller = self->CurrentBattleController();
        if (controller == nullptr || !self->ReadBoolean(controller, "get_isPaused") ||
            self->ReadBoolean(state, "get_isActiveNode")) {
            self->original_begin_drag(state, card, method);
            return;
        }
        // 固定输入启用了确定性队列。只在原版检查这次暂停部署时使用即时路径。
        ImmediateDeployment immediate(self->runtime, self->runtime.GetField<Object*>(controller, "m_playerOpQueue"));
        self->original_begin_drag(state, card, method);
        if (!immediate.Blocked() && self->ReadBoolean(state, "get_isActiveNode")) {
            // 原版临时暂停对象在开始拖动后释放。拖动节点继续持有卡片，直到选朝向或取消。
            self->paused_drag_state = state;
            self->paused_drag_session = self->battle.SessionNumber();
        }
    }

    static void OnDirectionSelected(Object* state, bool selected, std::int32_t direction, const Method* method) {
        auto* self = active;
        if (selected && self->PausedDragActive() && self->paused_drag_state == state) {
            auto* controller = self->CurrentBattleController();
#if defined(ARKROGUE_PLAYER_VERIFY_AXIS_TIMING)
            const auto before = self->ReadAxisTiming(controller);
#endif
            bool blocked;
            {
                ImmediateDeployment immediate(self->runtime, self->runtime.GetField<Object*>(controller, "m_playerOpQueue"));
                blocked = immediate.Blocked();
                // 按原版路径取消，避免部署越过已经排队的操作。
                self->original_direction_selected(state, !blocked, direction, method);
            }
#if defined(ARKROGUE_PLAYER_VERIFY_AXIS_TIMING)
            self->LogAxisTiming("paused_ui_direction", before, self->ReadAxisTiming(controller), blocked);
#endif
            return;
        }
        self->original_direction_selected(state, selected, direction, method);
    }

    static void OnExitDrag(Object* state, std::int32_t next_state, const Method* method) {
        auto* self = active;
        self->original_exit_drag(state, next_state, method);
        if (self->paused_drag_state == state) self->paused_drag_state = nullptr;
    }

    static bool OnSpawnInternal(Object* controller, std::uint32_t uid, std::int32_t direction,
                                Object* tile, bool strict, bool manually, std::int32_t side, const Method* method) {
        auto* self = active;
        std::optional<std::uint32_t> consumed;
        if (self->battle.AxisOwnsBattleInputs()) {
            try { consumed = BattleInspection::FrameNumber(self->runtime); }
            catch (...) {}
        }
        const bool spawned = self->original_spawn_internal(controller, uid, direction, tile, strict, manually, side, method);
        if (consumed) self->battle.RecordAxisSpawn(controller, uid, direction, spawned, *consumed);
        return spawned;
    }

    static bool OnSpawnFromSignature(Object* controller, const native::BattleCardSignature* signature,
                                     std::int32_t direction, Object* tile, bool strict, bool manually,
                                     const Method* method) {
        auto* self = active;
        std::optional<std::uint32_t> consumed;
        const auto uid = signature->unique_id;
        if (self->battle.AxisOwnsBattleInputs()) {
            try { consumed = BattleInspection::FrameNumber(self->runtime); }
            catch (...) {}
        }
        const bool spawned = self->original_spawn_from_signature(controller, signature, direction, tile, strict, manually, method);
        if (consumed) self->battle.RecordAxisSpawn(controller, uid, direction, spawned, *consumed);
        return spawned;
    }

    static Object* OnScreenSweep(const Method* method) {
        auto* self = active;
        if (GetCurrentThreadId() != self->unity_thread)
            return self->original_sweep(method);
        return self->battle.ScreenSweep(self->original_sweep, method);
    }

    void WaitForStepRequest() const {
        // Local, bounded sleep. Do not change the system timer resolution
        // or busy-spin while a policy is evaluating in another process.
        if (step_timer) {
            LARGE_INTEGER due{};
            due.QuadPart = -2500;  // 250 microseconds
            if (SetWaitableTimer(step_timer, &due, 0, nullptr, nullptr, FALSE)) {
                if (!dev_channel.WaitForInput(step_timer)) WaitForSingleObject(step_timer, 2);
                return;
            }
        }
        Sleep(1);
    }

    void HandoffStep() {
        // Serve the completed state on the same Unity thread after the
        // original update, observation, guards and pause. Scene changes and
        // control commands stay in OnSplashUpdate. A slow client simply
        // resumes via that normal path.
        try {
            dev_channel.Tick(battle, runtime, diagnostics, log);
            const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(8);
            while (dev_channel.Holding(battle) && std::chrono::steady_clock::now() < deadline) {
                WaitForStepRequest();
                dev_channel.Tick(battle, runtime, diagnostics, log);
            }
        } catch (const std::exception& error) {
            PlayerLog(log, "step_handoff_error=" + std::string(error.what()));
            RequestQuit(2);
        }
    }

    UpdateCallback original_start_game = nullptr;
    using StoryCheck = bool (*)(Object*, Object*, bool, const Method*);
    StoryCheck original_story_check = nullptr;

    static bool OnClientStory(Object* db, Object* key, bool trigger, const Method* method) {
        auto* self = active;
        if (GetCurrentThreadId() == self->unity_thread &&
            self->battle.State() == BattleStartupState::Running &&
            (self->active_clock || self->battle.ClientClock()) &&
            self->battle.Configuration().standard_group) return false;
        return self->original_story_check(db, key, trigger, method);
    }

    static void OnClientStart(Object* controller, const Method* method) {
        auto* self = active;
        self->original_start_game(controller, method);
        // The original start schedules Unity coroutines. Holding just the
        // controller's FixedUpdate until the first pipe request lets them run.
        try {
            auto& rt = self->runtime;
            if (controller != self->battle.ObservedController() || rt.ScreenFrame() != 0 ||
                rt.GetField<std::int32_t>(controller, "m_state") != 2)
                throw std::runtime_error("Client clock missed the playing boundary");
            auto* keys = rt.FindClass("Torappu.Battle", "Consts+BattlePauseKey");
            auto key = rt.GetStaticField<std::int32_t>(keys, "UI_CONTROLLER");
            bool paused = true;
            std::array<void*, 2> args{&paused, &key};
            rt.Call(controller, "SetPaused", args);
        } catch (const std::exception& error) {
            PlayerLog(self->log, "client_clock_error=" + std::string(error.what()));
            self->RequestQuit(2);
        }
    }

    static void OnFixedUpdate(Object* controller, const Method* method) {
        // Unity may dispatch more physics callbacks before it services the
        // pending quit. Do not advance a session whose restore check failed.
        if (!active->pose_counts.Healthy()) return;
        if (active->dev_channel.Holding(active->battle) ||
            active->dev_channel.WaitingForOpening(active->battle, active->runtime, controller)) return;
        if (active->battle.ClientClock()) {
            // Return to Unity for physics, animation callbacks and coroutines.
            // Process the next operation in Update, after the fixed phase.
            RunOneFixedUpdate(controller, method);
            return;
        }
        // Only batch explicit frame steps. Re-check after each original update so
        // a pause, terminal state or completed step cannot overrun the boundary.
        for (unsigned i = 0; i < active->dev_channel.StepBatch(); ++i) {
            if (!RunOneFixedUpdate(controller, method)) break;
            if (active->dev_channel.StepReplyReady(active->battle)) {
                active->HandoffStep();
                if (!active->dev_channel.CanContinueBatch() || active->requested_quit_code) break;
            }
        }
    }

    static bool RunOneFixedUpdate(Object* controller, const Method* method) {
        auto* self = active;
        // 原版照常处理界面和部署。临时解除界面暂停期间只拦截战斗逻辑推进。
        if (self->PausedDragActive()) return false;
        if (!self->battle.ObserveAxisTick(controller, true)) return false;
        const auto issue = self->battle.ReplayDuelSelection(controller);
        if (!issue.empty()) PlayerLog(self->log, "duel_replay_error=" + std::string(issue));
#if defined(ARKROGUE_PLAYER_VERIFY_AXIS_TIMING)
        const auto before = self->ReadAxisTiming(controller);
#endif
        self->battle.BeforeScoutFrame(controller);
        using Clock = ScreenTimings::Clock;
        const bool measured = self->dev_channel.MeasuringScreenFrame(self->battle);
        const auto start = measured ? Clock::now() : Clock::time_point{};
        {
            struct Reset {
                bool& active;
                bool saved;
                ~Reset() { active = saved; }
            } guard{self->in_pose_step, self->in_pose_step};
            self->in_pose_step = measured && self->battle.ScreenEventPosesActive() &&
                                 controller == self->battle.ObservedController();
            if (self->in_pose_step) ++self->pose_frames;
            if (self->active_clock && !self->SyncWorld()) return false;
            // Unity snapshots active selectors before this fixed update.
            // A trigger enabled during a skill transition starts next tick.
            if (self->active_clock)
                for (auto& x : self->timers)
                    x.enabled_at_entry = self->TimerEnabled(x.trigger);
            self->inside_logic = self->active_clock;
            self->original_fixed_update(controller, method);
            self->inside_logic = false;
            if (self->active_clock) self->AdvanceTimers();
        }
        const auto ran = measured ? Clock::now() : Clock::time_point{};
        self->battle.ObserveExperimentFrame(controller);
        if (self->active_clock) {
            // Use the fixed Unity timestep, including its stored precision.
            self->AdvanceFalls(0.0333333f);
            if (!self->FlushWorld()) return false;
            self->FinishAlignedFrame();
        }
        if (!self->pose_counts.Healthy()) {
            PlayerLog(self->log, self->PoseSummary());
            PlayerLog(self->log, "screen_pose_error=unverified_mode");
            self->RequestQuit(2);
            return false;
        }
#if defined(ARKROGUE_PLAYER_VERIFY_AXIS_TIMING)
        self->LogAxisTiming("fixed_update", before, self->ReadAxisTiming(controller));
#endif
        if (!self->battle.ObserveAxisTick(controller, false)) return false;
        if (self->dev_channel.Enabled()) {
            self->dev_channel.OnBattleFixedUpdate(self->battle, self->runtime, controller);
        }
        if (measured) self->timings.Add(start, ran);
        return true;
    }

    static void OnDuelSelectionConfirmed(Object* mode, const Method* method) {
        auto* self = active;
        self->battle.OnDuelSelectionConfirmed(mode, method, self->original_duel_confirmation);
    }

    template <typename Callback>
    void QueueHook(native::HookId binding, Callback hook, const char* name,
                   Callback* original = nullptr) {
        auto* target = reinterpret_cast<void*>(runtime.BoundHookAddress(binding));
        void* trampoline = nullptr;
        CheckHook(MH_CreateHook(target, std::bit_cast<void*>(hook), original ? &trampoline : nullptr), name);
        if (original != nullptr) *original = std::bit_cast<Callback>(trampoline);
        CheckHook(MH_QueueEnableHook(target), name);
    }

    template <typename Callback>
    void QueueHook(native::HookId binding, Callback hook, Callback& original, const char* name) {
        QueueHook(binding, hook, name, &original);
    }

    // Ordinary stages share one clock for screening and confirmation. The battle stays
    // deterministic. Only the Unity thread owns the per-session queues below.
    const bool screen_baked = GetEnvironmentVariableW(L"ARKROGUE_SCREEN_FAST", nullptr, 0) != 0;
    using WriteMode = void (*)(Object*, std::int32_t, const Method*);
    WriteMode set_pose_mode = nullptr;
    const Method* mode_method = nullptr;
    bool align_clock = false;
    bool inside_logic = false;
    bool active_clock = false;
    bool InClock() const { return GetCurrentThreadId() == unity_thread && active_clock; }
    void ClockFailure(const char* what) {
        PlayerLog(log, "aligned_clock_error=" + std::string(what));
        RequestQuit(2);
    }

    using ClockStep = void (*)(Object*, std::int64_t, const Method*);
    using VectorOp = void (*)(void*, const Method*);
    using ProjectileInit = void (*)(Object*, Object*, Object*, Object*, const Method*);
    using RandomSource = Object* (*)(const Method*);
    using TriggerSearch = bool (*)(Object*, bool, const Method*);
    using BlockMove = void (*)(Object*, native::Vector2, const Method*);
    using StartRevive = float (*)(Object*, const Method*);
    using PhysicsList = Object* (*)(Object*, void*, Object*, const Method*);
    using ValidateTarget = bool (*)(void*, Object*, bool, const Method*);
    using FilterRandom = void (*)(Object*, Object*, const Method*);
    using MoveTask = bool (*)(Object*, const Method*);

    VectorOp truncate_2 = nullptr, truncate_3 = nullptr;
    UpdateCallback truncate_transform = nullptr;
    ClockStep bake_tick = nullptr, update_bake = nullptr;
    UpdateCallback simulate = nullptr;
    ProjectileInit construct_projectile = nullptr;
    RandomSource important = nullptr, cosmetic = nullptr;
    TriggerSearch search = nullptr;
    BlockMove move_blocked = nullptr;
    StartRevive start_revive = nullptr;
    ClockStep tick_tween = nullptr, apply_recovery = nullptr;
    PhysicsList find_hits = nullptr;
    ValidateTarget validate_target = nullptr;
    FilterRandom pick_random = nullptr;
    MoveTask move_next = nullptr, final_check = nullptr;
    const Method* bake_method = nullptr;
    const Method* cosmetic_method = nullptr;
    std::int64_t render_delta = 0;
    int projectile_depth = 0;

    // Match the client's coordinate calculations and choice of random stream.
    // The native projectile initializer still computes the actual spawn delay.
    static void Vector2Step(void* p, const Method* m) {
        if (!active->InClock()) active->truncate_2(p, m);
    }
    static void Vector3Step(void* p, const Method* m) {
        if (!active->InClock()) active->truncate_3(p, m);
    }
    static void TransformStep(Object* o, const Method* m) {
        if (!active->InClock()) active->truncate_transform(o, m);
    }
    static void ProjectileStep(Object* o, Object* a, Object* b, Object* c, const Method* m) {
        auto* s = active;
        if (!s->InClock()) return s->construct_projectile(o, a, b, c, m);
        struct Depth {
            int& d;
            ~Depth() { --d; }
        } guard{++s->projectile_depth};
        s->construct_projectile(o, a, b, c, m);
    }
    static Object* RandomForAction(const Method* m) {
        auto* s = active;
        return s->InClock() && s->projectile_depth ? s->cosmetic(s->cosmetic_method) : s->important(m);
    }

    // Standalone Unity runs its coroutine continuations after the fixed step.
    // Keep the native coroutine simulator, then update skeletons and both
    // presentation ticks before admitting another logic frame.
    struct Request {
        Object* obj;
        std::int64_t dt;
        const Method* method;
    };
    std::vector<Request> pose_queue, bake_queue;
    Object* simulator = nullptr;
    const Method* simulate_method = nullptr;
    static void BakeStep(Object* o, std::int64_t dt, const Method* m) {
        auto* s = active;
        if (!s->InClock() || !s->inside_logic || dt <= 0) return s->bake_tick(o, dt, m);
        s->bake_queue.push_back({o, dt, m});
    }
    static void PoseStep(Object* o, std::int64_t dt, const Method* m) {
        auto* s = active;
        if (!s->InClock() || !s->inside_logic || dt <= 0) return OnScreenPose(o, dt, m);
        s->pose_queue.push_back({o, dt, m});
    }
    static void QueueSimulation(Object* o, const Method* m) {
        auto* s = active;
        if (!s->InClock() || !s->inside_logic) return s->simulate(o, m);
        if (s->simulator) {
            s->ClockFailure("duplicate coroutine step");
            return;
        }
        s->simulator = o;
        s->simulate_method = m;
    }
    // Keep one pending simulation at most. Direct IL2CPP calls can pass a
    // null Method*, so the pointer cannot serve as the pending bit.
    using PhysicsStep = bool (*)(float, const Method*);
    PhysicsStep physics_step = nullptr;
    const Method* last_physics_method = nullptr;
    bool have_physics = false, pending_world = false;
    float world_dt = 0;
    std::uint64_t physics_requests = 0, physics_runs = 0, physics_syncs = 0, immediate_runs = 0;
    bool HasPhysicsListeners() {
        auto* c = battle.ObservedController();
        if (!c) return true;
        auto* list = runtime.GetField<Object*>(c, "m_physicObjects");
        if (!list) return false;
        const int n = runtime.GetField<int>(list, "_size");
        if (!n) return false;
        auto* items = runtime.GetField<Object*>(list, "_items");
        if (!items || static_cast<std::size_t>(n) > runtime.ArrayLength(items)) return true;
        auto* known = runtime.FindClass("Torappu.Battle", "Enemy+States+UnbalanceState");
        for (int i = 0; i < n; ++i) {
            auto* listener = runtime.ArrayGetValue(items, i);
            if (!listener || runtime.GetObjectClass(listener) != known) return true;
        }
        return false;
    }
    static bool StepWorld(float dt, const Method* m) {
        auto* s = active;
        if (!s->InClock() || !s->inside_logic) return s->physics_step(dt, m);
        if (s->pending_world) {
            s->ClockFailure("duplicate world step");
            return false;
        }
        ++s->physics_requests;
        s->last_physics_method = m;
        s->have_physics = true;
        // Only defer a simulation when every post-step listener can be
        // deferred with it. Unknown and mixed listeners run synchronously.
        if (s->HasPhysicsListeners()) {
            ++s->immediate_runs;
            return s->RunWorld(dt, m);
        }
        s->world_dt = dt;
        s->pending_world = true;
        return true;
    }
    bool RunWorld(float dt, const Method* m) {
        if (physics_step(dt, m)) {
            ++physics_runs;
            return true;
        }
        ClockFailure("native physics step failed");
        return false;
    }
    bool SyncWorld() {
        // Refresh the collision world between logic ticks before selector
        // queries. No additional game tick or elapsed physics time.
        if (!have_physics) return true;
        have_physics = false;
        if (physics_step(0.0f, last_physics_method)) {
            ++physics_syncs;
            return true;
        }
        ClockFailure("physics synchronization failed");
        return false;
    }
    using KnockPost = void (*)(Object*, float, const Method*);
    KnockPost after_knock = nullptr;
    struct KnockCallback {
        il2cpp::RootHandle listener;
        float delta;
        const Method* method;
    };
    std::vector<KnockCallback> post_world;
    static void AfterKnock(Object* o, float dt, const Method* m) {
        auto* s = active;
        if (!s->InClock() || !s->inside_logic || !s->pending_world) return s->after_knock(o, dt, m);
        s->post_world.push_back({0, dt, m});
        s->post_world.back().listener = s->runtime.Root(o);
    }

    // This sequence belongs to DOTween's Fixed update, not the native
    // BattleTweenMgr. Take ownership only of the individual fall sequence.
    UpdateCallback start_fall = nullptr;
    std::vector<il2cpp::RootHandle> falls;
    static void StartFall(Object* o, const Method* m) {
        auto* s = active;
        s->start_fall(o, m);
        if (!s->InClock()) return;
        auto& rt = s->runtime;
        auto* tween = rt.GetField<Object*>(o, "m_tween");
        if (!tween || !rt.GetField<bool>(tween, "<active>k__BackingField")) return;
        std::int32_t manual = 3;  // DG.Tweening.UpdateType.Manual
        bool independent = false;
        void* args[] = {tween, &manual, &independent};
        rt.Call(nullptr, rt.FindBoundMethod(native::MethodId::AlignFallMode), args);
        // OnExit transfers the sequence to the enemy in this same tick.
        // Follow the sequence itself through completion, not the old state.
        s->falls.push_back(rt.Root(tween));
    }
    void AdvanceFalls(float dt) {
        const auto count = falls.size();
        if (!count) return;
        for (std::size_t i = 0; i < count; ++i) {
            auto* tween = runtime.GetRoot(falls[i]);
            auto active_fall = [&] {
                return runtime.GetField<bool>(tween, "<active>k__BackingField") &&
                       runtime.GetField<std::int32_t>(tween, "updateType") == 3;
            };
            if (active_fall()) {
                void* args[] = {tween, &dt, &dt};
                runtime.Call(nullptr, runtime.FindBoundMethod(native::MethodId::AlignFallTick), args);
            }
            if (!active_fall()) {
                runtime.Unroot(falls[i]);
                falls[i] = 0;
            }
        }
        falls.erase(std::remove(falls.begin(), falls.end(), il2cpp::RootHandle{}), falls.end());
    }
    bool FlushWorld() {
        // The client fixed-step observer runs before the Unity physics phase.
        if (!pending_world) return true;
        pending_world = false;
        if (!RunWorld(world_dt, last_physics_method)) return false;
        for (auto& cb : post_world) {
            after_knock(runtime.GetRoot(cb.listener), cb.delta, cb.method);
            runtime.Unroot(cb.listener);
            cb.listener = 0;
        }
        post_world.clear();
        return true;
    }
    void ResetWorld() {
        for (const auto& cb : post_world)
            if (cb.listener) runtime.Unroot(cb.listener);
        for (auto handle : falls)
            if (handle) runtime.Unroot(handle);
        post_world.clear();
        falls.clear();
        if (physics_requests || physics_runs) {
            PlayerLog(log, "clock_physics requested=" + std::to_string(physics_requests) +
                               " ran=" + std::to_string(physics_runs) + " sync=" + std::to_string(physics_syncs) +
                               " immediate=" + std::to_string(immediate_runs));
            if (physics_requests != physics_runs || pending_world) ClockFailure("unbalanced physics steps");
        }
        have_physics = pending_world = false;
        last_physics_method = nullptr;
        physics_requests = physics_runs = physics_syncs = immediate_runs = 0;
    }

    void FinishAlignedFrame() {
        if (simulator) {
            auto* pending = simulator;
            simulator = nullptr;
            ResumeScheduled(pending);
        }
        for (const auto& p : pose_queue) {
            if (!screen_baked) {
                original_pose(p.obj, p.dt, p.method);
                continue;
            }
            // The deferred bake pass supplies muzzle transforms and events.
            // Missing or invalid bake data always takes the full pose path.
            struct DeferredPose : ScreenPoseAccess {
                WriteMode set_mode;
                const Method* method;
                void Write(std::int32_t value) const {
                    set_mode(api.GetRoot(renderer), value, method);
                }
                bool Acquire() {
                    auto* view = readers.view.Get(api, animator);
                    if (!view) return false;
                    renderer = api.Root(view);
                    return true;
                }
            };
            DeferredPose access{{pose_readers, runtime, p.obj, pose_counts}, set_pose_mode, mode_method};
            screen_pose::Mode mode(access, pose_counts);
            original_pose(p.obj, p.dt, p.method);
        }
        pose_queue.clear();
        for (int pass = 0; pass < 2; ++pass)
            for (auto& p : bake_queue)
                update_bake(p.obj, render_delta, bake_method);
        bake_queue.clear();
    }

    // The stock absolute deadline expires even when the selector is inactive.
    // Advance a cooldown only on enabled ticks. A new search in a continuation
    // occurs after the current frame's selector updates, so begins next frame.
    struct Timer {
        Object* trigger;
        il2cpp::RootHandle root;
        unsigned deadline;
        bool enabled_at_entry = true;
    };
    std::vector<Timer> timers;
    Object* TimerOf(Object* o) {
        auto* c = runtime.GetField<Object*>(o, "m_findTargetTicker");
        return c ? runtime.GetField<Object*>(c, "m_findTargetTicker") : nullptr;
    }
    static bool SearchStep(Object* o, bool force, const Method* m) {
        auto* s = active;
        if (!s->InClock()) return s->search(o, force, m);
        unsigned old = 0;
        if (!s->inside_logic)
            if (auto* t = s->TimerOf(o)) old = s->runtime.GetField<unsigned>(t, "m_nextReadyFrame");
        bool found = s->search(o, force, m);
        auto* t = s->TimerOf(o);
        if (!t) return found;
        auto f = s->runtime.ScreenFrame();
        auto n = s->runtime.GetField<unsigned>(t, "m_nextReadyFrame");
        if (n <= f) return found;
        if (!s->inside_logic && old <= f) s->runtime.SetField(t, "m_nextReadyFrame", ++n);
        for (auto& x : s->timers)
            if (x.trigger == o) {
                x.deadline = n;
                return found;
            }
        s->timers.push_back({o, s->runtime.Root(o), n});
        return found;
    }
    screen_pose::PoseValue<bool> selector_enabled{native::MethodId::SelectorEnabled, "System.Boolean"};
    bool TimerEnabled(Object* trigger) {
        return selector_enabled.Get(runtime, trigger);
    }
    void AdvanceTimers() {
        if (timers.empty() || battle.State() != BattleStartupState::Running) return;
        auto f = runtime.ScreenFrame();
        for (std::size_t i = 0; i < timers.size();) {
            auto& x = timers[i];
            auto* t = TimerOf(x.trigger);
            if (t && x.deadline >= f && runtime.GetField<unsigned>(t, "m_nextReadyFrame") == x.deadline) {
                if (!x.enabled_at_entry || !TimerEnabled(x.trigger))
                    runtime.SetField(t, "m_nextReadyFrame", ++x.deadline);
                if (x.deadline > f) {
                    ++i;
                    continue;
                }
            }
            runtime.Unroot(x.root);
            x = timers.back();
            timers.pop_back();
        }
    }

    // Restore encounter order at query return and recheck the final
    // random subset before the engine draws from its original PRNG.
    // Match by identity, never by enemy name, coordinates or stage.
    struct Encounter {
        std::vector<Object*> hits;
        Object* list = nullptr;
        unsigned frame = 0;
        void Add(Object* p) {
            if (p && std::find(hits.begin(), hits.end(), p) == hits.end()) hits.push_back(p);
        }
    };
    Encounter last_query;
    Encounter* collecting = nullptr;
    static bool AcceptHit(void* o, Object* entity, bool extra, const Method* m) {
        auto* s = active;
        bool result = s->validate_target(o, entity, extra, m);
        if (result && s->InClock() && s->collecting) s->collecting->Add(entity);
        return result;
    }
    static Object* CollectHits(Object* a, void* b, Object* c, const Method* m) {
        auto* s = active;
        if (!s->InClock()) return s->find_hits(a, b, c, m);
        Encounter query;
        auto* parent = s->collecting;
        s->collecting = &query;
        Object* x = s->find_hits(a, b, c, m);
        s->collecting = parent;
        query.list = x;
        query.frame = s->runtime.ScreenFrame();
        s->last_query = std::move(query);
        // Hit order affects chained abilities as well as random selectors. Preserve
        // the native query's order for every accepted hit before post-filtering.
        s->InEncounterOrder(x);
        return x;
    }
    void InEncounterOrder(Object* x) {
        if (!x || last_query.list != x || last_query.frame != runtime.ScreenFrame()) return;
        auto& hits = last_query.hits;
        if (hits.size() < 2) return;
        const int n = *static_cast<int*>(runtime.Unbox(runtime.Call(x, "get_Count")));
        if (n < 2 || static_cast<std::size_t>(n) > hits.size()) return;
        std::vector<Object*> before, after;
        for (int j = 0; j < n; ++j) {
            void* a[] = {&j};
            before.push_back(runtime.Call(x, "get_Item", a));
        }
        for (auto* h : hits)
            if (std::find(before.begin(), before.end(), h) != before.end()) after.push_back(h);
        if (after.size() != before.size()) return;
        for (int j = 0; j < n; ++j)
            if (after[j] != before[j]) {
                void* a[] = {&j, after[j]};
                runtime.Call(x, "set_Item", a);
            }
    }
    static void RandomChoice(Object* o, Object* x, const Method* m) {
        auto* s = active;
        if (s->InClock()) {
            s->InEncounterOrder(x);
            s->last_query.list = nullptr;
        }
        s->pick_random(o, x, m);
    }

    // Only the two native transitions that use the default OutQuad curve in
    // the ordinary client. Keep the engine's original damage and HP callbacks.
    void SetCurve(Object* tween) {
        std::int32_t out_quad = 2;
        void* args[] = {&out_quad};
        if (runtime.Call(tween, "SetEase", args) != tween || !runtime.GetField<Object*>(tween, "m_easeFunc"))
            ClockFailure("missing tween curve");
    }
    static void OnBlockMove(Object* o, native::Vector2 v, const Method* m) {
        auto* s = active;
        if (!s->InClock()) return s->move_blocked(o, v, m);
        auto* prev = s->runtime.GetField<Object*>(o, "m_blockTween");
        s->move_blocked(o, v, m);
        auto* next = s->runtime.GetField<Object*>(o, "m_blockTween");
        if (next && next != prev) s->SetCurve(next);
    }
    static float AsFloat(std::int64_t n) { return static_cast<float>(n) * (1.0f / 4294967296.0f); }
    struct Recovery {
        Object* obj;
        il2cpp::RootHandle root;
        std::int64_t duration;
        float delay, elapsed;
        bool waiting;
    };
    std::vector<Recovery> recoveries;
    Object* easing_tween = nullptr;
    float easing_position = 0;
    static float OnRevive(Object* o, const Method* m) {
        auto* s = active;
        auto time = s->start_revive(o, m);
        if (!s->InClock()) return time;
        auto& r = s->runtime;
        auto* t = r.GetField<Object*>(o, "m_tween");
        if (!t) return time;
        for (auto& x : s->recoveries)
            if (x.obj == t) x.obj = nullptr;
        auto duration = r.GetField<std::int64_t>(t, "m_duration");
        auto delay = AsFloat(r.GetField<std::int64_t>(t, "m_delayTime"));
        if (duration > 0 && r.GetField<std::int64_t>(t, "m_timeScale") == 4294967296LL) {
            s->SetCurve(t);
            s->recoveries.push_back({t, r.Root(t), duration, delay, 0.0f, delay > 0});
        }
        return time;
    }
    // Client tween delay and duration are converted separately. Accumulate
    // single-precision time from the game's fixed delta, never from a stopwatch.
    static void TweenStep(Object* o, std::int64_t dt, const Method* m) {
        auto* s = active;
        if (!s->InClock() || dt <= 0) return s->tick_tween(o, dt, m);
        for (auto& x : s->recoveries)
            if (x.obj == o) {
                x.elapsed += AsFloat(dt);
                if (x.waiting && x.elapsed >= x.delay) {
                    x.elapsed -= x.delay;
                    x.waiting = false;
                }
                if (!x.waiting) {
                    auto duration = AsFloat(x.duration);
                    s->easing_position = std::min<float>(1.0f, x.elapsed / duration);
                    auto pos = static_cast<std::int64_t>(
                        static_cast<double>(s->easing_position) * static_cast<double>(x.duration) + 0.5);
                    if (x.elapsed >= duration) {
                        pos = x.duration;
                        x.obj = nullptr;
                    }
                    if (s->runtime.GetField<std::int64_t>(o, "m_delayTime") > 0)
                        s->runtime.SetField(o, "m_delayTime", std::int64_t{0});
                    auto now = s->runtime.GetField<std::int64_t>(o, "m_accumTime");
                    if (pos > now) dt = pos - now;
                    s->easing_tween = o;
                }
                break;
            }
        s->tick_tween(o, dt, m);
        s->easing_tween = nullptr;
    }
    static void RecoveryValue(Object* o, std::int64_t value, const Method* m) {
        auto* s = active;
        if (s->InClock() && s->easing_tween && s->runtime.GetField<Object*>(o, "m_tween") == s->easing_tween) {
            auto& r = s->runtime;
            auto* t = s->easing_tween;
            auto* e = r.GetField<Object*>(t, "m_easeFunc");
            auto a = AsFloat(r.GetField<std::int64_t>(t, "m_startValue"));
            auto b = AsFloat(r.GetField<std::int64_t>(t, "m_endValue"));
            void* args[] = {&a, &b, &s->easing_position};
            float progress = *static_cast<float*>(r.Unbox(r.Call(e, "Invoke", args)));
            value = static_cast<std::int64_t>(static_cast<double>(progress) * 4294967296.0);
        }
        s->apply_recovery(o, value, m);
    }

    // Resume immediate nested melee continuations in yield order. Keep other
    // newly started tasks on the native tail and the final wait after recycling.
    // Never add or drop a handler, including cancelled handlers.
    Object* resolving = nullptr;
    Object* final_wait = nullptr;
    std::vector<Object*> yield_order, existing, tail;
    bool nested = false, in_cycle = false;
    bool CanResumeHere(Object* o, Object* prev) {
        auto* host = runtime.GetField<Object*>(o, "m_fakeHost");
        return host && host == runtime.GetField<Object*>(prev, "m_fakeHost") &&
               runtime.IsInstance(host, runtime.FindClass("Torappu.Battle.Abilities", "MeleeAttack"));
    }
    static bool NextTask(Object* o, const Method* m) {
        auto* s = active;
        if (!s->InClock() || !s->in_cycle) return s->move_next(o, m);
        auto* prev = s->resolving;
        s->resolving = o;
        bool result = s->move_next(o, m);
        // A controller continuation can itself create a next-fixed-frame
        // aura callback. Both belong to this boundary in the client. Keep
        // every other yield on the simulator's normal pending list.
        if (prev && result) {
            auto& rt = s->runtime;
            auto* host = rt.GetField<Object*>(o, "m_fakeHost");
            auto* parent = rt.GetField<Object*>(prev, "m_fakeHost");
            if (parent == s->battle.ObservedController() && host &&
                rt.IsInstance(host, rt.FindClass("Torappu.Battle.Abilities", "RandomAuraAbility"))) {
                auto* stack = rt.GetField<Object*>(o, "m_routines");
                auto* top = rt.Call(stack, "Peek");
                auto* it = rt.GetField<Object*>(top, "enumerator");
                if (it && rt.ClassName(rt.GetObjectClass(it)).starts_with("<_InvokeNextFixedFrame>"))
                    result = s->move_next(o, m);
            }
        }
        s->resolving = prev;
        if (result) {
            if (prev && !s->CanResumeHere(o, prev))
                s->tail.push_back(o);
            else {
                s->yield_order.push_back(o);
                if (prev) s->nested = true;
            }
        }
        return result;
    }
    static bool FinalWait(Object* o, const Method* m) {
        auto* s = active;
        bool result = s->final_check(o, m);
        if (result && s->InClock() && s->in_cycle && s->resolving) s->final_wait = s->resolving;
        return result;
    }
    void ApplyYieldOrder(Object* pending) {
        auto* list = runtime.GetField<Object*>(pending, "m_pendingList");
        int n = runtime.GetField<int>(list, "_size");
        if (n < 2) return;
        auto* items = runtime.GetField<Object*>(list, "_items");
        if (static_cast<std::size_t>(n) > runtime.ArrayLength(items)) throw std::runtime_error("pending list size");
        existing.clear();
        for (int j = 0; j < n; ++j)
            existing.push_back(runtime.ArrayGetValue(items, j));
        if (nested) {
            yield_order.erase(std::remove_if(yield_order.begin(), yield_order.end(),
                                             [&](auto* p) {
                                                 return std::find(existing.begin(), existing.end(), p) ==
                                                        existing.end();
                                             }),
                              yield_order.end());
            if (!std::is_permutation(existing.begin(), existing.end(), yield_order.begin(), yield_order.end()))
                throw std::runtime_error("unexpected coroutine set");
        } else
            yield_order = existing;
        if (final_wait) {
            auto it = std::find(yield_order.begin(), yield_order.end(), final_wait);
            if (it != yield_order.end() && it + 1 != yield_order.end()) {
                std::rotate(it, it + 1, yield_order.end());
            }
        }
        if (existing != yield_order) {
            for (int j = 0; j < n; ++j)
                if (existing[j] != yield_order[j]) runtime.ArraySetValue(items, j, yield_order[j]);
        }
    }

    void ResumeScheduled(Object* pending) {
        nested = false;
        final_wait = nullptr;
        yield_order.clear();
        tail.clear();
        in_cycle = true;
        simulate(pending, simulate_method);
        in_cycle = false;
        if (!nested && !final_wait) return;
        yield_order.insert(yield_order.end(), tail.begin(), tail.end());
        ApplyYieldOrder(pending);
    }
    void ResetClock() {
        active_clock = inside_logic = in_cycle = nested = false;
        for (auto& x : timers)
            runtime.Unroot(x.root);
        for (auto& x : recoveries)
            runtime.Unroot(x.root);
        timers.clear();
        recoveries.clear();
        bake_queue.clear();
        pose_queue.clear();
        existing.clear();
        yield_order.clear();
        tail.clear();
        last_query = {};
        collecting = nullptr;
        simulator = resolving = final_wait = easing_tween = nullptr;
        projectile_depth = 0;
        ResetWorld();
    }
    void StartClock() {
        ResetClock();
        if (!align_clock || !battle.Configuration().standard_group || battle.Configuration().axis) return;
        float delta = 16667.0f / 1000000.0f;
        void* args[] = {&delta};
        render_delta = *static_cast<std::int64_t*>(
            runtime.Unbox(runtime.Call(nullptr, runtime.FindBoundMethod(native::MethodId::FixedFromSingle), args)));
        bake_method =
            runtime.FindMethod(runtime.FindClass("Torappu.Battle", "BakeMuzzleController"), "OnUpdate", 1, false);
        update_bake = std::bit_cast<ClockStep>(runtime.BoundHookAddress(native::HookId::AlignedBakeUpdate));
        cosmetic_method =
            runtime.FindMethod(runtime.FindClass("Torappu.Battle", "BattleController"), "get_randomTrivial", 0, true);
        cosmetic = std::bit_cast<RandomSource>(runtime.BoundHookAddress(native::HookId::AlignedVisualRandom));
        mode_method = runtime.FindBoundMethod(native::MethodId::WriteUpdateMode);
        set_pose_mode = std::bit_cast<WriteMode>(runtime.BoundHookAddress(native::HookId::AlignedWriteMode));
        active_clock = true;
    }

    void QueueAlignedHooks() {
        using native::HookId;
        QueueHook(HookId::AlignStepWorld, &StepWorld, physics_step, "AlignStepWorld");
        QueueHook(HookId::AlignAfterKnock, &AfterKnock, after_knock, "AlignAfterKnock");
        QueueHook(HookId::AlignStartFall, &StartFall, start_fall, "AlignStartFall");
        QueueHook(HookId::AlignVector2Step, &Vector2Step, truncate_2, "AlignVector2Step");
        QueueHook(HookId::AlignVector3Step, &Vector3Step, truncate_3, "AlignVector3Step");
        QueueHook(HookId::AlignTransformStep, &TransformStep, truncate_transform, "AlignTransformStep");
        QueueHook(HookId::AlignProjectileStep, &ProjectileStep, construct_projectile, "AlignProjectileStep");
        QueueHook(HookId::AlignRandomForAction, &RandomForAction, important, "AlignRandomForAction");
        QueueHook(HookId::AlignBakeStep, &BakeStep, bake_tick, "AlignBakeStep");
        QueueHook(HookId::AlignQueueSimulation, &QueueSimulation, simulate, "AlignQueueSimulation");
        QueueHook(HookId::ApplyPoseEvent, &PoseStep, original_pose, "ApplyPoseEvent");
        QueueHook(HookId::AlignSearchStep, &SearchStep, search, "AlignSearchStep");
        QueueHook(HookId::AlignAcceptHit, &AcceptHit, validate_target, "AlignAcceptHit");
        QueueHook(HookId::AlignCollectHits, &CollectHits, find_hits, "AlignCollectHits");
        QueueHook(HookId::AlignRandomChoice, &RandomChoice, pick_random, "AlignRandomChoice");
        QueueHook(HookId::AlignOnBlockMove, &OnBlockMove, move_blocked, "AlignOnBlockMove");
        QueueHook(HookId::AlignOnRevive, &OnRevive, start_revive, "AlignOnRevive");
        QueueHook(HookId::AlignTweenStep, &TweenStep, tick_tween, "AlignTweenStep");
        QueueHook(HookId::AlignRecoveryValue, &RecoveryValue, apply_recovery, "AlignRecoveryValue");
        QueueHook(HookId::AlignNextTask, &NextTask, move_next, "AlignNextTask");
        QueueHook(HookId::AlignFinalWait, &FinalWait, final_check, "AlignFinalWait");
    }

    void QueueBattleHooks() {
        using native::HookId;
        QueueHook(HookId::GlobalAwake, &OnGlobalAwake, "GlobalInitializer.Awake");
        QueueHook(HookId::GlobalUpdate, &OnGlobalUpdate, original_global_update, "GlobalInitializer.Update");
        QueueHook(HookId::SplashStart, &OnSplashStart, "Splash.Start");
        QueueHook(HookId::SplashUpdate, &OnSplashUpdate, "Splash.Update");
        QueueHook(HookId::ApplicationQuit, &OnApplicationQuit, original_quit, "Application.Quit");
        QueueHook(HookId::ReadPreference, &OnReadPreference, original_read_preference, "PlayerPrefs.GetString");
        // The original preferences also expose overloads that take an explicit local ID.
        QueueHook(HookId::ReadUserInt, &OnReadUserInt, original_read_user_int, "PlayerPrefsWrapper.GetUserInt");
        QueueHook(HookId::WriteUserInt, &OnWriteUserInt, original_write_user_int, "PlayerPrefsWrapper.SetUserInt");
        QueueHook(HookId::BeginDrag, &OnBeginDrag, original_begin_drag, "UIDragAndPutDownState._OnBeginDrag");
        QueueHook(HookId::SelectDirection, &OnDirectionSelected, original_direction_selected, "UIDragAndPutDownState._OnDirectionSelected");
        QueueHook(HookId::ExitDrag, &OnExitDrag, original_exit_drag, "UIDragAndPutDownState.OnExit");
        QueueHook(HookId::BattleFixedUpdate, &OnFixedUpdate, original_fixed_update, "BattleController.FixedUpdate");
        QueueHook(HookId::SpawnInternal, &OnSpawnInternal, original_spawn_internal, "BattleController._SpawnInternal");
        QueueHook(HookId::SpawnFromSignature, &OnSpawnFromSignature, original_spawn_from_signature,
                  "BattleController._SpawnInternal(Signiture)");
        QueueHook(HookId::DuelSelectionConfirmed, &OnDuelSelectionConfirmed,
                         original_duel_confirmation, "RoguelikeDuelGameMode.ReceiveUIBtnStartConfirm");
        QueueHook(HookId::WaveStart, &OnWaveStart, original_wave_start, "BattleController.OnWaveWillStart");
        QueueHook(HookId::SpawnByIndex, &OnSpawnByIndex, original_spawn_by_index, "BattleController.CreateEnemy(index)");
        QueueHook(HookId::SpawnByRoute, &OnSpawnByRoute, original_spawn_by_route, "BattleController.CreateEnemy(route)");
        QueueHook(HookId::PreprocessCharacter, &OnPreprocessCharacter, original_preprocess_character,
                         "RoguelikeGameMode.PreprocessCharacterCard");
        QueueHook(HookId::AssignEnemySkillBlackboard, &OnAssignEnemySkillBlackboard,
                         original_assign_enemy_skill_blackboard, "ESkillBlackboardAssign.DoPreProcess");
        QueueHook(HookId::StormInit, &OnStormInit, original_storm_init, "StormManager.Init");
        QueueHook(HookId::EnemyDisappear, &OnEnemyDisappear, original_enemy_disappear, "Enemy.OnDisappearChanged");
        QueueHook(HookId::EnemyExit, &OnEnemyExit, original_enemy_exit, "Enemy.ReachExit");
        QueueHook(HookId::EnemyBorn, &OnEnemyBorn, original_enemy_born, "Enemy.Born");
        if (GetEnvironmentVariableW(L"ARKROGUE_EXPERIMENT", nullptr, 0)) {
            align_clock = !battle.ClientClock() && !GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0);
            if (align_clock) {
                QueueHook(HookId::ClientStory, &OnClientStory, original_story_check,
                          "StoryDB.CheckStoryWithoutConsiderTrigger");
                QueueAlignedHooks();
                PlayerLog(log, "experiment_aligned_clock_v1");
            }
            PlayerLog(log, "experiment_screen_step_v1");
            PlayerLog(log, "experiment_step_reply_v1");
            if (GetEnvironmentVariableW(L"ARKROGUE_SCREEN_FAST", nullptr, 0)) {
                PlayerLog(log, "experiment_screen_opening_v1");
                if (battle.ClientClock()) {
                    QueueHook(HookId::ClientStart, &OnClientStart, original_start_game, "BattleController.StartGame");
                    QueueHook(HookId::ClientStory, &OnClientStory, original_story_check,
                              "StoryDB.CheckStoryWithoutConsiderTrigger");
                    PlayerLog(log, "experiment_client_clock_v1");
                }
                if (dev_options.enable_commands && !dev_options.enable_diagnostics &&
                    BattleStartup::ScreenEventPosesRequested()) {
                    if (!align_clock)
                        QueueHook(HookId::ApplyPoseEvent, &OnScreenPose, original_pose,
                                  "SpineAnimator.ApplySpinePose");
                    battle.MarkScreenPoseHook();
                }
                QueueHook(HookId::ExperimentSweep, &OnScreenSweep, original_sweep,
                          "Resources.UnloadUnusedAssets");
                step_timer = CreateWaitableTimerExW(nullptr, nullptr, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                                                   TIMER_MODIFY_STATE | SYNCHRONIZE);
            }
            QueueHook(HookId::ExperimentEnemyReachedExit, &OnEnemyReachedExit,
                      original_enemy_reached_exit, "BattleController.OnEnemyReachedExit");
            QueueHook(HookId::ExperimentEnemyRecycled, &OnEnemyRecycled,
                      original_enemy_recycled, "BattleController.OnEnemyRecycled");
            QueueHook(HookId::ExperimentSetHp, &OnSetHp, original_set_hp, "Entity.set_hp");
            QueueHook(HookId::ExperimentApplyModifier, &OnApplyModifier,
                      original_apply_modifier, "Entity.ApplyModifier");
            QueueHook(HookId::ExperimentExecuteSpell, &OnExecuteSpell,
                      original_execute_spell, "AbilityStandard.ExecuteSpell");
            QueueHook(HookId::ExperimentHitTarget, &OnHitTarget, original_hit_target, "Projectile.OnHitTarget");
        }
        QueueHook(HookId::AdvanceActionQueue, &OnQueueAdvance, original_queue_advance,
                         "DefaultWaveHandler.ExecuteActionQueue.MoveNext");
        QueueHook(HookId::WaitActionQueue, &OnQueueWait, original_queue_wait,
                         "AsyncUtil.WaitWhileForFixedSeconds.MoveNext");
        QueueHook(HookId::MoveToCheckpoint, &OnCheckpointMove, original_checkpoint_move, "BasicCursor._MoveNext");
        if (dev_options.enable_diagnostics) {
            diagnostics.InstallHooks(runtime);
        }
    }

    static int OnIl2CppInit(const char* domain_name) {
        auto& self = *active;
        const int result = self.original_init(domain_name);
        if (result == 0) return result;
        try {
            if (GetCurrentThreadId() != self.unity_thread) {
                throw std::runtime_error("IL2CPP initialized outside the Unity entry thread");
            }
            self.runtime.AttachCurrentUnityThread();
            InstallStandardCompatibility(self.runtime, self.engine, self.log);
            PlayerLog(self.log, "stage=unity_main_thread_ready");
            self.runtime.ResolveNativeBindings();
            PlayerLog(self.log, "stage=original_native_bindings_verified profile=" + std::string(RuntimeProfileId));
            self.QueueBattleHooks();
            // The original init call has returned. Switch all targets before Unity can start the scene.
            CheckHook(MH_QueueDisableHook(self.init_address), "queue il2cpp_init removal");
            CheckHook(MH_ApplyQueued(), "enable Player hooks");
            CheckHook(MH_RemoveHook(self.init_address), "remove il2cpp_init hook");
            self.runtime_ready = true;
            PlayerLog(self.log, "stage=battle_entry_installed");
        } catch (const std::exception& error) {
            PlayerLog(self.log, "startup_error=IL2CPP bootstrap: " + std::string(error.what()));
            // A partial handoff cannot safely enter the managed scene.
            ExitProcess(2);
        }
        return result;
    }

    void Install() {
        if (active != nullptr) throw std::runtime_error("A Player session is already installed");
        wchar_t path[32768];
        const DWORD length = GetModuleFileNameW(game, path, 32768);
        if (length == 0 || length == 32768 || CachedPeImageSha256(path) != RuntimeBinaryPeSha256) {
            throw std::runtime_error("Unsupported GameAssembly identity; native hooks not installed");
        }
        runtime.Bind(game);
        init_address = std::bit_cast<void*>(GetProcAddress(game, "il2cpp_init"));
        if (!il2cpp::IsExecutableImageAddress(game, init_address)) {
            throw std::runtime_error("GameAssembly il2cpp_init export is missing or not executable");
        }
        CheckHook(MH_Initialize(), "MH_Initialize");
        hooks_initialized = true;
        void* trampoline = nullptr;
        CheckHook(MH_CreateHook(init_address, std::bit_cast<void*>(&OnIl2CppInit), &trampoline),
                  "install il2cpp_init hook");
        original_init = std::bit_cast<InitCallback>(trampoline);
        unity_thread = GetCurrentThreadId();
        active = this;
        CheckHook(MH_EnableHook(init_address), "enable il2cpp_init hook");
        PlayerLog(log, "stage=il2cpp_init_hook_installed");
    }

    ~Impl() {
        if (step_timer) CloseHandle(step_timer);
        // UnityMain 已返回，不再访问已关闭 domain；正常释放在 ApplicationQuit 内完成。
        if (battle_window != nullptr && original_window_proc != nullptr && IsWindow(battle_window)) {
            SetWindowLongPtrW(battle_window, GWLP_WNDPROC, reinterpret_cast<LONG_PTR>(original_window_proc));
        }
        if (hooks_initialized) MH_Uninitialize();
        if (active == this) active = nullptr;
    }
};

PlayerSession::PlayerSession(HMODULE game, HMODULE engine, HANDLE log,
                             const std::filesystem::path& data_directory,
                             const std::filesystem::path& configuration_path,
                             const std::filesystem::path& records_directory,
                             const DevChannelOptions& dev_options)
    : impl_(std::make_unique<Impl>(game, engine, log, data_directory, configuration_path, records_directory, dev_options)) {}
PlayerSession::~PlayerSession() = default;
void PlayerSession::Install() { impl_->Install(); }

}  // namespace ark
