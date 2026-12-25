#pragma once

#include "il2cpp.h"

#include <memory>

namespace ark {
class BattleStartup;

// Unity 主线程轮询本机命令，不把原版对象指针或游戏操作暴露给其他进程。
class SessionControl final {
public:
    SessionControl();
    ~SessionControl();
    bool Tick(BattleStartup& battle, HANDLE log);
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
}  // namespace ark
