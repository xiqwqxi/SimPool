# 第三方组件

| 组件 | 来源和许可 |
| --- | --- |
| MinHook 1.3.4 | BSD-2-Clause，附带指令解码器声明。见 [MinHook 声明](src/arkrogue/player/native/licenses/minhook.txt)、[上游标签](https://github.com/TsudaKageyu/minhook/tree/v1.3.4)和[源码 ZIP](https://github.com/TsudaKageyu/minhook/archive/refs/tags/v1.3.4.zip)。 |
| LZ4AK | 原生解码器参考 Ark-Unpacker v5.2.0（修订 `4b6f918cefe49597b127c29b25e4e987afcbed8e`）。BSD-3-Clause 完整文本见 [Ark-Unpacker 声明](src/arkrogue/materials/formats/licenses/ark-unpacker.txt)。 |
| Python 3.12.7 | Python Software Foundation License。便携包保留官方嵌入式发行的 `python/LICENSE.txt`。 |
| UnityPy 1.25.4 | MIT。用于读取本地材料中的 Unity 对象。 |
| PyMongo 4.19.0 | Apache-2.0。用于读取 BSON。 |
| jsonschema 4.23.0 | MIT。用于校验配置与 Player 契约。 |
| cryptography 43.0.0 | Apache-2.0 或 BSD-3-Clause。用于检查本地材料签名。 |
| Visual C++ 运行组件 | 原生 Player 需要 Microsoft Visual C++ x64 可再发行组件。Microsoft 的许可适用于该组件。 |

根据 GNU AGPL-3.0 第 6 条，便携包在 `dependencies/sources/minhook-1.3.4/` 提供静态链接所用 MinHook 的完整对应源码。上游源码 ZIP 的 SHA-256 为 `172708123daa0c98d20d3a980b16a50be14af243dc95dee6f79c24193ad010e4`，构建与发布使用同一份锁定配置。[profile.json](src/arkrogue/release/profile.json)

便携包包含 20 个直接与传递 Python 依赖，包括 Pillow、astc-encoder-py、etcpak、texture2ddecoder 和 tpk_ar。各发行包的许可文件及元数据保留在 `dependencies/python-tools/*.dist-info/` 对应目录中。音频文件导出依赖由 UnityPy 按需导入。版本与发行文件摘要见 [requirements.lock](src/arkrogue/release/requirements.lock) 和 [wheels.json](src/arkrogue/release/wheels.json)。

## Unity Built Player

可用 [空白工程模板](unity_player_template) 和 Unity 2021.3.39f1 自行构建 Windows x64 IL2CPP Player。完整构建归档内含项目的空场景及其 Unity 运行组件，适用构建者所接受的 Unity 条款。主程序便携包与此归档独立。[Unity Editor 软件条款](https://unity.com/legal/terms-of-service/software-legacy)

官方客户端代码和游戏资料由使用者从自己的安装目录导入，许可归原权利人。运行适配通过二进制镜像和元数据身份匹配，兼容性摘要见 [compatibility.json](src/arkrogue/materials/compatibility.json)，索引、表字段声明及转换结果均在本地数据目录生成。项目的附加许可见 [NOTICE](NOTICE)。
