# SimPool 批量调用

从项目根目录运行以下命令。先按 [README](../README.md) 准备本地游戏和对应数量的槽位。计划与输出路径相对于项目根目录，任务目录须为新目录。

## 用同一条轴筛选多个种子

```powershell
# 只预览两个候选，不启动 Player。也可用系统 Python 直接运行此行的脚本
.\sim.cmd python examples/batch.py --dry-run --count 2

# 从示例原种子起跑 8 局，使用两个已准备好的槽位，最多独立复核一组胜局
.\sim.cmd python examples/batch.py --workers 2 --out runs/example --count 8 --confirm --confirm-limit 1
```

[batch.py](../examples/batch.py) 默认读取 [1-7.json](../examples/1-7.json)。可用 `--plan path/to/plan.json` 换轴，`--project-root .` 指定根目录。默认一实例、八局、只留摘要。每次只改种子，递增至上限后从 0 继续。

- 预览输出每行一个 UTF-8 JSON 对象，可作为 `start --input` 的 JSONL 输入。
- 实跑输出按提交顺序排列的 `type=case` 行，末行为 `type=summary`。用 `id` 关联结果，用零起始的 `index` 还原输入顺序。失败时部分字段可能缺失。
- 脚本退出码 `0` 表示任务完成，仍要读状态判断胜负。`1` 表示有未完成、无效、运行错误、策略错误或复核异常的任务。`2` 表示参数、安装或执行异常。`130` 表示运行中收到 Ctrl+C 并已请求停单。

## 自定义输入

`start` 接收一个或多个 JSON 计划文件，也接收 `--input` 指定的 JSONL。每行可以直接写计划，或用带 ID 的对象指定单局选项。以下代码将现有计划包装成一行合法输入。

```python
import json
from pathlib import Path

plan = json.loads(Path("examples/1-7.json").read_bytes())
row = {"id": "trial-a", "plan": plan, "horizon": 11000, "observe": [120, 360],
       "stop_when": [{"on": "enemy_exit"}]}
with Path("candidates.jsonl").open("x", encoding="utf-8") as f:
    print(json.dumps(row, ensure_ascii=False), file=f)
```

| 字段 | 约定 |
| --- | --- |
| `id` | 同一批内唯一的非空字符串，最多 256 字符。省略时使用零起始序号的字符串 |
| `plan.stage` | 关卡 ID。可用下方 `stages` 命令将显示编号解析为 ID |
| `plan.seed` | 整数 0 到 2147483646。固定种子只用于复现，不能证明自然出现概率 |
| `plan.runes` | 普通关卡使用 `[]`。特殊关卡及赛季挑战需要对应的本地数据 |
| `plan.operators` | 非空编队。参照示例填写 `id`、`phase`、`level`、`potential`、`trust`、`skill_index`、`skill_level`、`mastery` 和 `module`。技能序号从 1 开始，未装备模组填 `null` |
| `plan.actions` | 按非负整数帧 `at` 从小到大排列。相同帧按下文的同帧操作规则执行。每项含 `target` 和 `kind`。部署 `deploy` 还需 `row`、`col`、`dir`，朝向 0/1/2/3 依次为上/右/下/左。技能 `skill` 可指定技能 ID 字段 `skill`。撤退用 `retreat` |
| `plan.checkpoints` / `observe` | 额外采样帧，二者合并去重，不超过 `horizon` |
| `horizon` / `stop_when` | 默认上限 11000 帧。可在首次敌人离场、指定单位离场或帧条件命中时提前结束。例中的 `enemy_exit` 不要求实际扣耐久 |

```powershell
.\sim.cmd python -m akmw --project-root . arkrogue stages 1-7
.\sim.cmd start --input candidates.jsonl --out runs/search --workers 2 --stream
.\sim.cmd status runs/search
.\sim.cmd stats runs/search
.\sim.cmd results runs/search --status won --output runs/wins.jsonl
.\sim.cmd verify runs/search
```

`.\sim.cmd start` 等价于 `python -m akmw --project-root . sim start`。CLI 默认输出 JSON，`--stream` 逐行输出完整回执和最终摘要，**没有**示例脚本的 `type` 包装。结果文件须为新文件。不要将 stdout 中的普通日志混入 JSONL。

## 同帧操作

使用[完整示例](../examples/same-frame.json)验证这段固定轴。

```json
[
  {"at":7, "kind":"deploy", "target":"char_4228_closur", "row":2, "col":4, "dir":3},
  {"at":7, "kind":"deploy", "target":"token_10066_closur_ourbase", "row":2, "col":1, "dir":1},
  {"at":7, "kind":"skill", "target":"char_4228_closur", "skill":"skchr_closur_2"}
]
```

- 同帧的 `deploy`、`retreat`、`skill` 按输入顺序执行，可以重复目标、连续开技能、撤退后同格换人。是否可操作由游戏当时的费用、位置、部署位、技力及目标状态决定。帧号不得倒退。
- 每一步都通过原生暂停操作执行，立即读取状态，再提交下一步。后一条能使用前一步刚生成的卡牌、单位和实际剩余费用。若后续操作被拒，筛选会返回 `rejected` 并保留先前结果，不会把它挪到下一帧，也不会撤销已执行的步骤。
- 0.1.3 起单条和多条计划动作都在暂停的指定帧执行。新记录带 `action_timing="held"`。逐条检查 `actions[].receipt.immediate` 为 `true`、`applied_frame` 等于 `at`、`pending_ops` 为 `0`，并检查 `actions[].effect`。`submitted` 统计实际提交数，`witnessed` 统计能从状态变化核实的动作数。同帧内登场又撤退的单位可能只出现在中间快照中。
- 组所在帧的常规观测、停止条件和 `save` 存点位于整组之前。下一帧存点包含整组。实验性 `fork` 允许同帧操作，但若回退窗口发生不支持还原的实体变化，会拒绝回退。旧记录按旧时序检查，旧存点请用原版恢复。

## 普通关默认时钟

从 0.1.5 起，普通关（`runes=[]`）默认使用对齐时钟，保留确定性和批量推进。快速开局、`--normal-opening` 和独立复核使用同一套时钟逻辑，无需加参数。查看单局回执中的 `standard.aligned_clock=true` 和 `standard.deterministic=true`。

普通关和特殊关可以放在同一批任务里。带词条的特殊关沿用原有逻辑，没有普通关的 `standard` 回执。`worker.aligned_clock` 只说明该进程支持为普通关对齐时钟，判断某一局时以该局的 `standard` 为准。

实验性 `fork` 继续使用独立的回退会话。若用新版普通关结果作对照，`runtime_mismatches` 会列出 `aligned_clock`。仍可检查逐帧差异，但运行条件不同，`verification_passed` 为 `false`。

## 客户端时钟

若要核对普通关的关键帧，用相同的计划、种子和游戏材料另开一次单步对照。默认模式下把批量设为 1 仍会使用确定性对齐时钟。要让 Unity 逐步执行完整循环，请明确指定 `--client-clock`。

```powershell
.\sim.cmd start examples/1-7.json --out runs/client-check --client-clock --record full --stream
.\sim.cmd verify runs/client-check
```

Python 使用 `pool.submit([row], out="runs/client-check", client_clock=True, record="full")`。支持单局、JSONL、并行和同模式作业恢复。每次选择新的输出目录。

- 仅适用于普通关卡路径（`runes=[]`），自动选用 `batch=1`，使用开场原生回调在 F0 暂停。其他模式、手动指定更大的批量、`--normal-opening`、`--confirm` 和跨时钟的存点复用不受支持。使用 `resume` 时沿用原作业时钟。
- 读取 `standard.client_clock=true` 和 `standard.deterministic=false` 确认模式。每个逻辑步交由 Unity 完成物理、动画和协程。原生关卡调度器按已阅剧情路径处理非阻塞剧情。外层更新间隔设为 16,667 微秒，保持游戏逻辑步长不变。同帧操作仍按输入顺序执行。
- 在同一份输入上核对种子、动作生效帧、费用、敌人次序与首次出现、血量变化和终局。客户端的实际渲染间隔可能抖动，动画事件跨帧仍可能改变攻击顺序。该选项提供离线对照，不能代替实机验证。

## 推进步长与精度对照

```powershell
.\sim.cmd python tools/compare_steps.py examples/same-frame-refund.json --out runs/steps --horizon 184 --steps 1 2 8 32 64 256
```

传入单份固定计划。工具依次用单实例快速开局运行，校验冻结输入和运行版本，按首次出现顺序归一化实例编号，保留帧内事件顺序。默认只保存 `report.json`，加 `--keep` 可留每局原始记录。首档是基准，`comparison.first_difference` 和 `first_event` 给出最早的事件差异，`first_action` 比较动作回执和前后费用、部署位，`terminal_equal` 比较终局。退出码 0 表示所测范围一致且动作都有见证，1 表示有差异、动作被拒或证据不足，2 表示输入或运行错误。到达 `horizon` 只覆盖此前的战斗。

- 对照实机时分别记录动作提交、实际状态变化和观察回调。普通实时战斗暂停时可以立即撤退并使用当帧返还的费用。框架手动步进可能先将操作排队。同一帧的不同采样点也可能读到不同结果。
- `enemy_born` 是出生回调，`appeared` 表示在帧快照中首次出现，首次移动另记为 `changed`。同一敌人可以在出生后的下一帧才进入快照。对照时请比较同类事件，避免给所有事件统一平移帧号。
- `hp_set` 记录写入回调，`changed.hp_raw` 记录帧间差值，两者不能相加。复活等机制可绕过写入回调。用 `frame_only_hp_changes` 查找仅从帧状态观察到的变化，缺少来源时保留未知。

## 读结果、停止和恢复

- 摘要看 `phase`、`finished`、`total`、`counts`。单局看 `status`、末帧 `frame`、剩余耐久 `life`、剩余敌人 `remaining` 和动作数 `submitted`、`witnessed`。
- `won`、`lost` 是自然结算。`stopped`、`horizon`、`missed_opening`、`rejected`、`pruned`、`invalid`、`policy_error`、`error` 要分别处理，不应计入战败。
- 默认 `--record summary` 存回执和摘要，适合筛选。需要逐帧复查或 `sim window` 时，建任务时加 `--record full`。事后无法补录已丢弃的帧。保留完整任务目录，核验用 `verify`。
- 另开终端执行 `.\sim.cmd stop runs/search`，在跑的局会先收尾。恢复用 `.\sim.cmd resume runs/search --workers 2 --stream` 或 `.\sim.cmd python examples/batch.py --resume --out runs/search --workers 2`。复用原版 Player、资源、驱动、推进参数和策略。恢复时流式输出只含新增回执，完整结果用 `results` 读取。需要自动复核时再次传 `--confirm`。
- 旧任务仍可用 `verify` 审计。已有独立复核记录时，用 `confirm <任务目录> --audit-only` 检查原有证据。保留原安装环境用于续跑和恢复旧存点。不能跨时钟续跑，用新版本复测时请新建任务。

## 确认胜局

`won` 仅为筛选候选，`certification_eligible` 为 `false`。使用 `--confirm` 自动交给普通 Player 独立复跑，或在任务完成后执行以下命令。

```powershell
.\sim.cmd confirm runs/search --confirm-limit 1
.\sim.cmd confirm runs/search --audit-only
```

查看任务目录内 `confirmation/index.json`。复核按可回放计划去重，`confirmed` 表示独立复现且通过完整性与无损检查。查看 `groups`、`excluded` 和 `counts` 了解差异或排除原因。`pending` 可用 `confirm` 继续，`--audit-only` 只核验已有证据。固定轴复核也不代表已验证自然种子。

普通关使用对齐时钟时，查看 `groups[].comparisons[].clock_match`。筛选与复核时钟不同，即使终局相同也不会判为 `confirmed`。摘要模式只比较保留的证据，需要逐帧比较时在筛选前指定 `--record full`。

原生 CLI 对 `start`、`resume`、`confirm` 在有 `error` 或复核状态超出 `confirmed`、`pending` 时返回 1，参数或配置等错误通常返回 2。返回 0 仍须检查 `finished == total`、每局状态和复核结果，包括被排除的候选。

## Python 接口

```python
from akmw.sim import SimPool, ScreenJob, confirm_wins

with SimPool(".", workers=2) as pool:
    job = pool.submit([row], out="runs/python", retries=1)
    for result in job.results():
        print(result["id"], result["status"])
    summary = job.wait()

archive = ScreenJob.open(".", "runs/python")
print(archive.verify())
if summary["counts"].get("won"):
    print(confirm_wins(".", "runs/python", limit=1))
```

上段沿用前面构造的 `row`。多批连续搜索可用 `keep_alive=True`，同一池内每批 `wait()` 完成后再提交下一批。动态控制可给 `submit` 传 `policy(case_id, state)`、稳定的 `policy_id` 及 `decide_at=[...]`。回调读取该帧动作执行前的状态。返回当前帧动作时追加在同帧脚本末尾，返回 `{"stop": "reason"}` 时在整组前停止，返回 `None` 时照常执行脚本。恢复时传入原回调和相同的 ID。
