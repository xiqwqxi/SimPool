# 离线独立 Player 作战轴

作战轴可在启动 Player 前准备、校验并归档。本功能与账号下的作战记录没有关系，也不连接或修改运行中的官方客户端。要比较原版手操与原版代理，需使用同一份能被两种模式表达的计划，分别对照各自的原版语义；并不要求两边打成同样的结果。

这是带 `axis` 子命令的源码构建功能。[Windows 便携包 v0.1.0-alpha.1](https://github.com/seeastar/arkrogue/releases/tag/v0.1.0-alpha.1) 早于该功能。以下命令要求 CLI 与独立 Player 来自支持作战轴的同一构建；同帧部署能否通过，仍须按文末的 Windows 用例核验。

## 输入与命令

需要项目已生成的冻结战斗文档 `battle-input.json` 和单独的[作战轴 JSON](../../schemas/cli/axis.schema.json)。也可从 `validate <规格文件> --json` 的成功报告中取出 `battle_input` 对象，单独保存为冻结文档；不要把整份报告当作输入。

`axis validate` 不启动 Player，只检查输入及所选模式能否表达这份轴；预检通过不等于已经按轴部署。`axis replay` 另起独立 Player，需要 Windows 和已准备的兼容材料。若此数据目录已有常驻 `serve`，先 `session quit` 释放目录，再用同一个 state 运行回放，不必重建一套材料。`--timeout` 是从提交后开始的轮询软超时，不计入资源准备，也不能保证卡在 Windows 管道时按点退出。

### 仅手操：暂停部署

把下面的样例保存为 `manual-axis.json`。它使用 `paused_ui`，只能给 `native-manual`，不能原样传给 `native-auto`。坐标、费用和阵容均需与自己的冻结战斗匹配。

```json
{
  "schema": "arkrogue-axis-v1",
  "actions": [
    {
      "action_id": "first",
      "frame": 100,
      "phase": "paused_ui",
      "seq": 0,
      "kind": "deploy",
      "slot": 0,
      "x": 2,
      "y": 3,
      "direction": "right"
    }
  ]
}
```

```powershell
arkrogue axis validate manual-axis.json --frozen battle-input.json --executor native-manual
arkrogue axis replay manual-axis.json --frozen battle-input.json --executor native-manual --timeout 600
```

### 双模式：共用队列作战轴

另备一份 `queue-axis.json`：所有动作使用 `queue`，并给出与该冻结输入及部署序列匹配的原版代理参考数据。只改上一例的 `phase` 不够，也不要用随手填写的时间戳或种子补全。两种模式使用**同一份轴文件和同一份冻结文件**，以便核对身份。

```powershell
arkrogue axis validate queue-axis.json --frozen battle-input.json --executor native-manual
arkrogue axis validate queue-axis.json --frozen battle-input.json --executor native-auto
```

两个预检均通过后再分别运行；记录各自输出的 `report` 路径，即使 `axis_verdict` 未通过也保留报告。

```powershell
arkrogue axis replay queue-axis.json --frozen battle-input.json --executor native-manual --timeout 600
arkrogue axis replay queue-axis.json --frozen battle-input.json --executor native-auto --timeout 600
```

### 字段与两种执行路径

- `slot` 是冻结输入 `operators` 的从零下标，不是会变化的手牌下标；`x` 为列、`y` 为行。首版只收部署。
- 按 `frame, seq` 严格递增，同帧只能指定一个阶段。`queue` 表示原版排队路径，`paused_ui` 表示暂停时原生界面操作，两者不能自动代换。
- `native-auto` 只接收 `queue`，须另外给出 `native_auto` 对象，包含 `schema: arkrogue-native-auto-v1`、`source_manifest_sha256`、`random_seed`、原版参考的 `journal_metadata`（`standardPlayTime`、`gameResult`、`remainingLifePoint`），以及按动作顺序的原始 `timestamps`。时间戳应来自与对应版本和动作相符的原版校准，项目不拿 `frame/30` 作转换。Player 记录原版代理实际完成的部署及顺序。时间戳相同的动作可能改变落地帧或顺序。无校准输入时不自动改用手操。
- `native-manual` 支持 `paused_ui` 部署。Player 在指定逻辑帧暂停，按顺序调用原生即时部署。每次核对实际落点、朝向、扣费和待处理队列后，才记录动作已生效。同帧动作处理完后，Player 恢复战斗。如果动作被拒绝或无法确认实际效果，本次回放结束。
- `native-manual` 的 `queue` 在目标逻辑帧的前一帧按计划顺序请求入队，目标帧从 1 开始。Player 通过原版部署调用确认实际消费帧、落点、朝向和生效帧，并按引擎实际执行的顺序记录。同帧动作也遵循这一流程。已有待处理操作时拒绝提交新一组，上一组消费结束后才请求下一组。

## 尝试报告

每局保存为 `records/axis/<attempt_id>/`，其中计划、原生逐条收据与报告是不同文件。准备层比较实际落盘冻结输入哈希，报告另外记用户传入的原始文件哈希。超时、手停或证据丢失保留已接收前缀；原版归档只有在核对到同一会话时才链接到报告。不自动重试、延后操作或回滚前序部署。共享 [Player 会话启动包](../../schemas/player/axis-session-start.schema.json) 不接收账号或历史作战身份。

`battle_outcome` 只来自对应会话的原版归档；`axis_verdict` 独立为 `pass`、`fail` 或 `unknown`。同时具备可信的原版胜利、所有动作的严格帧与顺序、完整收据和一致的有效种子，才返回 `pass` 和退出码 0。胜利但已证实动作迟到是 `fail`；胜利但只有入队证据仍是 `unknown`。退出码 1 表示未通过严格验证，130 表示中断。

把 `manual-report.json` 和 `auto-report.json` 换成这两次尝试实际输出的报告路径：

```powershell
arkrogue axis compare manual-report.json auto-report.json
```

`axis compare` 退出码 0 只表示报告可比较；请分别看两次尝试的 `battle_outcome` 和 `axis_verdict`。比较时要求两个报告的轴、冻结文件、准备文件、材料清单、Player 构建、关卡及有效种子匹配；不以配置的 seed 补缺失的实测 seed。只列第一处双方有证据的差异，如果前面有缺口，不声称这是实际第一处差异。

## Windows 实机验收

先以同一独立 Player、原版手操与原版代理各自作基准，检查开局、同进程新局、晚接入、普通分帧与同帧 A→B/B→A。还应检查 A、B 各自可部署但不可同时支付时的实际扣费和拒绝，并安排 N、N+1 帧作对照。检查中断、提前结算、队列残留、种子不一致与收据丢失。逐条确认接受、消费、落格的真实帧，只有当同一动作满足所有约束才纳入严格支持范围。

需要定位手操帧边界时，用独立的依赖目录副本构建只读时序版本：

```powershell
powershell.exe -NoProfile -File ./src/arkrogue/player/native/build.ps1 -VerifyAxisTiming -OutputDir "$testDependencies/player" -MinHookDir "$minHook"
Copy-Item "$testDependencies/player/build/ArkRoguePlayer-axis-timing-check.exe" "$testDependencies/player/ArkRoguePlayer.exe"
$env:ARKROGUE_DEPENDENCIES = $testDependencies
arkrogue --state "$testState" run --frozen "$fixture" --enable-control
```

以上变量指向专用于验收的本地路径。先观察开场，再暂停并拖卡，查测试数据目录下
`runtime/player/arkrogue-startup.log` 中的 `axis_timing_reference`。它只记录原版回调前后帧和队列，
不执行外部轴，也不能用来代替正式 Player 的验证。测试完成后恢复临时环境变量。

云端合成检查不覆盖 Unity 的帧边界、代理中断、暂停拖拽和原版结算，不能代替这组验收。本阶段不提供无头、加速、多 Player、seek 或自动搜轴。
