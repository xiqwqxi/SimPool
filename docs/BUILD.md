# 从源码构建

常规使用按[首次安装说明](../README.md)操作。以下步骤面向要修改原生逻辑或重建运行环境的人。导入客户端前就能构建。发布时务必使用干净工作树。

## Python 驱动

使用 Python 3.12 或更高版本。在项目根目录执行以下命令。驱动开发环境独立于运行 Player 的嵌入式解释器。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q tests
.\.venv\Scripts\ruff.exe check src tools examples tests
```

## 原生程序

此版使用 MSVC 14.51.36231、Windows SDK 10.0.26100.0 和 Rust 1.101.0 的 x86_64-pc-windows-msvc 工具链。安装带 C++ 桌面开发的 Visual Studio Build Tools，并确保 `rustc.exe` 和 Python 3.12 x64 在 PATH 中。MinHook 1.3.4 源码已放在项目根目录下的 `native/framework/third_party/`。

```powershell
Push-Location vendor/arkrogue
powershell.exe -NoProfile -File src/arkrogue/player/native/build.ps1 -Python (Get-Command python.exe).Source
powershell.exe -NoProfile -File src/arkrogue/materials/formats/build_lz4ak.ps1
Pop-Location
```

产物在 `vendor/arkrogue/.local/installation/`，分别为 `player/ArkRoguePlayer.exe`、`lz4ak-native/lz4ak_native.dll`。保留本机编译报告用于复查，勿将报告纳入分发。编译时间和工具链会影响摘要。仅对自己从已审阅源码生成、并验证静音行为的产物更新 [二进制锁](../tools/runtime.lock.json) 的 `native` 字段。

## 更新原生 Player

0.1.6 单独发布 `ArkRoguePlayer.exe`，沿用 0.1.2 归档里的 Python 环境和依赖。同步更新 `tools/bootstrap.ps1` 的 `$playerAsset` 地址和 `tools/runtime.lock.json` 的 Player 摘要。首次安装时会先校验依赖归档，再替换旧程序并核对新程序的摘要。测试本地编译产物时可将它放在 `sim.cmd` 旁，在新目录运行 `setup` 和 `doctor`。

普通关筛选和独立复核进程应在启动日志中写入 `experiment_aligned_clock_v1`，单局回执应包含 `standard.aligned_clock=true` 和 `standard.deterministic=true`。单步对照和回退实验不启用该时钟。切换原生程序或驱动后，请在新任务中按[时钟说明](API.md#普通关默认时钟)核对各模式。

## 可选的依赖重建

1. 按 [profile.json](../vendor/arkrogue/src/arkrogue/release/profile.json) 下载官方 Python 3.12.7 Windows x64 嵌入式 ZIP。使用 `wheels.json` 和 `tools/runtime.lock.json` 对应的 CPython 3.12 / win_amd64 wheel。后者补充驱动依赖和本次构建的 `tpk_ar`。提前在独立目录备好依赖。
2. 下面以仓库的 `dist` 为本地构建目录。`tpk_ar` 来自 PyPI 同版本源码包。构建工具版本可能影响 wheel 摘要，出现差异时应核对源包、构建环境和文件内容，保留自己的锁和对应许可证。

```powershell
New-Item -ItemType Directory -Force dist/wheels
$base = "vendor/arkrogue/src/arkrogue/release"
Get-Content "$base/requirements.lock" | Where-Object { $_ -notmatch '^tpk_ar==' } | Set-Content -Encoding ascii dist/requirements.txt
python -m pip download -d dist/wheels --platform win_amd64 --python-version 312 --implementation cp --abi cp312 --abi abi3 --abi none --only-binary=:all: --no-deps -r dist/requirements.txt pydantic==2.14.4 pydantic-core==2.50.5 filelock==3.32.7 typing-extensions==4.16.0 typing-inspection==0.4.5 annotated-types==0.8.0
$env:SOURCE_DATE_EPOCH = '1700000000'
python -m pip wheel --no-deps --no-cache-dir --wheel-dir dist/wheels tpk_ar==0.2.4
python tools/pack_runtime.py --python dist/python-3.12.7-embed-amd64.zip --wheels dist/wheels --native vendor/arkrogue/.local/installation --out dist/runtime.zip
```

3. `pack_runtime.py` 校验输入、排除调试文件、生成嵌入式搜索路径，并按上游便携版的方式让 UnityPy 音频导出器按需加载。重写 wheel 安装清单以匹配实际文件。输出包只含 Python、依赖及两个原生组件。
4. 如要换用自建依赖，在 `tools/bootstrap.ps1` 设置对应的归档地址和摘要。保留对应源码、各项许可和声明，使用新目录验证首次准备与 `demo`，不要分发运行目录。
