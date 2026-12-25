# 组件和来源

| 组件 | 来源与说明 |
| --- | --- |
| SimPool 驱动、CLI 和示例 | 从 AKMW 分离，沿用 [MITNC-1.0](LICENSE)。此许可含 NO CLAUDE 条款。第三方组件各自保留原许可。 |
| ArkRogue 及其修改版 Player | [上游基线 3c442ba](https://github.com/seeastar/arkrogue/tree/3c442ba9e11a6f2afc1a72848f3b722bb4819cbd)，[对应源码](vendor/arkrogue/)，[AGPL-3.0-or-later](vendor/arkrogue/LICENSE)，[修改说明和附加许可](vendor/arkrogue/NOTICE)。详见[上游第三方组件表](vendor/arkrogue/THIRD_PARTY.md)。 |
| MinHook | [1.3.4 源码](native/framework/third_party/minhook-1.3.4/) 和 [许可](native/framework/third_party/minhook-1.3.4/LICENSE.txt)，随 Player 静态链接。 |
| Ark-Unpacker | [LZ4AK 格式实现及说明](vendor/arkrogue/src/arkrogue/materials/formats/)，[许可](vendor/arkrogue/src/arkrogue/materials/formats/licenses/ark-unpacker.txt)。 |
| Rust | [标准库及第三方声明](licenses/rust/)。 |
| CPython 3.12.7 | [官方嵌入式发行版](https://www.python.org/ftp/python/3.12.7/python-3.12.7-embed-amd64.zip)，许可随便携包位于 `runtime.zip/py/LICENSE.txt`。 |
| Python 依赖 | [ArkRogue 版本锁](vendor/arkrogue/src/arkrogue/release/requirements.lock)、[上游摘要](vendor/arkrogue/src/arkrogue/release/wheels.json)、[本次补充及覆盖](tools/runtime.lock.json)。每个发行包的许可及元数据保留在 `runtime.zip/installation/python-tools/*.dist-info/`。UnityPy 的可选音频导出依赖改为按需导入，修改见[打包脚本](tools/pack_runtime.py)。 |

运行时独立启动 ArkRogue。空白 Unity Player 和游戏客户端均由用户在安装时另行提供或准备，未随此仓库及发行包分发。原生组件重建见[构建说明](docs/BUILD.md)。
