#pragma once

#include "protocol.h"
#include <cstdint>
#include <memory>
#include <optional>
#include <filesystem>
#include <string_view>

namespace ark::il2cpp {
class Runtime;
struct Object;
struct Method;
}

namespace ark {
struct BattleConfiguration;



// 常驻战斗入口。所有方法必须由同一 Unity 主线程调用。
// data_directory 是已准备的 ArkRoguePlayer_Data，所有资源读取均留在原版加载器内。
class BattleStartup final {
public:
    explicit BattleStartup(void* log = nullptr);
    ~BattleStartup();
    BattleStartup(const BattleStartup&) = delete;
    BattleStartup& operator=(const BattleStartup&) = delete;

    // configuration_path 为空时仅初始化公共环境，等待首场准备记录。
    void Begin(il2cpp::Runtime& runtime, std::string_view data_directory,
               const std::filesystem::path& configuration_path,
               const std::filesystem::path& records_directory);
    void Tick();
    void WakeForControl() noexcept;
    il2cpp::Object* InspectionFont() const;
    il2cpp::Object* InspectionInput() const;
    il2cpp::Object* InspectionOriginalLevel() const;
    il2cpp::Object* ObservedController() const noexcept;
    static bool ScreenEventPosesRequested() noexcept;
    bool ClientClock() const noexcept;
    void MarkScreenPoseHook() noexcept;
    bool ScreenEventPosesActive() const noexcept;
    std::optional<std::int32_t> ObservedInputSeed();
    void BeforeScoutFrame(il2cpp::Object* controller) noexcept;
    void ObserveScoutSpawn(il2cpp::Object* enemy) noexcept;
    void ObserveScoutExit(il2cpp::Object* controller, il2cpp::Object* enemy, bool before) noexcept;
    il2cpp::Object* ScreenSweep(il2cpp::Object* (*start)(const il2cpp::Method*), const il2cpp::Method* method);
    std::optional<std::uint32_t> FirstExperimentExit() const noexcept;
    bool ExperimentUnitLeft(std::string_view id) const noexcept;
    void ObserveExperimentFrame(il2cpp::Object* controller) noexcept;
    void ObserveExperimentEnemy(il2cpp::Object* enemy, std::string_view event) noexcept;
    std::optional<std::int64_t> ExperimentHpBefore(il2cpp::Object* entity) noexcept;
    void ObserveExperimentHp(il2cpp::Object* entity, std::int64_t before, std::int64_t requested) noexcept;
    void ObserveExperimentWave(int wave) noexcept;
    std::string ExperimentRewind(std::string_view operation);
    il2cpp::Object* CreateInspectionUi(std::string_view source);
    // 在原版 StormManager.Init 的热修复分派前写入风向，不替换官方 Lua 委托。
    bool PopulateOpeningWind(il2cpp::Object* system);
    // 重开只接受已完成原版终局演出的 Finished；清理在后续 Update 执行。
    bool Restart();
    // 仅无会话的 EnvironmentReady 可用；可提交已准备的新场，空路径复用当前配置。
    bool Start(const std::filesystem::path& prepared_battle = {});
    bool ExtendResources(const std::filesystem::path& record);
    // 主动结束不伪造胜负；自然终局仍须等待演出完成。
    bool End();
    // Unity 主线程确认当前可交互的原版失败面板。
    bool ConfirmFailure();
    using DuelConfirmCallback = void (*)(il2cpp::Object*, const il2cpp::Method*);
    void OnDuelSelectionConfirmed(il2cpp::Object* mode, const il2cpp::Method* method,
                                  DuelConfirmCallback original);
    std::string_view ReplayDuelSelection(il2cpp::Object* controller);
    // Observation and the explicit continue/stop decision for the isolated axis attempt.
    bool ObserveAxisTick(il2cpp::Object* controller, bool before_tick) noexcept;
    void RecordAxisSpawn(il2cpp::Object* controller, std::uint32_t card_uid, std::int32_t direction,
                         bool spawned, std::uint32_t consumed_frame) noexcept;
    bool AxisOwnsBattleInputs() const noexcept;
    std::uint64_t SessionNumber() const noexcept;
    bool PresentationComplete() const noexcept;
    bool FailureConfirmationReady() const noexcept;
    bool EnvironmentReady() const noexcept;
    const BattleConfiguration& Configuration() const noexcept;
    std::string_view LastRequestError() const noexcept;
    std::string_view LastRecordPath() const noexcept;
    std::uint64_t LastRecordedSession() const noexcept;
    std::string_view LastRecordedOutcome() const noexcept;
    std::string_view RecordDecision() const noexcept;
    std::string_view RecordError() const noexcept;
    std::string_view OperationRecordPath() const noexcept;
    bool DecideRecord(bool save);
    // 必须在 IL2CPP domain 关闭前调用，释放本接入持有的托管根。
    void Shutdown();

    BattleStartupState State() const noexcept;
    std::string_view LastStep() const noexcept;
    std::string_view LastError() const noexcept;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace ark
