#pragma once

#include "il2cpp.h"
#include <array>
#include <map>
#include <optional>
#include <set>
#include <tuple>

namespace ark {

// 观察层只持有本场数据副本，原版对象仅在 Unity 回调内使用。
class BattleInspection {
public:
    using Action = std::tuple<int, int, int, int>;
    enum class Table { None, Attributes, Route };
    struct Row {
        std::string text;
        std::string enemy_id;
        std::array<std::string, 3> columns{};
        Table table = Table::None;
        bool heading = false;
        bool operator==(const Row&) const = default;
    };
    struct View { std::string heading; std::vector<Row> rows; };
    using AttributeValues = std::array<std::optional<float>, 10>;
    struct Frame {
        std::uint32_t number;
        float elapsed_seconds;
        bool paused;
        int wave_count;
        std::optional<int> active_wave;
    };
    struct UnitState {
        int collection_index;
        std::uint32_t uid;
        std::string id;
        float hp;
        float max_hp;
    };
    struct UnitPage {
        std::uint32_t frame;
        int total;
        std::optional<int> next_offset;
        std::vector<UnitState> units;
    };
    struct UnitDetail {
        UnitState unit;
        AttributeValues attributes{};
        AttributeValues baseline{};
    };
    struct UnitDetailsPage {
        std::uint32_t frame;
        int total;
        std::optional<int> next_offset;
        std::vector<UnitDetail> units;
    };
    struct SpawnState {
        int wave;
        int group;
        std::string enemy_id;
        std::string enemy_name;
        float offset_seconds;
        int count;
        unsigned spawned;
        bool random;
    };
    struct WaveSchedule {
        std::uint32_t frame;
        float elapsed_seconds;
        std::optional<int> active_wave;
        std::vector<SpawnState> spawns;
    };
    void Reset(std::uint64_t session = 0);
    std::optional<int> WaveStarted(il2cpp::Runtime&, il2cpp::Object* controller, il2cpp::Object* wave);
    static std::uint32_t FrameNumber(il2cpp::Runtime&);
    static std::uint32_t UnitIdentity(il2cpp::Runtime&, il2cpp::Object* unit);
    Frame ReadFrame(il2cpp::Runtime&, il2cpp::Object* controller) const;
    UnitPage ReadUnits(il2cpp::Runtime&, il2cpp::Object* controller, bool character, int offset) const;
    UnitDetailsPage ReadUnitDetails(il2cpp::Runtime&, il2cpp::Object* controller, bool character, int offset) const;
    WaveSchedule ReadWaveSchedule(il2cpp::Runtime&, il2cpp::Object* controller) const;
    void QueueAdvanced(il2cpp::Runtime&, il2cpp::Object* queue, bool yielded);
    void QueueWaitTick(il2cpp::Runtime&, il2cpp::Object* wait, bool yielded);
    void EnemySpawned(il2cpp::Runtime&, il2cpp::Object* enemy);
    void CaptureInputBaselines(il2cpp::Runtime&, il2cpp::Object* input, il2cpp::Object* original_level);
    std::optional<AttributeValues> BaselineFor(il2cpp::Runtime&, il2cpp::Object* data, bool enemy) const;
    void RememberBaseline(il2cpp::Runtime&, il2cpp::Object* unit, const AttributeValues&);
    void CheckpointAdvanced(il2cpp::Runtime&, il2cpp::Object* cursor, int previous);
    void EnemyDisappeared(il2cpp::Runtime&, il2cpp::Object* enemy);
    void EnemyBorn(il2cpp::Runtime&, il2cpp::Object* enemy);
    void EnemyReachedExit(il2cpp::Runtime&, il2cpp::Object* enemy);
    void SampleEnemies(il2cpp::Runtime&, il2cpp::Object* controller);
    void ReadTargets(il2cpp::Runtime&, il2cpp::Object* controller);
    bool Hit(float x, float y) const;
    void Select(float x, float y);
    void ClearSelection();
    bool HasSelection() const { return selected_.has_value(); }
    View Unit(il2cpp::Runtime&, il2cpp::Object* controller);
    View Waves(il2cpp::Runtime&, il2cpp::Object* controller);
    std::uint64_t Session() const { return session_; }

private:
    struct UnitId {
        bool friendly;
        std::uint32_t uid;
        auto operator<=>(const UnitId&) const = default;
    };
    struct Target { UnitId id; float x; float y; float radius; std::string name; };
    struct Spawn { unsigned count = 0; };
    struct QueueWait { std::uintptr_t queue; Action action; unsigned frame; std::optional<float> remaining; };
    enum class PhaseKind { Move, Wait, Disappear };
    struct Phase { PhaseKind kind; float started; std::optional<float> ended; };
    struct EnemyTrace { std::uintptr_t route = 0; std::vector<Phase> phases; };
    void RecordPhase(il2cpp::Runtime&, il2cpp::Object* enemy, PhaseKind kind, bool finish = false);
    void AppendRoute(il2cpp::Runtime&, il2cpp::Object* enemy, std::vector<Row>& rows);
    std::uint64_t session_ = 0;
    std::map<Action, Spawn> spawned_;
    std::set<std::uint32_t> enemies_;
    unsigned extra_ = 0;
    int active_wave_ = -1;
    std::map<std::uintptr_t, QueueWait> waits_;
    std::vector<Target> targets_;
    std::vector<Target> overlapping_;
    std::optional<UnitId> selected_;
    std::map<std::uint32_t, EnemyTrace> traces_;
    unsigned sample_frame_ = 0;
    std::map<std::uint32_t, AttributeValues> baselines_;
    std::map<std::string, AttributeValues> enemy_baselines_;
    std::map<std::string, std::string> prepared_enemy_names_;
    std::map<std::uint32_t, AttributeValues> character_baselines_;
    std::map<std::string, AttributeValues> roster_baselines_;
    struct PreparedSpawn { int fragment; std::string enemy_id; float delay; int count; bool random; };
    std::vector<std::vector<PreparedSpawn>> prepared_waves_;
};
}  // namespace ark
