# SimPool

SimPool 使用本机安装的游戏客户端，在 Windows 上离线模拟战斗。输入一份 JSON 操作轴，就可以看单局结果、并行筛选一批变体，或把候选胜局交给普通 Player 独立复跑。支持命令行、JSONL 和 Python。

**[下载 0.1.5 源码](https://github.com/xiqwqxi/SimPool/archive/refs/tags/v0.1.5.zip)** · [原生 Player](https://github.com/xiqwqxi/SimPool/releases/tag/v0.1.5) · [批量接口](docs/API.md) · [AI 操作说明](AGENTS.md) · [源码构建](docs/BUILD.md)

**升级到 0.1.5** 请在新目录准备源码并重新执行 `setup`。普通关的默认筛选与独立复核现在共用对齐时钟，保留确定性和批量推进。特殊关沿用原有逻辑。旧任务可以用 `verify` 审计，续跑请保留原安装目录并使用原版本。用新版复跑时请新建任务。

## 第一次跑

准备 Windows x64、[Microsoft Visual C++ x64 运行库](https://aka.ms/vs/17/release/vc_redist.x64.exe) 和兼容的 Windows 游戏客户端（中国大陆版）。建议使用本地 NTFS 短路径，例如 `D:\SimPool`。无需另装 Python 或编译器。

1. 下载源码并解压，或用 Git 克隆仓库。在 `sim.cmd` 所在目录打开 PowerShell。
2. 把下方目录换成游戏安装目录，确认其中有 `GameAssembly.dll` 和以 `_Data` 结尾的数据文件夹。可以关闭官方游戏，不用登录。
3. 运行以下命令。首次准备要导入本地材料、建立索引并静音启动一次独立 Player，可能需要几分钟。

```powershell
.\sim.cmd setup --client "D:\Games\GameClient"
.\sim.cmd doctor
.\sim.cmd demo
```

`doctor` 的 `ok` 为 `true` 表示配置和文件检查通过。`demo` 会完整跑一局 [1-7 示例](examples/1-7.json)，返回 `job` 路径、`finished` 和 `counts`。例如，`"counts": {"won": 1}` 表示筛选得到一局胜利。拿到结果后可用 `.\sim.cmd stats <job路径>` 查看耗时。

仓库和 Player 均不含游戏程序、资源、关卡表、账号、战斗存档或 Unity 运行时。首次运行会从 [0.1.2 归档](https://github.com/xiqwqxi/SimPool/releases/tag/v0.1.2) 提取固定的 Python 环境和依赖，用 [0.1.5 的 Player](https://github.com/xiqwqxi/SimPool/releases/download/v0.1.5/ArkRoguePlayer.exe) 替换其中的旧程序，核对摘要后安装。`setup` 还会按需下载[空白 Unity 运行包](https://github.com/seeastar/arkrogue/releases/download/unity-runtime-v1/arkrogue-unity-runtime-2021.3.39f1-windows-x86_64.zip)，核对[固定摘要](vendor/arkrogue/src/arkrogue/release/profile.json)。

离线安装时，提前把 0.1.2 归档内的 `runtime.zip` 和 0.1.5 的 `ArkRoguePlayer.exe` 放在 `sim.cmd` 旁。用下面的命令指定空白 Unity 运行包。

```powershell
.\sim.cmd setup --client "D:\Games\GameClient" --unity-runtime "D:\Downloads\unity.zip" --no-download
```

`--no-download` 控制 Unity 准备阶段。无需改动游戏安装目录。

## 写一条轴

```powershell
.\sim.cmd stages 7-18
.\sim.cmd start examples/1-7.json --out runs/first --confirm
.\sim.cmd results runs/first --output runs/first.jsonl
.\sim.cmd verify runs/first
```

复制 `examples/1-7.json` 后再修改。普通关使用 `stages` 返回的 `id`，普通 7-18 对应 `main_07-16`。`operators` 描述角色和练度，`actions` 按战斗帧 `at` 发出 `deploy`、`skill`、`retreat`。部署要给出 `row`、`col` 和 `dir`。关卡改变时要重新选格和校准费用、技能时机。

- `start` 默认输出摘要。每个新任务使用独立的 `--out`。`--record full` 额外保留帧记录，占用更多磁盘。
- 普通关查看单局回执中的 `standard.aligned_clock=true` 和 `standard.deterministic=true`。需要对照出怪、攻击顺序或复活时序时，用相同输入在新任务中加 `--client-clock --record full`，让 Unity 单步推进。详见[客户端时钟](docs/API.md#客户端时钟)。
- `won` 是筛选胜局。`--confirm` 在筛选结束后用普通 Player 复跑，复核结果在 `confirmation/index.json`。`confirmed` 表示离线独立复现。游戏版本、种子、批量步进和模式都可能影响结果，实机复现仍需验证。
- 常用入口有 `.\sim.cmd start --help`、`.\sim.cmd sim --help` 和 `.\sim.cmd arkrogue --help`。相对路径以 `sim.cmd` 所在目录为准。

## 同帧部署、技能与撤退

将多条部署的 `at` 写成同一帧，执行顺序就是数组顺序。末尾可以再接一次已就绪的技能。下面的[第 7 帧示例](examples/same-frame.json)会先部署角色，再放置刚解锁的装置，最后开启技能。编队中的第二名角色提供初始技力。

```powershell
.\sim.cmd start examples/same-frame.json --out runs/held --horizon 18 --stream
```

在已验证的客户端上，这个短测试会在第 18 帧主动停止，`status` 为 `horizon`。查看 `actions` 中的三条回执，`applied_frame` 均应为 `7`，`effect` 依次为 `landed`、`landed` 和 `skill_state`。详见[同帧操作规则](docs/API.md#同帧操作)。

[同格替换示例](examples/same-frame-refund.json) 在第 170 帧连续撤退、部署六次。原生逻辑逐步计算费用和部署位。用下面的命令对照六种步长，默认只保留一份报告。

```powershell
.\sim.cmd python tools/compare_steps.py examples/same-frame-refund.json --out runs/check-steps --horizon 184
```

报告中的 `ok` 只表示本次各步长结果一致且动作均有见证。对照客户端时先确认[事件采样时点](docs/API.md#推进步长与精度对照)。

## 并行、提前停止和恢复

先关闭当前模拟任务，再增加槽位。`--workers` 是总数。每个槽位独立启动一个 Player，只有同时跑多局时才需要多个槽位。先试 2 个，再根据 `stats`、CPU 和内存占用调整。

```powershell
.\sim.cmd setup --client "D:\Games\GameClient" --workers 2 --workers-only
.\sim.cmd python examples/batch.py --count 8 --workers 2 --out runs/sweep --confirm --confirm-limit 1
.\sim.cmd stats runs/sweep
```

运行中可从另一个窗口执行 `.\sim.cmd stop runs/sweep`，等已领取的单局结束。之后用 `.\sim.cmd resume runs/sweep --workers 2 --confirm` 继续。单局提前停止、失败重试、批量输入和常驻 Python 调用见 [API 指南](docs/API.md)。

## 适用范围与排查

| 情况 | 处理方式 |
| --- | --- |
| 客户端版本不匹配 | 查看[兼容性配置](vendor/arkrogue/src/arkrogue/materials/compatibility.json)。新资源版本可能需要适配。保留旧任务，用新目录重新准备，避免混用槽位。 |
| 找不到关卡 | 先执行 `stages 关卡编号 --include-unavailable`。静态筛选通过后还需要本地关卡资源、兼容角色和可执行的战斗规则。 |
| 特殊关卡或赛季挑战 | 支持带词条的关卡。选择挑战节点需要相应赛季资料，`crisis_dir` 可在 `.akmw.local/arkrogue.json` 指向本地资料目录。普通关不需要这些资料。 |
| 想从中途继续 | `resume` 恢复批任务。`save/restore` 通过重放前缀复建状态。`fork` 是同会话实验功能，使用独立对照核验，不保证任意帧快照。 |
| Player 无法启动 | 核对 x64 运行库、静音验证、可写目录和版本。先用单槽 `demo`，查看本地 `worker.log`，避免反复重试。 |
| 下载或 PowerShell 被拦截 | 检查来源、ZIP 摘要和本机执行策略。可使用已验证的本地包，按所在环境的规则运行。 |

本地文件留在 `vendor/arkrogue/.local/`、`.akmw.local/` 和 `runs/`。不要公开这些目录或把使用过的工作目录整个打包。报告问题时只附脱敏的命令、版本、状态、末帧和错误摘要。

## 来源和许可

SimPool 由修改版 [ArkRogue](https://github.com/seeastar/arkrogue) 组成。驱动沿用 [MITNC-1.0](LICENSE)。ArkRogue 保留 [AGPL-3.0-or-later](vendor/arkrogue/LICENSE) 和[附加许可](vendor/arkrogue/NOTICE)。[各组件来源与声明](THIRD_PARTY.md)。

本项目为非官方社区工具。游戏、商标和相关内容归各自权利人所有，请使用自己有权使用的本地客户端。
