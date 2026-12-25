# 常驻会话与自动控制

只想在独立窗口手操、连续切关？先按[两场快速上手](../guide/getting-started.md)操作。下文面向做本地 UI、接入 AI 配置助手或编写控制脚本的人。三者可以分开使用，手操和只读观察都不需要 `--enable-control`。

## 自己做上层 UI

桌面应用由本地主进程调用 CLI，网页应用由同机后端代为调用。`serve` 启动的是常驻 Player，不是给网页提供的 HTTP API；内部协调器的地址和会话令牌不要传给浏览器。UI 只需要选同一个数据目录，把启动时返回的 Player PID 和每场返回的会话编号记下来。

| 用户动作 | 调用与界面响应 |
| --- | --- |
| 检查环境 | `status --json` 给出数据目录、启用的材料、Unity 是否就绪和已登记的会话；可在初始化前运行。`sessions` 列表用于发现进程，不能用其登记状态代替实时查询。 |
| 选关、组队、预览 | 用 `catalog topic --json` 取得表单字段，`catalog stages --json`、`catalog operators --json` 等提供可选项。用 `draft` 生成规格，再读 `validate <规格文件> --json` 的 `valid`、`errors`、`warnings`、`summary`。存在阻断错误时不提交；`--strict` 下警告也会令校验退出码非零。 |
| 打开或复用 Player | 没有目标会话时运行 `serve --detach`，从 `listening` 取 `pid` 和后台 `log`。调用 `session --pid <PID> status --json` 刷新会话，等 `state_name` 为 `EnvironmentReady` 才允许开战。 |
| 开始一场 | `start <规格文件> --pid <PID>` 返回的 `result: accepted` 只表示受理。等待期间显示“准备中”；轮询同一 PID 的 `session status`，核对返回的 `session` 与本场一致、`state_name` 为 `Running` 后才显示“战斗中”。`state` 本身是数字。 |
| 查看战况、换关 | `observe --pid <PID> snapshot --json` 只读。自然结算或 `session --pid <PID> end` 后，待 `EnvironmentReady` 再放行同主题的下一场；关闭常驻窗口用 `session --pid <PID> quit`。 |

**调用示例：** 下面从便携包根目录运行一条只读命令。程序通过参数数组传值；路径含空格不需要手工加引号。复杂编队写进 JSON 文件，以同样的方式传文件路径，不拼接 shell 命令。

```python
import json
import os
from pathlib import Path
import subprocess

root = Path.cwd().resolve()  # 便携包所在目录
env = os.environ.copy()
env['PYTHONUTF8'] = '1'
env['PYTHONPATH'] = os.pathsep.join(filter(None, [str(root / 'src'), env.get('PYTHONPATH')]))
argv = [str(root / 'python' / 'python.exe'), '-X', 'utf8', '-m', 'arkrogue']
# 若此前显式选了 state，先向 argv 追加 ['--state', 原数据目录的绝对路径]。
result = subprocess.run(argv + ['status', '--json'], cwd=root, env=env,
                        capture_output=True, encoding='utf-8', check=True)
print(json.loads(result.stdout)['unity_ready'])
```

**按命令解析输出。** `validate --json` 的报告在 stdout；`start --json` 校验拒绝时，完整报告在 stderr。正常的 `start` 在 stdout 返回一次提交结果；`run` 则按行输出 `ready`、`finished` 等事件。把 stderr 的摘要、准备消息和出错诊断单独保留，不用中文文本推算进度。超时可能发生在请求已被接收之后：先刷新原会话、核对场次并看后台日志，不要自动重发写操作。当前 CLI 没有面向 UI 的准备百分比、请求取消或按请求 ID 恢复接口。[命令与退出码](../guide/cli.md) · [生命周期响应字段](../../schemas/player/control-response.schema.json)

## 观察与控制

只看战况用 `observe`；需要程序主动暂停、步进或部署时，才在打开独立 Player 时加 `--enable-control`。以下示例用 `run` 前台运行一场：在第一个终端启动，从 `ready` 事件记下 PID，再在第二个终端发送其余命令。

```powershell
./arkrogue.cmd run examples/rogue6-relics-weather.json --enable-control --pause-on-start
./arkrogue.cmd observe --pid <PID> snapshot
./arkrogue.cmd control --pid <PID> map
./arkrogue.cmd control --pid <PID> step --frames 30
./arkrogue.cmd control --pid <PID> wait --until "cost>=20" --timeout 60
./arkrogue.cmd control --pid <PID> deploy char_123_fang 2 3 right
```

| 启动选项 | 适用命令 | 用途 |
| --- | --- | --- |
| `--enable-control` | `run`、`serve` | 开启 `control` 使用的实时战斗控制通道 |
| `--enable-diagnostics` | `run`、`serve` | 采集原版日志、背景音乐和资源失败诊断 |
| `--pause-on-start` | `run` | 可操作后立即暂停，需同时开启 `--enable-control` |

Python 脚本可使用 `arkrogue.player.session_client.BattleSessionClient(pid)`，参见 [自动控制示例](../../examples/auto_control_demo.py)。

### `observe` — 只读观察当前战斗（Observation API v1）

```powershell
arkrogue observe [--pid <PID>] <snapshot | waves | units <character|enemy> [--offset N] | events [--after N]> [--json]
```

`observe` 和 `control` 省略 `--pid` 时，自动使用当前数据目录下唯一的常驻会话。使用 `run` 启动单场时，从 `ready` 事件读取 `pid` 并显式传入。

| 子动作 | 专属参数 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `snapshot` | — | — | 获取当前状态、帧号、逻辑时间、暂停状态、波次与关卡信息 |
| `units` | `kind`（`character` 或 `enemy`，必填）、`--offset <整数>` | `0` | 分页读取场上我方或敌方单位属性（每页最多 32 条，按返回的 `next_offset` 续读） |
| `waves` | — | — | 读取各波次调度组、计划出怪数量与已出场数量 |
| `events` | `--after <整数>` | `0` | 按游标增量读取生命周期、波次与敌人事件（按 `next_cursor` 续读） |

### `control` — 实时控制战斗（需启动时带 `--enable-control`）

```powershell
arkrogue control [--pid <PID>] <动作> [动作参数...] [--json]
```

| 动作 | 专属参数 | 默认值 / 允许值 | 说明 |
| --- | --- | --- | --- |
| `map` | `--json` | 默认打印 ASCII 地图 | 查询地图尺寸与地块可部署属性；不加 `--json` 时输出可读 ASCII 地图 |
| `state` | — | — | 查询当前战斗态势（费用、生命、波次、手牌、场上单位与诊断摘要） |
| `pause` | — | — | 暂停战斗逻辑帧 |
| `resume` | — | — | 恢复战斗运行 |
| `speed` | `level`（必填） | `standard` / `fast` | 切换 1 倍速或 2 倍速 |
| `step` | `--frames <整数>` 或 `--seconds <小数>`（二选一必填）；`--timeout <秒>`；`--no-wait` | `--timeout 30`；默认等待完成 | 精确步进指定帧数（`1`–`18000`）或秒数（`0.03`–`600`）后自动暂停；`--no-wait` 仅下发指令不阻塞等待 |
| `deploy` | `target`、`row`、`col`、`direction`（均必填） | `direction`: `up`/`right`/`down`/`left` | 部署手牌角色；`target` 可为角色原版 ID（如 `char_123_fang`）或手牌 `unique_id` 正整数 |
| `skill` | `target`（必填） | — | 开启已部署角色技能；`target` 可为角色原版 ID 或场上 `instance_uid` 正整数 |
| `withdraw` | `target`（必填） | — | 撤退已部署角色；`target` 可为角色原版 ID 或场上 `instance_uid` 正整数 |
| `wait` | `--until <表达式>`（必填）、`--timeout <秒>` | `--timeout 60` | 轮询态势直到满足条件后自动暂停（详见下节） |
| `diagnostics` | `--after <整数>` | `0` | 增量读取原版日志、BGM 切换与资源加载失败记录（需启动时开启 `--enable-diagnostics`） |

---

### `control wait --until` 条件表达式

`wait --until "<条件>"` 支持以下全部表达式（大小写敏感，数值支持整数或小数）：

| 类别 | 写法示例 | 含义 |
| --- | --- | --- |
| 战斗结束 | `finished` | 战斗退出可操作状态或不再处于 `Running` |
| 数值比较 | `cost>=20`、`frame>=300`、`elapsed>=15.5`、`enemies<=3`、`life<5`、`char_cnt==0` | 支持比较符 `>=`、`<=`、`==`、`!=`、`>`、`<`；完整字段别名见下表 |
| 角色可部署 | `ready:char_123_fang` 或 `ready:5` | 指定手牌角色 ID 或 `unique_id` 已可部署（`ready_to_spawn`） |
| 技能就绪 | `skill:char_123_fang` 或 `skill:7` | 指定场上角色 ID 或 `instance_uid` 技能已就绪（`skill_ready`） |
| 场上我方存在 | `unit:char_123_fang` 或 `unit:7` | 指定我方角色 ID 或 `instance_uid` 当前在场 |
| 场上敌人存在 | `enemy:enemy_1584_dsbs` 或 `enemy:42` | 指定敌人 ID 或 `instance_uid` 当前在场 |
| 敌人切换形态 | `mode:enemy_1584_dsbs=1` 或 `mode:42=1` | 指定敌人进入目标 `mode_index` 形态 |
| BGM 匹配 | `bgm:boss` | 当前播放的 BGM 名称包含指定子串（不区分大小写，需 `--enable-diagnostics`） |

**数值比较支持的字段别名**：

| 简写 | 完整字段名 | 含义 |
| --- | --- | --- |
| `cost` | `cost` | 当前部署费用 |
| `frame` | `frame` | 当前逻辑帧号 |
| `elapsed` | `elapsed_seconds` | 已运行战斗秒数 |
| `enemies` | `remaining_enemies` | 剩余敌人数量 |
| `life` | `life_point` | 当前目标生命值 |
| `char_cnt` | `remaining_character_cnt` | 剩余可部署人数上限 |

---

## 安装 AI Skill

把整个 [`skills/arkrogue/`](../../skills/arkrogue/) 放到所用 Agent 宿主的 Skills 目录，按宿主的方式加载。没有 Skill 加载入口时，也可以让 AI 直接阅读 [SKILL.md](../../skills/arkrogue/SKILL.md)。告诉它便携包位置、正在使用的数据目录，以及要打的关卡；不需要给它游戏账号或登录凭据。

> 用维什戴尔三技能打 `ro6_n_1_2`。只生成并校验配置，影响本场结果的缺项先问我，不要开战。

有本机 CLI 权限时，AI 可查目录、起草并校验规格；如果只要草案，结果应止于规格、实际校验摘要和警告。如果宿主不能执行本地命令，它只能给出待验证草案和你可以运行的校验命令。
