# 命令手册

所有命令支持 `--help`。在 PowerShell 中使用 `arkrogue.cmd` 或 `arkr.cmd`。

## 命令参数

### 全局参数

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--state <目录>` | 路径 | 见“数据目录” | 指定材料、缓存、运行目录和归档根目录，可放在子命令前或后 |

### 1. `setup` — 初始化客户端材料与运行环境

```powershell
arkrogue setup [--client <目录>] [--unity-runtime <目录或ZIP>] [--no-download]
```

| 参数 | 必填 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--client <目录>` | 否 | 路径 | 自动探测 | 指定官方 PC 客户端目录（须含 游戏主程序、二进制文件与元数据） |
| `--unity-runtime <路径>` | 否 | 路径 | 复用已校验缓存 | 导入本地空白 Unity `2021.3.39f1` Built Player 目录或归档 ZIP 并校验 SHA-256 |
| `--no-download` | 否 | 开关 | `false` | 禁止在缺少缓存时联网下载 Unity 运行包 |

已有安装若需要补齐新版目录，沿用原来的 `--state` 运行 `setup`，可从已有固定材料生成缺失的目录数据。不要仅因 ArkRogue 升级就另建 state。客户端探测与热更复用条件见[客户端与材料兼容](client-compatibility.md)。

### 2. `status`、`catalog` 与 `draft`

```powershell
arkrogue status [--json]
arkrogue catalog topics [--json]
arkrogue catalog topic [<主题编号>] --json
arkrogue catalog <类别> [--topic <主题编号>] [--query <关键词>] [--limit <条数>] [--json]
arkrogue catalog stage <关卡编号或名称> [--topic <主题编号>] [--full] [--json]
arkrogue draft --stage ro6_n_1_2 --op 维什戴尔:3 --out battle.json --validate
```

`status` 显示数据目录、启用的材料、Unity 运行时、已注册与已构建主题和常驻会话。它可以在初始化前运行。

`catalog topic` 返回主题 Schema、界面字段和扩展目录类别。`stages`、`stage`、`operators`、`relics`、`squads` 是通用类别。主题 6 还提供 `exploration` 和 `scraps`。只有一个可用主题时可以省略 `--topic`。查询公共角色目录不需要指定主题。

列表目录支持按编号、名称或说明匹配关键词。多个词须同时匹配，英文忽略大小写。`--limit` 在筛选后限制返回条数，分组目录按组限制。关卡详情中，`--full` 加入可读取的完整波次、路线和地图数据。

`draft` 接受以下参数，`run` 和 `start` 的快捷入口也使用同一组战斗参数。

| 参数 | 含义 |
| --- | --- |
| `--stage` | 必填，原版关卡编号或唯一普通难度名称 |
| `--op` | 至少填写一次，可使用 `角色:技能序号` |
| `--topic`、`--squad` | 主题编号与分队编号或名称 |
| `--relic` | 藏品编号或名称，可重复，可使用 `藏品:层数` |
| `--level`、`--mastery`、`--module`、`--trust` | 队伍默认练度。模组可填 `0`、`max` 或包含 `id` 和 `level` 的 JSON 对象 |
| `--seed` | 随机种子 |
| `--out` | 将生成的规格保存为文件，省略时输出规格 JSON |
| `--validate` | 追加战前校验。校验失败时退出码为 1 |
| `--json` | 与 `--validate` 合用时输出 `spec` 和 `validation` 两个字段 |

### 3. `validate` — 校验单场规格并预览生效摘要

```powershell
arkrogue validate <spec.json> [--json] [--strict]
```

| 参数 | 必填 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `spec` | 是 | 路径 | — | `arkrogue-spec-v1` 规格 JSON 文件路径 |
| `--json` | 否 | 开关 | `false` | 输出 `valid`、`errors`、`warnings`、`hints`、`summary`、`battle_input`。默认打印中文分级报告 |
| `--strict` | 否 | 开关 | `false` | 有生效警告时退出码为 `1`，并保留完整报告 |

`valid` 表示规格无阻断错误。脚本应使用 `--json` 读取字段，并根据命令退出码判断严格模式是否通过。阻断错误存在时，`summary` 与 `battle_input` 为 `null`。

### 4. `run` — 运行单场战斗并在结束后退出

```powershell
arkrogue run (<spec.json> | --frozen <battle-input.json> | --stage <关卡> --op <角色[:技能]>) [选项...]
```

| 参数 | 必填 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `spec` | 三个入口之一 | 路径 | — | 入口 1：`arkrogue-spec-v1` 规格 JSON 文件（与 `--frozen` 互斥） |
| `--frozen <路径>` | 三个入口之一 | 路径 | — | 入口 2：已冻结的 `arkrogue-battle-input-v1` JSON（不可叠加下方规格覆盖参数） |
| `--stage <ID或名称>` | 否 | 字符串 | 沿用规格 | 覆盖规格中的 `stage`（重置为 `{"id": "<值>"}`） |
| `--level <值>` | 否 | 整数或 `max` | 沿用规格 | 覆盖所有角色的 `level` |
| `--mastery <整数>` | 否 | 整数 (`0`–`3`) | 沿用规格 | 覆盖所有角色的 `mastery` |
| `--module <值>` | 否 | `0`、`max` 或 JSON 对象 | 沿用规格 | 覆盖所有角色的 `module`，如 `0`、`max` 或 `'{"id":"uniequip_002_...","level":3}'` |
| `--trust <整数>` | 否 | 整数 (`0`–`200`) | 沿用规格 | 覆盖所有角色的 `trust` |
| `--seed <整数>` | 否 | 整数 (`0`–`2147483646`) | 沿用规格 | 覆盖随机种子 `seed` |
| `--strict` | 否 | 开关 | `false` | 有生效警告时拒绝开战并返回 `1` |
| `--dry-run` | 否 | 开关 | `false` | 只校验输入并打印完整报告 |
| `--json` | 否 | 开关 | `false` | 空跑或校验拒绝时，以 JSON 输出完整报告 |
| `--review-result` | 否 | 开关 | `false` | 战败或结算时保留原版结算界面，等待在窗口中手动确认 |

规格预检会编译本场输入。冻结文件预检核对格式、大小和材料身份，并列出文件中的设置。资源准备和 Player 的运行检查在正式开战时执行。

快捷开战示例。

```powershell
arkrogue run --stage ro6_n_1_2 --op 维什戴尔:3
```

### 5. `serve` — 启动常驻 Player 等待多场提交

```powershell
arkrogue serve [--detach] [--topic <主题编号>] [--spec <spec.json> | --frozen <battle-input.json>] [--review-result]
```

| 参数 | 必填 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--spec <路径>` | 否 | 路径 | 不立即开战 | 启动后立即以该规格文件开始第一场（与 `--frozen` 互斥） |
| `--frozen <路径>` | 否 | 路径 | 不立即开战 | 启动后立即以该冻结输入开始第一场（与 `--spec` 互斥） |
| `--detach` | 否 | 开关 | `false` | 后台启动，打印 `listening` 后返回。日志路径见事件的 `log` 字段 |
| `--review-result` | 否 | 开关 | `false` | 保留结算画面等待窗口确认 |

常驻 Player 在启动时绑定主题。同一主题可以连续换关。已构建多个主题时，启动空闲会话用 `--topic` 选定主题。

### 6. `start` — 向常驻 Player 提交下一场战斗

```powershell
arkrogue start (<spec.json> | --frozen <battle-input.json> | --stage <关卡> --op <角色[:技能]>) [--pid <PID>] [--strict] [--dry-run] [--json]
```

| 参数 | 必填 | 类型 | 说明 |
| --- | --- | --- | --- |
| `--pid <PID>` | 否 | 正整数 | 目标常驻 Player 的进程 PID。省略时查找当前数据目录下唯一的常驻会话 |
| `spec` | 三个入口之一 | 路径 | 提交的 `arkrogue-spec-v1` 规格文件（与 `--frozen` 互斥） |
| `--frozen <路径>` | 三个入口之一 | 路径 | 提交的冻结 `arkrogue-battle-input-v1` 文件 |
| `--strict` | 否 | 开关 | 有生效警告时拒绝提交并返回 `1` |
| `--dry-run` | 否 | 开关 | 只校验输入，可省略 `--pid` |
| `--json` | 否 | 开关 | 空跑或校验拒绝时，以 JSON 输出完整报告 |

### 7. `session` — 管理托管会话生命周期

```powershell
arkrogue session [--pid <PID>] <status | end | restart | quit> [--json]
```

| 子动作 / 参数 | 说明 |
| --- | --- |
| `--pid <PID>` | 目标 Player 进程 PID，需与 `run` 或 `serve` 使用相同的 `--state`。省略时查找当前数据目录下唯一的常驻会话 |
| `status` | 刷新并返回 Player 宿主当前会话状态 |
| `end` | 结束当前战斗，归档结果并使 Player 回到 `EnvironmentReady` |
| `restart` | 按当前场次配置重新开始本场战斗 |
| `quit` | 结束仍在运行的战斗，退出 Player 并释放数据目录租约 |
| `--json` | 输出 JSON（`session` 默认即输出 JSON） |


## 输出与排查

### 输出与退出码

- **标准输出（`stdout`）**：`validate` 和 `--dry-run` 默认打印中文报告，使用 `--json` 时输出结构化数据。正常的 `start` 返回一次 JSON 提交结果；`run` / `serve` 的生命周期事件见下方。战前摘要和进度发往 `stderr`。`start` / `run` 被校验拒绝时，完整报告也在 `stderr`；需要机器可读报告时加 `--json`。
- **生命周期事件**：
  - `run` 输出 `{"event": "ready", "pid": ..., "session": ...}` 和 `{"event": "finished", "pid": ..., "session": ..., "record": "..."}`。
  - `serve` 启动后输出 `{"event": "listening", "pid": ..., "state": ...}`。
  - `serve --detach` 的 `listening` 事件还包含 `log` 字段，后台日志位于 `<state>/cache/cli-sessions/`。
- **退出码**：`0` 成功，`1` 校验拒绝或运行失败，`2` 命令行参数错误，`130` 用户中断（`Ctrl+C`）。材料、文件和运行失败沿用 `stderr` 的 `arkrogue-diagnostic-v1` JSON 诊断。

### 常见问题速查

| 现象 / 报错关键词 | 原因与处理 |
| --- | --- |
| `当前数据目录没有已启用的材料，请执行 arkrogue setup` | 当前 `--state` 尚未初始化，或 `start`/`run` 与 `setup` 指向了不同的 `--state` 目录 |
| `缺少已校验的 Unity 运行时` | 尚未导入匹配的 Unity `2021.3.39f1` 组件；执行 `arkrogue setup --unity-runtime <目录或ZIP>` |
| `在当前数据目录找不到 Player <PID> 的 CLI 会话` | `start` 或 `session` 传入的 `--state` 与 `serve`/`run` 不一致，或对应宿主已退出 |
| `未找到运行中的常驻 Player` / `发现多个常驻 Player` | 核对 `--state`。没有常驻会话时先运行 `serve --detach`，有多个候选时根据提示传入 `--pid` |
| `--pause-on-start 需要 --enable-control` | 自动暂停依赖控制管道，补上 `--enable-control` 即可 |
| `冻结输入不能叠加快捷规格参数` | 使用 `--frozen` 时不可同时传 `--stage`/`--level`/`--mastery`/`--module`/`--trust`/`--seed` |
| `数据目录正在使用中` / 租约冲突 | 已有 `setup`/`run`/`serve` 持有该 `--state`；待原操作完成，或对不再需要的常驻会话执行 `session quit` 后重试。不必为解除冲突重建材料 |


观察和控制见[自动化](../integration/automation.md)。

## 作战轴

这是实验入口。支持 `axis` 的源码构建提供独立 Player 的部署轴预检、回放与比较；它不使用 `serve + start`。[作战轴说明](../development/battle-axis.md)区分仅手操样例、双模式所需的代理参考数据和 Windows 实机验收边界。
