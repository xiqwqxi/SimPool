> SimPool fork (2026-12-25). See [changes and credits](NOTICE) and [SimPool setup](../../README.md).

# ArkRogue

> 本目录是 AKMW 维护的改造版，基于[上游 3c442ba](https://github.com/seeastar/arkrogue/tree/3c442ba9e11a6f2afc1a72848f3b722bb4819cbd)。SimPool 使用这里的[原生 Player](src/arkrogue/player/native/) 和[实验驱动](src/arkrogue/experiments/)。请按 [SimPool 构建说明](../../docs/BUILD.md) 构建。下文保留上游挑战模式工具的说明。

ArkRogue 在 Windows x64 上用独立 Player 离线运行单场战斗，当前支持主题 6。项目面向固定输入条件（编队、练度、藏品与初始状态），用于探究与验证单关的低配通关方案、打法复盘与操作边界。用 `serve` 打开一次战斗窗口，再用 `start` 逐场提交同一主题的关卡，可手动验证或只读观察。

[English](README.en.md) · [浏览器界面](docs/guide/web-ui.md) · [两场快速上手](docs/guide/getting-started.md) · [客户端兼容性](docs/guide/client-compatibility.md) · [战斗配置](docs/guide/battle-spec.md) · [文档导航](docs/README.md)

> [!NOTE]
> **运行边界与安全说明**
> - **只读客户端**：仅以只读方式读取本机游戏客户端文件与注册表键位偏好，绝不修改官方客户端目录。
> - **不碰官方进程与内存**：在独立 Player 进程中离线运行单场战斗，不注入、不附加、不读写任何运行中的官方游戏进程或内存。
> - **不碰账号与网络进度**：无需登录游戏账号，不连接官方游戏服务器，也不会读写或影响任何官方账号进度。
> - **数据隔离**：提取的材料副本、缓存与战斗记录均写入本项目独立的数据目录。

## 使用浏览器界面

ArkRogue 内置零依赖的本机浏览器配置界面，支持可视化手选关卡、角色练度、分队、藏品与主题参数，提供实时校验、常驻战斗窗口启停以及标准 JSON 配置的导入导出。

准备已完成热更新的本机 PC 客户端和 Microsoft Visual C++ x64 运行组件，解压 [Windows x64 便携包](https://github.com/seeastar/arkrogue/releases/tag/v0.1.0-alpha.3) 后先执行一次 `./arkrogue.cmd setup`，再双击 `arkrogue-ui.cmd` 或运行 `./arkrogue.cmd ui` 即可在浏览器中打开。详细说明见 [浏览器配置界面](docs/guide/web-ui.md)。



## 开始一场常驻会话

如果偏好直接通过命令行操作，在便携包目录打开 PowerShell，逐步执行：

~~~powershell
./arkrogue.cmd setup
./arkrogue.cmd serve --detach
./arkrogue.cmd session status --json
~~~

`setup` 默认探测各支持渠道的常见安装目录。有自定义数据目录的用户应始终沿用原来的 `--state`。记下 `listening` 输出的 Player PID，等状态名 `state_name` 为 `EnvironmentReady` 再提交第一场：

~~~powershell
./arkrogue.cmd start examples/rogue6-normal.json
./arkrogue.cmd session status --json
~~~

`Running` 表示已开战。在独立窗口操作；本场结束并回到 `EnvironmentReady` 后，用同一个 `start` 命令换一份配置即可切关。全部打完用 `./arkrogue.cmd session quit` 退出。只打一场、不保留会话，可在没有常驻会话时改用 `./arkrogue.cmd run examples/rogue6-normal.json`。

## 查询可用参数与编写配置

用 `./arkrogue.cmd catalog topics` 查询可用主题，再用 `./arkrogue.cmd catalog topic --json` 查看主题 Schema、字段说明和扩展目录类别。主题 6 可用 `catalog exploration` 查询探索参数，用 `catalog scraps` 查询零件。只有一个可用主题时可以省略 `--topic`。

~~~powershell
./arkrogue.cmd catalog stages --query 猎犬病原
./arkrogue.cmd catalog stage ro6_n_1_2
./arkrogue.cmd catalog operators --query 维什戴尔
./arkrogue.cmd catalog relics
./arkrogue.cmd catalog squads
./arkrogue.cmd draft --stage ro6_n_1_2 --op 维什戴尔:3 --out battle.json --validate
./arkrogue.cmd validate battle.json
~~~

查询目录后，用 `draft` 生成并校验初稿。手动编辑 `battle.json` 后，再用 `validate` 检查生效配置。[战斗配置](docs/guide/battle-spec.md) · [命令手册](docs/guide/cli.md)

## 接入自己的工具

- [接入本地 UI](docs/integration/automation.md#自己做上层-ui)：桌面程序或网页的同机后端可以用 CLI 查目录、校验配置、启动战斗和显示状态。
- [安装 AI Skill](docs/integration/automation.md#安装-ai-skill)：让 AI 按实际目录填配置。例如：「用维什戴尔三技能打 `ro6_n_1_2`。只生成并校验配置，关键缺项先问我，不要开战。」
- [实验性作战轴](docs/development/battle-axis.md)用于独立验证预编的部署序列。

命令名为 `arkrogue`，简写为 `arkr`。CLI 也接受冻结的单场输入 `arkrogue-battle-input-v1`。项目仅覆盖单场挑战，不包含完整肉鸽探索、主线或其他玩法；界面通过本机浏览器提供，不附带独立桌面客户端。[Player 接口](docs/integration/protocol-v1.md) · [规格定义](schemas/cli/battle-spec.schema.json) · [架构](ARCHITECTURE.md)

## 从源码构建

需要 Python 3.12、Windows x64 MSVC、Windows SDK 和 MinHook 1.3.4。LZ4AK 解码器另需 Rust 的 Windows MSVC 工具链。

~~~powershell
python -m pip install --no-deps -r src/arkrogue/release/requirements.lock
python -m pip install --no-deps -e .
powershell.exe -NoProfile -File ./src/arkrogue/player/native/build.ps1 -MinHookDir "<minhook-1.3.4 目录>"
powershell.exe -NoProfile -File ./src/arkrogue/materials/formats/build_lz4ak.ps1
python -m arkrogue catalog topics
~~~

默认从 `.local/installation/minhook/minhook-1.3.4` 读取 MinHook 源码，使用默认路径时可省略 `-MinHookDir`。便携包中可使用 `dependencies/sources/minhook-1.3.4`。默认输出为 `.local/installation/player/ArkRoguePlayer.exe`，可用 `-Python` 与 `-OutputDir` 分别指定 Python 解释器和输出目录。完整便携包和材料读取依赖准备方式见[构建说明](docs/development/build-and-release.md)。

## 许可与声明

本项目自有代码采用 **AGPL-3.0-or-later**，并附带 AGPL 第 7 条附加许可，详见 [LICENSE](LICENSE)、[NOTICE](NOTICE) 与 [THIRD_PARTY.md](THIRD_PARTY.md)。

本项目是免费的非官方社区研究工具，维护者不通过项目开展商业运营。该组件用于验证固定条件下的单关打法，不提供完整的局外探索与构筑流程。

本仓库及发布包不包含游戏客户端、游戏资源或数据快照。请仅使用合法获取的客户端，勿分发本地提取的游戏数据。本项目许可仅覆盖自有代码，不授予任何与游戏或 Unity 相关的权利；任何结合游戏内容进行的商业使用或违反权利人条款的行为，须由使用者自行承担全部责任。权利人如有移除或合规相关请求，请通过 [GitHub Issues](https://github.com/seeastar/arkrogue/issues) 或 [NOTICE](NOTICE) 中的渠道联系维护者核查处理。
