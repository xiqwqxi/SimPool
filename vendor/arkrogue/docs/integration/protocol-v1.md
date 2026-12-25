# Player v1 契约

本地实验扩展在冻结输入的 `stage.standard` 中携带普通关卡的分组、类别和表摘要，仅允许独立实验进程使用。标准入场以原生 StageDB 为准，`roguelike` 结构仍承载协议要求的资源主题和种子，普通关不会使用其中的生命占位值。结果的 `standard` 字段记录实际模式和难度。详见[普通关实验](../development/recalrune-lab.md)。

[诊断回放](../development/recalrune-lab.md#只读观测和败后续观)在会话结果中增加可选的 `scout` 对象。出现该对象时，`outcome` 只能为 `user_ended`，`certification_eligible` 固定为假。只读观测的 `at` 为 null 且 `applied` 为假。续观时 `at` 表示干预前最后一帧，只有读回临时耐久增量后才会置 `applied` 为真。`engine_stop` 标明引擎结束、再次失败或中途停止，分别为 `finished`、`lost`、`interrupted`。该字段不能用于结算。

[筛选实验](../development/recalrune-lab.md#常驻筛选与逐帧早停)对[开发通道](../../schemas/player/dev-channel.schema.json)增加可选字段。持帧实验的 `step` 指定 `frames` 时，可同时提供 `until_exit`（整数 1）和 `until_left`（单个我方单位 ID）。`seconds` 不接受这两项。守卫命中后，`state.screen_hit` 为 `enemy_exit` 或 `unit_left`，调用方应核对实际帧和相应事件，不能假设抵达目标帧。实现通过启动日志中的 `experiment_screen_step_v1` 声明该能力。启用筛选专用快速开场后，首个可控状态停在第 0 帧，`state.step_batch` 上限为 256。常规实验上限仍为 64。早停在批内逐帧检查。

筛选进程在启动日志中声明 `experiment_step_reply_v1` 后，持帧实验可以在 `step` 请求中加 `await_ms`。它是 1 到 180000 的整数，仅允许按帧同步推进。示例请求为 `{"cmd":"step","frames":32,"until_exit":1,"await_ms":30000}`。同一条连接只等一份响应。外层保留 `step` 的起点、目标和接收时的 `stepping`，内层 `state` 是推进停止后完整的 `state` 响应。实际终点取内层帧号，必须检查进程、会话、暂停、早停和结算。超时、断开或缺少结果时不能重发推进或操作。未声明能力时沿用先收 `step`、再读 `state` 的方式。

请求和响应使用 UTF-8。冻结输入绑定材料版本、目录和来源清单的 SHA-256。`run --frozen` 与 `start --frozen` 使用相同的材料核对和资源准备流程。[规格定义](../../schemas/cli/battle-spec.schema.json) · [冻结输入](../../schemas/player/battle-input.schema.json) · [示例负载](../../schemas/player/examples.json)

冻结输入的 `roguelike.topic_id` 由主题注册表选择，原生 Player 加载原版主题表时按编号核对。`roguelike.entry` 保存通用入场状态。`roguelike.topic_entry` 可省略，或按需提供零件库存、风向、临时角色、敌人生命比例和主题外层效果。零件库存的估值可为 `null`，原生 Player 仅在给定具体数值时覆盖估值。主题 6 编译器会校验使用估值的藏品或分队。

`box_layout.replace_types` 可列出要移除的原版装置类型，即使本场把其中某类全部留空。Player 仍逐一核对每个新增位置的原版关卡来源、装置别名和类型。

`roguelike.generated_effects.source_mode` 默认为 `reconstructed`。`original_entry` 要求原版入场来源记录，且其 `runes` 数组为空。`rule_set` 保留规则或来源版本，Player 按 `source_mode` 分派。`catalog_sha256` 绑定公共目录与所选主题目录的组合摘要，资源准备和后续切关沿用同一身份。

| 管道 | 请求和响应 |
| --- | --- |
| `\\.\pipe\ArkRogue.<pid>[.<token>]` | 生命周期请求以换行结束。写入携带会话和序号。状态响应返回版本 1、进程、会话、阶段和下一序号。 |
| `\\.\pipe\ArkRogueObserve.<pid>` | 发送 `snapshot`、`units character 0`、`units enemy 0`、`waves` 或 `events 0`，以换行结束。响应使用 `arkrogue-observation-v1`。 |
| `\\.\pipe\ArkRogueDev.<pid>` | 控制与诊断由启动选项分别启用，请求遵循实时通道机器定义。 |

`accepted` 表示请求已接收，`Running` 表示已进入战斗，`EnvironmentReady` 表示清理完毕。观察事件携带流标识，按 `next_cursor` 续读，`gap` 表示更早的事件已移出缓冲区。[协议定义](../../schemas/player/protocol.json) · [请求示例](../../schemas/player/request-examples.json) · [生命周期响应](../../schemas/player/control-response.schema.json) · [观察响应](../../schemas/player/observation.schema.json) · [实时控制](../../schemas/player/dev-channel.schema.json)

资源增量接入核对当前库存、材料与文件身份。终局记录保留本场输入的身份，作战记录保存原版操作日志及回放所需状态，狭路相逢的作战记录包含选敌确认帧。[资源请求](../../schemas/assets/request.schema.json) · [资源计划](../../schemas/assets/plan.schema.json) · [资源清单](../../schemas/player/prepared-resources.schema.json) · [资源增量](../../schemas/player/resource-delta.schema.json) · [会话启动](../../schemas/player/session-start.schema.json) · [会话结果](../../schemas/player/session-result.schema.json) · [作战记录](../../schemas/player/operation-record.schema.json)

命令和 Python 客户端用法见[自动化](automation.md)。
