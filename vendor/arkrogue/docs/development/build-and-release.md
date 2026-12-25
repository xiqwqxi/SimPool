# 构建与发布

源码开发使用 Windows x64、Python 3.12、MSVC x64 Build Tools、Windows SDK 和 Rust MSVC 工具链。以下命令在仓库根目录执行。

```powershell
python -m pip install --no-deps -r src/arkrogue/release/requirements.lock
python -m pip install ruff==0.15.7
python -m pip install --no-deps -e .
python tools/check_opensource_hygiene.py
powershell.exe -NoProfile -File ./src/arkrogue/materials/formats/build_lz4ak.ps1
powershell.exe -NoProfile -File ./src/arkrogue/player/native/build.ps1
```

原生构建执行 C++ 契约检查。默认输出在 `.local/installation/`。Player 构建优先使用 AKMW 的 `native/framework/third_party/minhook-1.3.4`，单独构建时 MinHook 源码默认位于 `.local/installation/minhook/minhook-1.3.4`。修改机器定义后使用 `python tools/check_player_contract.py --write` 刷新绑定。

便携包构建需要在依赖缓存放置 [profile.json](../../src/arkrogue/release/profile.json) 对应的 Python 嵌入归档和 `wheels/` 下的[锁定 wheel](../../src/arkrogue/release/wheels.json)。默认缓存是 `.local/cache/release-dependencies`，可使用 `--dependency-cache` 传入其他目录。可以使用 Python 3.12 执行 `python -m pip download --dest .local/cache/release-dependencies/wheels --only-binary=:all: --no-deps -r src/arkrogue/release/requirements.lock`。构建工具核对 Python 归档及每个 wheel 的完整摘要。需要只组装和静态核对时，可传入 `--skip-smoke`。

源码模式需要读取材料时，可用 `ARKROGUE_DEPENDENCIES` 指向便携包的 `dependencies/`。UnityPy 的可选音频导出依赖在便携包中按需加载。

便携包构建默认从 `.local/installation/minhook/minhook-1.3.4` 读取 MinHook 源码。用 `--minhook <目录或 ZIP>` 传入构建 ArkRoguePlayer 时使用的源码目录，或传入 [profile.json](../../src/arkrogue/release/profile.json) 锁定的上游 ZIP。两种输入都会核对完整源码及许可，便携包将其放入 `dependencies/sources/minhook-1.3.4/`。

主程序 ZIP 包含对应源码、契约及组件声明。打包时排除根目录的 `AGENTS.md`，清理 Python 依赖中的 `.iobj`、`.ipdb` 和 `.pdb`，并检查安装后的扩展模块能否加载。Unity 归档通过[独立构建流程](../../unity_player_template/README.md)生成。

发布验收先在全新的 `--state` 执行快速上手，再验证常驻 Player 切关、观察、控制和退出。便携 ZIP 默认使用包内 Python 执行命令烟测。Unity 归档使用空白工程模板独立构建和发布。[快速上手](../guide/getting-started.md) · [Unity 模板](../../unity_player_template/README.md) · [第三方声明](../../THIRD_PARTY.md)
