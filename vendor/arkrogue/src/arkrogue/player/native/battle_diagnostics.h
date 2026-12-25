#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

namespace ark::il2cpp {
class Runtime;
struct Method;
struct Object;
}  // namespace ark::il2cpp

namespace ark::native {
struct BattleBgmInfo;
}

namespace ark {

// 纯只读 T6 诊断模块：仅记录 Unity 日志、资源加载失败与 BGM 切换，绝不修改原版控制流或返回值。
class BattleDiagnostics final {
public:
    struct LogEntry {
        std::uint64_t sequence = 0;
        std::uint64_t session = 0;
        std::optional<std::uint32_t> frame;
        std::int32_t type = 0;
        std::string level;
        std::string message;
        std::string stack;
    };

    struct ResourceFailureEntry {
        std::uint64_t sequence = 0;
        std::uint64_t session = 0;
        std::optional<std::uint32_t> frame;
        std::string path;
        std::string source;
    };

    struct BgmEntry {
        std::uint64_t session = 0;
        std::optional<std::uint32_t> frame;
        std::string bank_name;
        bool use_max_time = false;
        float max_time = 0.0f;
    };

    struct SummaryData {
        std::string current_bgm;
        std::uint64_t bgm_switch_count = 0;
        std::uint64_t log_error_count = 0;
        std::uint64_t log_exception_count = 0;
        std::uint64_t resource_failure_count = 0;
        std::uint64_t dropped_count = 0;
        std::uint64_t latest_sequence = 0;
    };

    struct PageData {
        SummaryData summary;
        std::uint64_t oldest_sequence = 0;
        std::uint64_t latest_sequence = 0;
        std::uint64_t next_cursor = 0;
        bool gap = false;
        bool has_more = false;
        std::vector<LogEntry> logs;
        std::vector<ResourceFailureEntry> resource_failures;
        std::vector<BgmEntry> bgm_history;
    };

    BattleDiagnostics() = default;
    ~BattleDiagnostics();
    BattleDiagnostics(const BattleDiagnostics&) = delete;
    BattleDiagnostics& operator=(const BattleDiagnostics&) = delete;

    // IL2CPP 初始化并解析绑定后，创建诊断钩子并加入启用队列。
    void InstallHooks(const il2cpp::Runtime& runtime);

    // Unity 场景启动时开启底层日志分派。
    void ActivateOnUnityThread(il2cpp::Runtime& runtime);

    void SetCurrentContext(std::uint64_t session, std::optional<std::uint32_t> frame) noexcept;
    void OnSessionChanged(std::uint64_t session) noexcept;

    SummaryData Summary() const;
    PageData ReadPage(std::uint64_t after, std::size_t max_items = 32) const;

private:
    using CallLogCallbackFn = void (*)(il2cpp::Object*, il2cpp::Object*, std::int32_t, bool,
                                       const il2cpp::Method*);
    using SetLogCallbackDefinedFn = void (*)(bool, const il2cpp::Method*);
    using AbResourceLoadFn = il2cpp::Object* (*)(il2cpp::Object*, il2cpp::Object*,
                                                 const il2cpp::Method*);
    using AbResourceBundleLoadFailedFn = void (*)(il2cpp::Object*, il2cpp::Object*,
                                                  il2cpp::Object*, const il2cpp::Method*);
    using BattleBgmNotifyPlayFn = void (*)(il2cpp::Object*, il2cpp::Object*,
                                           const native::BattleBgmInfo*,
                                           const il2cpp::Method*);

    static void OnCallLogCallback(il2cpp::Object* msg, il2cpp::Object* stack, std::int32_t type,
                                  bool on_main_thread, const il2cpp::Method* method) noexcept;
    static void OnSetLogCallbackDefined(bool defined, const il2cpp::Method* method);
    static il2cpp::Object* OnAbResourceLoad(il2cpp::Object* self, il2cpp::Object* path,
                                            const il2cpp::Method* method);
    static void OnAbResourceBundleLoadFailed(il2cpp::Object* self, il2cpp::Object* path,
                                             il2cpp::Object* bundle_info,
                                             const il2cpp::Method* method);
    static void OnBattleBgmNotifyPlay(il2cpp::Object* self, il2cpp::Object* module,
                                      const native::BattleBgmInfo* info,
                                      const il2cpp::Method* method);

    void RecordLog(std::int32_t type, il2cpp::Object* msg, il2cpp::Object* stack) noexcept;
    void RecordResourceFailure(std::string path, std::string_view source) noexcept;
    void RecordBgm(const native::BattleBgmInfo* info) noexcept;

    static inline BattleDiagnostics* active_ = nullptr;

    const il2cpp::Runtime* runtime_ = nullptr;
    bool hooks_installed_ = false;
    bool activated_ = false;

    std::atomic<std::uint64_t> current_session_{0};
    std::atomic<std::uint64_t> packed_frame_{0};  // high bit = valid, low 32 bits = frame

    CallLogCallbackFn original_call_log_callback_ = nullptr;
    SetLogCallbackDefinedFn original_set_log_callback_defined_ = nullptr;
    AbResourceLoadFn original_ab_resource_load_ = nullptr;
    AbResourceBundleLoadFailedFn original_ab_resource_bundle_load_failed_ = nullptr;
    BattleBgmNotifyPlayFn original_battle_bgm_notify_play_ = nullptr;

    mutable std::mutex mutex_;
    std::uint64_t next_sequence_ = 0;
    std::uint64_t log_error_count_ = 0;
    std::uint64_t log_exception_count_ = 0;
    std::uint64_t resource_failure_count_ = 0;
    std::uint64_t bgm_switch_count_ = 0;
    std::uint64_t dropped_count_ = 0;

    std::deque<LogEntry> logs_;
    std::deque<ResourceFailureEntry> resource_failures_;
    std::deque<BgmEntry> bgm_history_;
    std::string current_bgm_;
};

}  // namespace ark
