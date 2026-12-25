#include "battle_diagnostics.h"

#include "il2cpp.h"
#include "native_bindings.h"

#include <MinHook.h>

#include <algorithm>
#include <array>
#include <bit>
#include <stdexcept>
#include <utility>

namespace ark {
namespace {

constexpr std::size_t kMaxLogEntries = 256;
constexpr std::size_t kMaxResourceEntries = 256;
constexpr std::size_t kMaxBgmEntries = 64;

// 跟踪当前线程正在执行的 ABResourceManager::Load 同步调用栈，
// 避免内部 _LogWhenLoadBundleFailed 与 Load 返回 nullptr 对同一路径重复计数。
struct LoadFailureScope {
    std::vector<std::string> reported_paths;
    LoadFailureScope* previous = nullptr;

    static thread_local LoadFailureScope* current;

    LoadFailureScope() noexcept : previous(current) { current = this; }
    ~LoadFailureScope() noexcept { current = previous; }

    LoadFailureScope(const LoadFailureScope&) = delete;
    LoadFailureScope& operator=(const LoadFailureScope&) = delete;

    bool Contains(std::string_view path) const noexcept {
        return std::find(reported_paths.begin(), reported_paths.end(), path) !=
               reported_paths.end();
    }
};

thread_local LoadFailureScope* LoadFailureScope::current = nullptr;

void CheckDiagnosticHook(MH_STATUS status, const char* operation) {
    if (status != MH_OK) {
        throw std::runtime_error(std::string(operation) + ": " + MH_StatusToString(status));
    }
}

std::string_view LogLevelName(std::int32_t type) noexcept {
    switch (type) {
    case 0: return "error";
    case 1: return "assert";
    case 2: return "warning";
    case 3: return "log";
    case 4: return "exception";
    default: return "unknown";
    }
}

std::optional<std::uint32_t> UnpackFrame(std::uint64_t packed) noexcept {
    if ((packed & (std::uint64_t{1} << 63)) == 0) return std::nullopt;
    return static_cast<std::uint32_t>(packed & 0xffffffffu);
}

}  // namespace

BattleDiagnostics::~BattleDiagnostics() {
    if (active_ == this) active_ = nullptr;
}

void BattleDiagnostics::InstallHooks(const il2cpp::Runtime& runtime) {
    if (hooks_installed_) return;
    if (active_ != nullptr && active_ != this) {
        throw std::runtime_error("Another BattleDiagnostics instance is already active");
    }
    runtime_ = &runtime;
    active_ = this;
    const auto install = [&runtime](native::HookId binding, auto hook, auto& original, const char* name) {
        auto* target = reinterpret_cast<void*>(runtime.BoundHookAddress(binding));
        void* trampoline = nullptr;
        CheckDiagnosticHook(MH_CreateHook(target, std::bit_cast<void*>(hook), &trampoline), name);
        original = std::bit_cast<std::decay_t<decltype(original)>>(trampoline);
        CheckDiagnosticHook(MH_QueueEnableHook(target), name);
    };
    install(native::HookId::ApplicationCallLogCallback, &OnCallLogCallback,
            original_call_log_callback_, "Application.CallLogCallback");
    install(native::HookId::ApplicationSetLogCallbackDefined, &OnSetLogCallbackDefined,
            original_set_log_callback_defined_, "Application.SetLogCallbackDefined");
    install(native::HookId::AbResourceLoad, &OnAbResourceLoad,
            original_ab_resource_load_, "ABResourceManager.Load");
    install(native::HookId::AbResourceBundleLoadFailed, &OnAbResourceBundleLoadFailed,
            original_ab_resource_bundle_load_failed_, "ABResourceManager._LogWhenLoadBundleFailed");
    install(native::HookId::BattleBgmNotifyPlay, &OnBattleBgmNotifyPlay,
            original_battle_bgm_notify_play_, "BattleBGMManager.NotifyPlayByModule");
    hooks_installed_ = true;
}

void BattleDiagnostics::ActivateOnUnityThread(il2cpp::Runtime& runtime) {
    if (!hooks_installed_ || activated_) return;
    bool defined = true;
    std::array<void*, 1> args{&defined};
    runtime.Call(nullptr, runtime.FindBoundMethod(native::MethodId::SetLogCallbackDefined), args);
    activated_ = true;
}

void BattleDiagnostics::SetCurrentContext(std::uint64_t session,
                                          std::optional<std::uint32_t> frame) noexcept {
    current_session_.store(session, std::memory_order_relaxed);
    const std::uint64_t packed = frame
        ? (std::uint64_t{1} << 63) | static_cast<std::uint64_t>(*frame)
        : 0;
    packed_frame_.store(packed, std::memory_order_relaxed);
}

void BattleDiagnostics::OnSessionChanged(std::uint64_t session) noexcept {
    current_session_.store(session, std::memory_order_relaxed);
    packed_frame_.store(0, std::memory_order_relaxed);
    try {
        std::lock_guard lock(mutex_);
        current_bgm_.clear();
    } catch (...) {
    }
}

void BattleDiagnostics::OnCallLogCallback(il2cpp::Object* msg, il2cpp::Object* stack,
                                          std::int32_t type, bool on_main_thread,
                                          const il2cpp::Method* method) noexcept {
    auto* self = active_;
    if (self != nullptr && self->original_call_log_callback_ != nullptr) {
        self->original_call_log_callback_(msg, stack, type, on_main_thread, method);
    }
    if (self == nullptr || !self->activated_) return;
    // 仅捕获 Error(0)、Assert(1)、Exception(4)
    if (type != 0 && type != 1 && type != 4) return;
    self->RecordLog(type, msg, stack);
}

void BattleDiagnostics::OnSetLogCallbackDefined(bool defined, const il2cpp::Method* method) {
    auto* self = active_;
    if (self != nullptr && self->original_set_log_callback_defined_ != nullptr) {
        // 防止游戏退订事件后静默关闭底层回调。
        const bool effective = self->hooks_installed_ ? true : defined;
        self->original_set_log_callback_defined_(effective, method);
    }
}

il2cpp::Object* BattleDiagnostics::OnAbResourceLoad(il2cpp::Object* self_obj,
                                                    il2cpp::Object* path,
                                                    const il2cpp::Method* method) {
    auto* diag = active_;
    il2cpp::Object* result = nullptr;
    LoadFailureScope scope;
    if (diag != nullptr && diag->original_ab_resource_load_ != nullptr) {
        result = diag->original_ab_resource_load_(self_obj, path, method);
    }
    if (diag != nullptr && result == nullptr && path != nullptr && diag->runtime_ != nullptr) {
        auto text = diag->runtime_->ReadStringThreadSafe(path, 512);
        if (!text.empty() && !scope.Contains(text)) {
            diag->RecordResourceFailure(std::move(text), "load");
        }
    }
    return result;
}

void BattleDiagnostics::OnAbResourceBundleLoadFailed(il2cpp::Object* self_obj,
                                                     il2cpp::Object* path,
                                                     il2cpp::Object* bundle_info,
                                                     const il2cpp::Method* method) {
    auto* diag = active_;
    if (diag != nullptr && diag->original_ab_resource_bundle_load_failed_ != nullptr) {
        diag->original_ab_resource_bundle_load_failed_(self_obj, path, bundle_info, method);
    }
    if (diag != nullptr && path != nullptr && diag->runtime_ != nullptr) {
        auto text = diag->runtime_->ReadStringThreadSafe(path, 512);
        if (!text.empty()) {
            if (auto* scope = LoadFailureScope::current; scope != nullptr) {
                try {
                    scope->reported_paths.push_back(text);
                } catch (...) {
                }
            }
            diag->RecordResourceFailure(std::move(text), "bundle_failed");
        }
    }
}

void BattleDiagnostics::OnBattleBgmNotifyPlay(il2cpp::Object* self_obj,
                                              il2cpp::Object* module,
                                              const native::BattleBgmInfo* info,
                                              const il2cpp::Method* method) {
    auto* diag = active_;
    if (diag != nullptr && diag->original_battle_bgm_notify_play_ != nullptr) {
        diag->original_battle_bgm_notify_play_(self_obj, module, info, method);
    }
    if (diag != nullptr && info != nullptr && info->ducking_bank_name != nullptr) {
        diag->RecordBgm(info);
    }
}

void BattleDiagnostics::RecordLog(std::int32_t type, il2cpp::Object* msg,
                                  il2cpp::Object* stack) noexcept {
    try {
        if (runtime_ == nullptr) return;
        auto message_text = runtime_->ReadStringThreadSafe(msg, 512);
        auto stack_text = runtime_->ReadStringThreadSafe(stack, 512);
        const auto session = current_session_.load(std::memory_order_relaxed);
        const auto frame = UnpackFrame(packed_frame_.load(std::memory_order_relaxed));

        std::lock_guard lock(mutex_);
        const auto sequence = ++next_sequence_;
        if (type == 4) {
            ++log_exception_count_;
        } else {
            ++log_error_count_;
        }
        logs_.push_back(LogEntry{
            sequence,
            session,
            frame,
            type,
            std::string(LogLevelName(type)),
            std::move(message_text),
            std::move(stack_text),
        });
        while (logs_.size() > kMaxLogEntries) {
            logs_.pop_front();
            ++dropped_count_;
        }
    } catch (...) {
        // 回调全程 noexcept，不向 Unity 引擎抛异常。
    }
}

void BattleDiagnostics::RecordResourceFailure(std::string path, std::string_view source) noexcept {
    try {
        const auto session = current_session_.load(std::memory_order_relaxed);
        const auto frame = UnpackFrame(packed_frame_.load(std::memory_order_relaxed));

        std::lock_guard lock(mutex_);
        const auto sequence = ++next_sequence_;
        ++resource_failure_count_;
        resource_failures_.push_back(ResourceFailureEntry{
            sequence,
            session,
            frame,
            std::move(path),
            std::string(source),
        });
        while (resource_failures_.size() > kMaxResourceEntries) {
            resource_failures_.pop_front();
            ++dropped_count_;
        }
    } catch (...) {
    }
}

void BattleDiagnostics::RecordBgm(const native::BattleBgmInfo* info) noexcept {
    try {
        if (runtime_ == nullptr || info == nullptr || info->ducking_bank_name == nullptr) return;
        auto bank_name = runtime_->ReadStringThreadSafe(info->ducking_bank_name, 256);
        if (bank_name.empty()) return;
        const auto session = current_session_.load(std::memory_order_relaxed);
        const auto frame = UnpackFrame(packed_frame_.load(std::memory_order_relaxed));

        std::lock_guard lock(mutex_);
        current_bgm_ = bank_name;
        ++bgm_switch_count_;
        bgm_history_.push_back(BgmEntry{
            session,
            frame,
            std::move(bank_name),
            info->use_max_time,
            info->max_time,
        });
        while (bgm_history_.size() > kMaxBgmEntries) {
            bgm_history_.pop_front();
        }
    } catch (...) {
    }
}

BattleDiagnostics::SummaryData BattleDiagnostics::Summary() const {
    std::lock_guard lock(mutex_);
    return SummaryData{
        current_bgm_,
        bgm_switch_count_,
        log_error_count_,
        log_exception_count_,
        resource_failure_count_,
        dropped_count_,
        next_sequence_,
    };
}

BattleDiagnostics::PageData BattleDiagnostics::ReadPage(std::uint64_t after,
                                                        std::size_t max_items) const {
    std::lock_guard lock(mutex_);
    PageData page;
    page.summary = SummaryData{
        current_bgm_,
        bgm_switch_count_,
        log_error_count_,
        log_exception_count_,
        resource_failure_count_,
        dropped_count_,
        next_sequence_,
    };
    page.latest_sequence = next_sequence_;

    std::uint64_t oldest = 0;
    if (!logs_.empty()) oldest = logs_.front().sequence;
    if (!resource_failures_.empty()) {
        oldest = oldest == 0
            ? resource_failures_.front().sequence
            : (std::min)(oldest, resource_failures_.front().sequence);
    }
    page.oldest_sequence = oldest;
    page.gap = oldest != 0 && after < oldest - 1;
    page.next_cursor = after;

    // 按统一递增 sequence 合并游标扫描，保证 logs 与 resource_failures 各不超过 max_items，且绝不跨未读边界。
    auto log_it = std::ranges::upper_bound(logs_, after, {}, &LogEntry::sequence);
    auto res_it = std::ranges::upper_bound(resource_failures_, after, {}, &ResourceFailureEntry::sequence);

    while (log_it != logs_.end() || res_it != resource_failures_.end()) {
        const bool take_log = res_it == resource_failures_.end() ||
            (log_it != logs_.end() && log_it->sequence < res_it->sequence);
        if (take_log) {
            if (page.logs.size() >= max_items) break;
            page.next_cursor = log_it->sequence;
            page.logs.push_back(*log_it);
            ++log_it;
        } else {
            if (page.resource_failures.size() >= max_items) break;
            page.next_cursor = res_it->sequence;
            page.resource_failures.push_back(*res_it);
            ++res_it;
        }
    }

    page.has_more = (log_it != logs_.end()) || (res_it != resource_failures_.end());
    page.bgm_history.assign(bgm_history_.begin(), bgm_history_.end());
    return page;
}

}  // namespace ark
