# 战斗存档与重放接口的离线核对

当前材料中，尚未找到能把特殊关卡 7-18 或 H11-1 的运行中战斗完整导出、回到任意帧，或在同一运行环境中复制一份战斗世界的原生接口。选择分支时仍要预算重跑前缀的时间。

[实验检查点](../src/arkrogue/experiments/checkpoint.py)在暂停且无待执行操作时保存第 N 帧之前的输入和观测摘要。恢复时新局先执行 `at < N` 的操作，核验通过再接入后缀。即使可见单位、费用等字段吻合，摘要也无法证明未采集的随机流、协程和内部队列相同。

## 复查声明

在仓库根目录运行。只读本机固定材料，输出 JSON 到终端。

```powershell
$versions = Get-Content -Raw -Encoding utf8 .local/game-versions.json | ConvertFrom-Json
$directory = $versions.installed.($versions.active).directory
$files = @(Get-ChildItem -Path ".local/materials/$directory/client/*_Data/il2cpp_data/Metadata/global-metadata.dat" -File)
if ($files.Count -ne 1) { throw "Expected one metadata file in the selected client." }
$metadata = $files[0].FullName
python -B tools/audit_battle_state.py $metadata
python -B tools/audit_battle_state.py $metadata --match 'ReplayController|LoadAutoReplayGame|ResetAll|TakeSnapshotAsHashCode|SchedulerSnapshot|AIRLBridge'
```

[工具](audit_battle_state.py)检查 IL2CPP v29 元数据声明。匹配类型时列出其全部方法和非热更字段，匹配成员时只列出命中的项。`?` 表示类型只靠这张表无法确定。工具不执行客户端，也不分析方法体。

本次复核的元数据 SHA-256 为 `b441c2bcee7b8fd309894239156ebff019d36cf76180901f45a8a231e99b0084`，`Torappu.Battle` 下含 6,435 个类型和 45,903 个方法，含嵌套类型。另行静态检查了相同材料中 `GameAssembly.dll` 的直接调用，SHA-256 为 `814b3bc4344cc46df5d1e0b5817acb41510f46d22e611c509688e9829e660c81`。以下列出识别到的原生路径。动态分派和热更新可能改变行为，本次没有启动游戏验证。

## 如何判读

| 候选 | 已核对的内容 | 限制 |
|---|---|---|
| `BattleController.LoadAutoReplayGame` | 原生路径依次调用 `_PreLoadGameInternal`、`ResetAll`、构造 `ReplayController` 和 `_LoadGameInternal`。`BattleLogger.Journal` 包含 metadata、squad、logs、randomSeed、runeList | 以关卡和日志重建开局。[Player 绑定](../src/arkrogue/player/native/battle_record.inl)也将日志放入 `autoBattleJournal` |
| `ReplayController.Tick` | `_UpdatePlayerOrReplayInput` 读取固定游戏时间，交给 `Tick`。`_TryExecuteOperation` 有部署、撤退和触发技能的路径 | 该类 8 个方法中没有寻帧、倒放或导入世界的入口。`Cancel` 可取消自动重放 |
| `TakeSnapshotAsHashCode` | 读取生命、费用、部署上限、击杀等信息，`_LogSnapshot` 接收单个 `UInt32` | 只有摘要，无法从返回值重建实体 |
| `Context._DuplicateAll`、`Scheduler.TakeSnapshot` | 前者调用 `Context.TakeSnapshot`，保留动作的来源、目标、技能、投射物等 10 项。后者只有波次、片段、动作开始时间与地图层 | 两者都只覆盖局部上下文。`BattlePlayerData.Duplicate` 复制的是角色与召唤物等玩家数据 |
| `ArkBattleSnapshotBuilder`、`SandboxV3BattleSaveManager`、`RoguelikeBattleSnapshot` | 分别涉及对局名单与部署数据、房间和跨日经营等模式数据、`actionKill` 字段 | 没有发现面向特殊关卡的通用还原入口 |
| `AIRLBridge` | `RestartGame` 会设入场参数并调用 `GameFlowController.StartScene`。`ManualFrameTickImp` 组装本帧操作，`BattleController.ManualFrameTick` 有送入操作队列、调用 `OnTick` 的路径 | [Player 的 PopulateGameMode](../src/arkrogue/player/native/battle.cpp) 显式设置 `allowManualTick=false`。训练接口能否用于当前模式，逐帧结果能否与现有路径对齐，仍待验证 |
