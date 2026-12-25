# 快速上手：在同一窗口连续打两场

下面用便携包自带的两份主题 6 配置，在一个独立 Player 中开战、切关并退出。需要 Windows x64、Microsoft Visual C++ x64 运行组件和已经完成官方热更新的兼容 PC 客户端。在解压后的便携包目录打开 PowerShell，按下面的检查点逐段执行。源码用户先看[构建说明](../development/build-and-release.md)。

## 1. 首次准备，确认数据目录

```powershell
./arkrogue.cmd setup
./arkrogue.cmd status --json
```

`setup` 会探测客户端并准备材料和 Unity 运行环境，不需要默认填写 `--client`。在 `status` 输出中，`state` 是实际数据目录，`material_version` 是已启用的材料版本，`unity_ready` 表示 Unity 运行时是否就绪。已准备过的用户可以直接用 `status --json` 检查原目录，不必每次启动都重新 `setup`。如果以前用 `--state` 指定了目录，给本页所有命令传入同一个原有目录；不要为了照抄示例新建一份。

找不到客户端、要选择另一服、版本不匹配，或需离线导入 Unity 运行包时，见[客户端兼容与准备](client-compatibility.md)。

## 2. 启动常驻 Player

```powershell
./arkrogue.cmd serve --detach
./arkrogue.cmd session status --json
```

后台就绪后，`serve` 输出 `listening` 事件并返回终端。记下 `pid`（Player 进程）和 `log`（后台日志路径），会话本身继续运行。重复执行 `session status --json`，看到 `state_name` 为 `EnvironmentReady`、`pid` 与刚才相同，再提交。全局 `status --json` 的 `sessions` 适合发现会话；要看实时状态用 `session status`。

## 3. 提交第一场，结束后等待清理

```powershell
./arkrogue.cmd start examples/rogue6-normal.json
./arkrogue.cmd session status --json
```

`start` 返回 `accepted` 只表示受理。重复查状态，等这一场进入 `Running` 后再在独立窗口手操。想观察当前战况，用 `./arkrogue.cmd observe snapshot --json`。手操和只读观察均不需要 `--enable-control`。

可以等本场自然结算；若启动时用了 `--review-result`，按窗口提示确认。想在进行中提前结束时，执行 `./arkrogue.cmd session end`。如果已经结束，不必再发 `end`。用 `./arkrogue.cmd session status --json` 等清理完成：即使已看到结算或 `Finished`，也要等到 `EnvironmentReady` 才能切关。

## 4. 在同一进程提交第二场，然后退出

```powershell
./arkrogue.cmd start examples/rogue6-box-special.json
./arkrogue.cmd session status --json
```

等第二场进入 `Running`，核对 `pid` 与第一场一致，即可继续在原窗口操作。最后执行：

```powershell
./arkrogue.cmd session quit
```

- **选择会话：** 当前数据目录只找到一个常驻会话时可省略 PID。要显式选择，使用 `start examples/rogue6-normal.json --pid <PID>` 或 `session --pid <PID> status --json`，将 `<PID>` 换成 `listening` 返回的数字。提交或结束请求超时时先查状态，不要立即重发。
- **切换主题或材料：** 一个常驻 Player 绑定一个主题，同主题才可连续切关。任何时候要重新 `setup`、换材料或启动另一会话，先退出占用同一数据目录的会话。需要程序主动下发战斗操作时，才在启动时加 `--enable-control`；见[自动化指南](../integration/automation.md)。
- **只打一场：** 没有常驻会话时，用 `./arkrogue.cmd run examples/rogue6-normal.json`。这种模式在归档战斗后退出，无需 `serve` 或 `start`。
- **自己配一场：** 用 `./arkrogue.cmd catalog stages` 查询当前材料可用的关卡，再按[规格说明](battle-spec.md)填写配置。提交前可运行 `./arkrogue.cmd validate examples/rogue6-normal.json --json`（替换成自己的文件）。也可[让 AI Skill 帮填](../integration/automation.md#安装-ai-skill)。

## 数据目录

`--state <目录>` 可放在子命令前或后，决定材料、缓存、运行目录和归档的位置。优先级：命令行 `--state` → 环境变量 `ARKROGUE_STATE_ROOT` → `settings.json` 的 `state_root` → 默认位置。便携包默认用 `%LOCALAPPDATA%/ArkRogue`，源码开发默认用仓库的 `.local/`。

- `ARKROGUE_PC_CLIENT`：未传 `--client` 时的首选客户端候选路径。
- `ARKROGUE_DEPENDENCIES`：指定预编译依赖目录（例如便携包的 `dependencies/`）。
- `ARKROGUE_SETTINGS_PATH`：指定 `settings.json` 的位置。

[命令手册与报错速查](cli.md) · [客户端版本与材料复用](client-compatibility.md)
