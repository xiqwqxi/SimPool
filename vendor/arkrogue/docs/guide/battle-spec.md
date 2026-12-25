# 单场规格参数（`arkrogue-spec-v1`）

`arkrogue-spec-v1` 是 ArkRogue 的自包含单场挑战模式配置 JSON 格式。机器校验定义见 [battle-spec.schema.json](../../schemas/cli/battle-spec.schema.json)，完整可运行示例见 [examples/](../../examples)。

---

## 一、最小可运行示例

```json
{
  "schema": "arkrogue-spec-v1",
  "topic_id": "rogue_6",
  "stage": "ro6_n_1_2",
  "operators": [
    { "id": "维什戴尔", "skill": 3 },
    "char_124_kroos"
  ],
  "seed": 12345
}
```

使用 `arkrogue validate <spec.json>` 查看阻断错误、生效警告、联动提示和生效清单。脚本可加 `--json` 读取结构化报告和冻结后的 `battle_input`。

---

## 二、顶层字段总表

| 字段 | 必填 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `schema` | 是 | 常量字符串 | — | 必须为 `"arkrogue-spec-v1"` |
| `topic_id` | 是 | 非空字符串 | — | 主题编号，可通过 `arkrogue catalog topics` 查询。本文示例使用 `"rogue_6"`（主题 6） |
| `stage` | 是 | 字符串或对象 | — | 关卡选择（见第三节） |
| `operators` | 是 | 非空数组 | — | 参战角色列表，至少 1 名（见第四节） |
| `defaults` | 否 | 对象 | 见第四节 | 整队默认练度配置，单个角色字段可覆盖 |
| `squad` | 否 | 字符串 / 对象 / `null` | `null` | 所选分队，支持原版编号或唯一中文名（见第五节） |
| `relics` | 否 | 数组 | `[]` | 携带藏品列表，每项支持编号、中文名或带层数对象（见第五节） |
| `topic` | 否 | 对象 | 主题默认值 | 主题扩展，由对应主题的 Schema 校验（见第六节） |
| `entry` | 否 | 对象 | 见第七节 | 入场资源、基础部署费用、既有角色增益和藏品随机效果目标 |
| `emergency_operators` | 否 | 字符串数组 | `[]` | 本场临时或紧急招募的参战角色，多名同编号角色按实际出战次数填写 |
| `seed` | 否 | 整数 | `1` | 本场随机种子，范围 `0`–`2147483646` |
| `box_layout` | 否 | 对象 | 无宝箱 | 地图宝箱摆放配置（见第八节） |
| `special_enemies` | 否 | 对象 | 无特殊事件 | 随机特殊敌人出场事件配置（见第八节） |

---

## 三、`stage` 关卡选择

可以填写关卡字符串，或填写包含 `id` 的对象。主题 6 的追猎选择用 `topic.is_hunting` 配置。

| 字段 | 必填 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | 是 | 非空字符串 | — | 原版关卡编号（如 `"ro6_n_1_2"`）或唯一普通难度原版中文名；可用 `arkrogue catalog stages` 查询 |

> 按中文名解析时只匹配 `difficulty == "normal"` 且 `variant == "original"` 的条目。如需紧急作战或特殊变种，请直接填写对应的原版关卡编号。

---

## 四、`defaults` 与 `operators[]` 角色与练度

只选角色时可以直接填写编号或中文名，例如 `"char_124_kroos"`。需要设置技能、模组或个别练度时使用对象。

### 字段表

| 字段 | 所属位置 | 必填 | 类型 / 允许值 | 缺省行为 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `id` | `operators[]` | 是 | 非空字符串 | — | 角色原版编号（如 `"char_1035_wisdel"`）或唯一中文名（如 `"维什戴尔"`）；可用 `arkrogue catalog operators` 查询 |
| `template` | `operators[]` | 否 | 非空字符串 | 默认形态 | 升变或职业模板编号 |
| `skill` | `operators[]` | 否 | 整数 `1`–`3` | `1`（若该角色有战斗技能） | 出战技能序号（从 1 开始）；无战斗技能的角色不可指定 |
| `elite` | `defaults` / `operators[]` | 否 | 整数 `0`–`2` 或 `"max"` | `"max"`（最高精英化阶段） | 精英化阶段；所选阶段必须为该角色支持 |
| `level` | `defaults` / `operators[]` | 否 | 整数 `1`–`100` 或 `"max"` | `"max"`（当前精英化阶段满级） | 角色等级；不得超过所选精英化阶段上限 |
| `skill_level` | `defaults` / `operators[]` | 否 | 整数 `1`–`7` | `7`（自动夹紧到上限） | 通用技能等级 |
| `mastery` | `defaults` / `operators[]` | 否 | 整数 `0`–`3` | `0`（自动夹紧到上限） | 技能专精等级 |
| `module` | `defaults` / `operators[]` | 否 | `0`、`null`、`"max"` 或 `{"id": "<模组ID>", "level": 1..3}` | `null`（不装备模组） | 模组配置（见下方规则） |
| `trust` | `defaults` / `operators[]` | 否 | 整数 `0`–`200` | `200` | 信赖百分比 |
| `potential` | `defaults` / `operators[]` | 否 | 整数 `1`–`6` | `1` | 潜能等级 |

### 覆盖与夹紧规则

1. **优先级**：`arkrogue run` 命令行覆盖参数（`--level` / `--mastery` / `--module` / `--trust`）> `operators[]` 单角色字段 > `defaults` 全局默认 > 角色默认练度。
2. 来自 `defaults` 的 `skill_level` 与 `mastery` 超过本场可用上限时，会降至实际可用值并发出警告。单角色显式填写的数值超限时会阻断开战。
3. **`module` 三种写法**：
   - `0` 或 `null`：关闭模组；
   - `"max"`：自动选取目录中第一个满足当前精英化与等级解锁条件的常规模组，并设为最高等级（无符合条件模组时退回无模组）；
   - `{"id": "<模组编号>", "level": 1..3}`：精确指定模组及等级。

---

## 五、`squad` 与 `relics[]` 分队与藏品

`squad` 和 `relics[]` 中的每一项支持两种写法：

- **简写字符串**：`"rogue_6_band_1"` 或中文名（自动按 `layer: 1` 解析）；
- **带层数对象**：`{"id": "<编号或中文名>", "layer": <非负整数>}`（`layer` 范围 `0`–`2147483647`）。

`squad` 可省略或设为 `null` 表示不带分队。用 `arkrogue catalog squads --json` 查分队说明，用 `arkrogue catalog relics --json` 查藏品的 `inputs`。其中 `binding` 是既有增益编号，`binding_source` 说明来源的招募或选择约束，`random_target` 表示是否可指定藏品随机效果目标。

---

## 六、`topic` 主题扩展

用 `arkrogue catalog topic <主题编号> --json` 读取主题的 `topic_schema`、字段标签、分组和目录数据来源。主题扩展的诊断路径从 `/topic` 开始。

主题 6 支持以下字段。

| 字段 | 类型 | 缺省行为 |
| --- | --- | --- |
| `is_hunting` | 布尔 | 沿用关卡条目的追猎属性。显式切换时，该关卡须有对应变种 |
| `exploration` | 对象 | 沿用主题默认探索状态 |
| `scraps` | 对象 | 空库存，见第八节 |
| `wind_direction` | `UP`、`RIGHT`、`DOWN` 或 `LEFT` | 沿用原版方向。仅沙尘生效时可指定 |

### `topic.exploration` 探索上下文与天气

| 字段 | 必填 | 类型 / 允许值 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `grade` | 否 | 整数 `0`–`18` | 不启用 | 难度/保密等级（映射至当前目录对应的 `difficulty_id`） |
| `floor` | 否 | 整数 `>= 1` | `null` | 当前楼层编号 |
| `zone_index` | 否 | 整数 `>= 0` | `null` | 区域索引 |
| `region_kind` | 否 | `"normal"` 或 `"portal"` | 不指定 | 所在区域类型：普通区域或特殊/传送区域 |
| `zone_id` | 否 | 非空字符串 | `null` | 原版区域编号；与 `region_kind` 同时填写时须一致 |
| `normal_zone_visits` | 否 | 整数 `>= 0` | `null` | 整体累计进入普通区域次数（含首次进入，用于区域强化） |
| `zone_into_visits` | 否 | 整数 `>= 0` | 不指定 | 取得入区触发类藏品后累计进入适用区域的次数（楼层不能自动推导该值） |
| `main_weather_id` | 否 | 非空字符串 | `null` | 主天气编号（如 `"rogue_6_weather_2_c"`） |
| `sub_weather_id` | 否 | 非空字符串 | `null` | 副天气编号 |
| `in_weather` | 否 | 布尔 | `false` | 当前节点是否处于天气覆盖区域内 |
| `is_weather_source` | 否 | 布尔 | `false` | 当前节点是否为天气源点 |
| `variations` | 否 | 字符串数组 | `[]` | 生效的区域异变编号列表（需在 `region_kind` 为 `"portal"` 时使用） |
| `developments` | 否 | 字符串数组 | `[]` | 生效的发展/节点修饰编号列表 |

主题 6 的区域累计、藏品与零件入场效果见[黑流树海规则](../development/topics/rogue-6.md)。

---

## 七、`entry` 入场状态

| 字段 | 必填 | 类型 / 范围 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `hp` | 否 | 整数 `>= 1` | `8` | 入场当前目标生命值 |
| `max_hp` | 否 | 整数 `>= 1` | `8` | 入场最大目标生命上限 |
| `shield` | 否 | 整数 `>= 0` | `0` | 入场临时生命（护盾） |
| `gold` | 否 | 整数 `>= 0` | `8` | 入场持有源石锭 |
| `remain_population` | 否 | 整数 `>= 0` | `6` | 入场剩余希望/人口 |
| `initial_cost` | 否 | 整数 `>= 0` | 不覆盖 | 覆写原版关卡选项中的基础部署费用（随后由原版继续叠加关卡和藏品效果；不得超过原版关卡 `maxCost`） |
| `char_buffs` | 否 | 对象数组 | `[]` | 按 `{"id": "<既有增益编号或唯一中文名>", "operators": ["<角色编号或唯一中文名>"]}` 指定已形成的入场增益。同一增益的受益者合写为一项 |
| `random_targets` | 否 | 对象数组 | `[]` | 按 `{"relic_id": "<已持有藏品编号或唯一中文名>", "operators": ["<角色编号或唯一中文名>"]}` 明确指定藏品随机效果的本场目标。藏品及效果须能唯一对应，人数按原版效果要求校验 |

以下为片段。目标角色须已列在 `operators` 中，随机效果藏品须已列在 `relics` 中。名称有歧义时使用目录编号。同编号有多个参战实例时，既有增益和随机目标需用冻结输入的槽位索引表达。`emergency_operators` 可以重复列同编号，次数不得超过实际参战人数。

```json
{
  "relics": ["rogue_6_relic_legacy_52"],
  "entry": {
    "char_buffs": [{"id": "rogue_6_from_relic_1", "operators": ["芬"]}],
    "random_targets": [{"relic_id": "rogue_6_relic_legacy_52", "operators": ["芬"]}]
  },
  "emergency_operators": ["芬"]
}
```

---

## 八、`box_layout`、`special_enemies` 与 `topic.scraps`

### `box_layout`（地图宝箱）

```json
"box_layout": {
  "stage_id": "ro6_n_1_3",
  "boxes": [
    { "type": "trap_323_shsbox", "row": 1, "col": 4 }
  ]
}
```

| 字段 | 必填 | 类型 | 说明 |
| --- | --- | --- | --- |
| `stage_id` | 是 | 非空字符串 | 绑定的原版关卡编号，必须与本场解析出的关卡一致 |
| `boxes` | 是 | 数组 | 宝箱列表，每项含 `type`（宝箱装置 ID）、`row`（整数 `>= 0`）、`col`（整数 `>= 0`）；可用格由 `arkrogue catalog stage <id>` 查询 |

### `special_enemies`（随机特殊敌人）

```json
"special_enemies": {
  "stage_id": "ro6_n_1_3",
  "events": ["1:0:0"]
}
```

| 字段 | 必填 | 类型 | 说明 |
| --- | --- | --- | --- |
| `stage_id` | 是 | 非空字符串 | 绑定的原版关卡编号，必须与本场解析出的关卡一致 |
| `events` | 是 | 去重字符串数组 | 特殊敌人出场事件键列表，可由 `arkrogue catalog stage <id>` 查询 |

### `topic.scraps`（零件库存）

| 字段 | 必填 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `items` | 是 | 对象（`零件ID -> 数量`） | — | 各零件持有数量，每个值须为 `1`–`99` 的整数；库存总数按值之和自动汇总 |
| `limit` | 是 | 整数 `>= 0` | — | 当前零件容量上限 |
| `value` | 是 | 整数 `>= 0` | — | 已结算的零件总估值 |
| `used_move_scrap` | 否 | 布尔 | `false` | 本场是否使用加工品/移动零件进入 |

---

## 九、常见勾稽关系

| 级别 | 检查内容 | 处理方式 |
| --- | --- | --- |
| 警告 | 已选实托邦理念，但 `in_weather` 为 `false` | 本场跳过该理念的战斗效果。若本场实际位于天气覆盖内，设置 `in_weather: true` |
| 警告 | `is_weather_source: true`，但 `in_weather` 为 `false` | 天气源标记未计入。按节点实际覆盖和天气源状态填写 |
| 警告 | 计数藏品用字符串简写 | 沿用 `layer: 1`。已知累计次数或层数时用对象填写，零次用 `layer: 0` |
| 警告 | 入区藏品缺少 `topic.exploration.zone_into_visits` | 本场跳过该入区增益。填入获得后实际累计的适用区域次数 |
| 警告 | 使用库存估值的藏品缺少 `topic.scraps` | 沿用估值 `0`。填写移动前库存与已经结算的 `value` |
| 警告 | 绑定类藏品未配置 `entry.char_buffs` | 未计入对应既有增益。填写已经确认的来源和本场受益者 |
| 警告 | 有随机目标藏品，未配置 `entry.random_targets` | 由原版随机选择。要复现已知目标时，明确填写藏品和本场角色 |
| 警告 | 持有白模鸟、涂装黎博利或白模鱼，未用加工品进入或当前为追猎 | 本场不触发这项移动效果。按真实移动方式和地图状态填写 |
| 警告 | 队伍默认技能等级或专精超过角色上限 | 生效清单显示调整后的数值，可按角色分别填写 |
| 提示 | 有宝箱候选格但省略 `box_layout` | 用 `catalog stage <id>` 查询可选格和装置类型，可显式留空 |
| 提示 | 有随机特殊敌人事件但省略 `special_enemies` | 从关卡详情选择事件，也可以明确填空列表 |
| 提示 | 有可切换的追猎变种 | 用 `topic.is_hunting` 明确选择 |
| 提示 | 沙尘生效但省略 `topic.wind_direction` | 可指定风向，省略时沿用原版选择 |
| 提示 | 当前为黑潭但省略 `variations` | 可查询并选择一项乌托邦，或明确填写空列表 |

默认仅阻断错误拒绝通过。需要警告也阻止通过时，使用 `validate`、`run` 或 `start` 的 `--strict`。联动提示说明可选配置。

## 十、与冻结输入（`arkrogue-battle-input-v1`）的关系

公共入场配置编译到 `roguelike.entry`。主题 6 的零件库存和风向写到可选的 `roguelike.topic_entry`。冻结输入绑定生成时的材料与目录身份。若切换材料或旧目录完成升级后，当前身份与冻结输入不再匹配，请用原规格重新校验并导出冻结输入。仅重跑 `setup` 不意味着需要重建同一份材料；参见[客户端兼容与材料复用](client-compatibility.md)。

- **入口 1（规格文件）**：面向日常配置与人工编写，由 `arkrogue validate` / `run` / `start` 自动投影并编译为冻结输入。
- **入口 2（`--frozen <battle-input.json>`）**：面向外部工具直接提交绑定了 `material_version`、`catalog_sha256`、`source_manifest_sha256` 的冻结输入（`arkrogue-battle-input-v1`）。
- 如需获取某一规格对应的标准冻结输入，可直接运行 `arkrogue validate <spec.json> --json` 并提取其中的 `battle_input` 字段；详细契约见 [Player v1 契约](../integration/protocol-v1.md)。
