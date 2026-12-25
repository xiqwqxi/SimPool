#pragma once

#include <cstdint>
#include <memory>

#include "il2cpp.h"

namespace ark {
class BattleInspection;
class BattleStartup;

// Collect and serve read-only observations on the Unity thread.
class PlayerObservation final {
public:
    PlayerObservation();
    ~PlayerObservation();
    void Tick(BattleStartup&, il2cpp::Runtime&, const BattleInspection&, HANDLE log);
    void WaveStarted(std::uint64_t session, il2cpp::Runtime&, int wave) noexcept;
    void EnemyBorn(std::uint64_t session, il2cpp::Runtime&, il2cpp::Object* enemy) noexcept;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
}  // namespace ark
