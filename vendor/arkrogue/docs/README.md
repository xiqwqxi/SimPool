# ArkRogue 文档

## 使用者

- [快速上手](guide/getting-started.md)：准备本机环境，用同一常驻 Player 连打两场。
- [浏览器配置界面](guide/web-ui.md)：用 `arkrogue ui` 或 `arkrogue-ui.cmd` 在本地浏览器手选配置并复用常驻窗口开战。
- [客户端与材料兼容](guide/client-compatibility.md)：不同渠道的客户端路径探测、适配基线、热更后的材料复用。
- [命令手册](guide/cli.md)包含参数、退出码和故障定位。
- [战斗规格](guide/battle-spec.md)解释关卡、编队和入场字段。

## 集成者

- [自己做上层 UI](integration/automation.md#自己做上层-ui)：用现有 CLI 选关、校验、开战和切关。
- [安装 AI Skill](integration/automation.md#安装-ai-skill)：让 AI 帮填规格，在确认前停在草案。
- [观察与控制](integration/automation.md#观察与控制)：查询战况、等待条件和使用 Python 客户端。
- [Player v1 契约](integration/protocol-v1.md)给出命名管道和机器定义。

## 开发者

- [特殊关卡 7-18 与 H11-1 的独立战斗实验](development/recalrune-lab.md)提供本地复跑、证据核对与 AKMW 时刻决策。

- [架构](../ARCHITECTURE.md)定义模块职责、依赖和数据目录。
- [构建与发布](development/build-and-release.md)列出构建、检查和打包流程。
- [黑流树海规则](development/topics/rogue-6.md)记录规则来源、效果计算与单场转换范围。
- [独立 Player 作战轴（实验）](development/battle-axis.md)：源码构建的手操与代理部署验证，不是常驻切关的前置步骤。
