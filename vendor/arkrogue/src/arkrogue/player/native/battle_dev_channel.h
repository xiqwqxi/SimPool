#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <cstdint>
#include <memory>
#include <optional>

namespace ark::il2cpp {
class Runtime;
struct Object;
}  // namespace ark::il2cpp

namespace ark {

class BattleDiagnostics;
class BattleStartup;

// 仅在显式开启 --enable-battle-commands 或 --enable-diagnostics 时激活的开发态命名管道通道。
// 服务 \\.\pipe\ArkRogueDev.<pid>（仅本机客户端），输入上限 16 KiB，输出上限 128 KiB。
class BattleDevChannel final {
public:
    BattleDevChannel();
    ~BattleDevChannel();
    BattleDevChannel(const BattleDevChannel&) = delete;
    BattleDevChannel& operator=(const BattleDevChannel&) = delete;

    void Configure(bool enable_commands, bool enable_diagnostics);
    bool Enabled() const noexcept;
    bool CommandsEnabled() const noexcept;
    unsigned StepBatch() const noexcept;
    bool Holding(const BattleStartup& battle) const noexcept;
    bool StepReplyReady(const BattleStartup& battle) const noexcept;
    bool MeasuringScreenFrame(const BattleStartup& battle) const noexcept;
    bool CanContinueBatch() const noexcept;
    bool WaitForInput(HANDLE timeout) const noexcept;
    bool WaitingForOpening(const BattleStartup& battle, il2cpp::Runtime& runtime, il2cpp::Object* controller) const;
    bool DiagnosticsEnabled() const noexcept;

    // 在 Unity 主线程 OnSplashUpdate 调用：处理管道请求并检查提前终局以清理 step 状态。
    void Tick(BattleStartup& battle, il2cpp::Runtime& runtime,
              const BattleDiagnostics& diagnostics, HANDLE log);

    // 在 BattleController::FixedUpdate 原版逻辑返回后调用：若达到 step 目标则立即重暂停。
    void OnBattleFixedUpdate(const BattleStartup& battle, il2cpp::Runtime& runtime, il2cpp::Object* controller);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace ark
