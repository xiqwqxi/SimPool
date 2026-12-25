#pragma once

#include "../../src/arkrogue/player/native/il2cpp.h"

#include <filesystem>
#include <memory>
#include <optional>

namespace ark {
class BattleStartup;

// 仅供开发构建执行一例有限集成检查，正常 Player 不编译此文件。
class OperationVerification final {
public:
    OperationVerification();
    ~OperationVerification();
    std::optional<std::int32_t> Tick(il2cpp::Runtime& runtime, BattleStartup& battle, HANDLE log,
                                     const std::filesystem::path& configuration);
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
}  // namespace ark
