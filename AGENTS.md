# SimPool 调用约定

- Windows x64。在本目录运行 `.\sim.cmd`。若找不到客户端，向使用者询问游戏安装目录。目录中应有 `GameAssembly.dll` 和以 `_Data` 结尾的数据文件夹。无需账号密码。
- 先运行 `.\sim.cmd doctor`。若未配置，使用 `.\sim.cmd setup --client "<客户端目录>"`。初次运行可能需要下载便携依赖和空白 Unity 运行包，详见 [README](README.md)。`doctor` 只查文件与配置，初始化后跑 `.\sim.cmd demo` 检查完整流程。
- 用 `.\sim.cmd stages 7-18` 确定内部 ID。以 [1-7](examples/1-7.json) 为格式参考。不要按编号猜内部 ID，不要直接把第三方操作轴当成本格式。
- 小批先用 `.\sim.cmd python examples/batch.py --dry-run --count 2` 检查候选。实际运行用 `.\sim.cmd start <计划路径> --out runs/<新任务名> --confirm`。并行数不超过已准备的槽位。批任务依 [API](docs/API.md) 读 UTF-8 JSON 或 JSONL。进度消息在 stderr。
- 每帧按输入顺序执行部署、技能和撤退，重复目标交给原生逻辑判断。参考[同格替换示例](examples/same-frame-refund.json)，检查每步的 `applied_frame` 和 `effect`。不要为消除拒绝而自动将操作移到下一帧。
- 退出码为零也要核对 `phase`、`finished`、`counts` 和逐局回执。区分失败、超时、无效输入、策略提前停止和自然战败。只对独立复核成功的局报告 `confirmed`。未验证实机时明确说明。
- 默认静音、少量记录。每次使用新任务目录。恢复用 `resume`，停止用 `stop`。禁止将客户端、运行目录、凭据、私人路径或本地导出表加入提交或分发包。
- 普通关默认筛选和独立复核保留确定性。核对单局回执中的 `standard.aligned_clock=true` 和 `standard.deterministic=true`。带词条的特殊关沿用原逻辑，无需检查 `standard`。
- 普通关做单步对照时，用相同输入在新任务中加 `--client-clock --record full`，核对 `standard.client_clock=true`、动作回执和关键事件。不要与 `--confirm` 或 `--normal-opening` 混用。
- 旧任务用 `verify` 审计，已有复核记录用 `confirm <任务目录> --audit-only` 检查。续跑使用原版本和原时钟，新版复测新建任务。
- 开发验证可用 Python 3.12+ 安装 `.[dev]` 后执行 `python -m pytest -q tests`。改动原生组件时同步更新构建锁，详见 [BUILD](docs/BUILD.md)。
