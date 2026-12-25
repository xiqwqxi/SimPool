# ArkRogue 架构

ArkRogue 通过 Windows x64 命令行协调四个引擎，并在独立 Player 中启动原版战斗。入口为 `arkrogue.cmd`、`arkr.cmd` 和 `python -m arkrogue`。

| 模块 | 职责 |
| --- | --- |
| `cli` | 解析请求并编排安装、编配、资源接入和战斗会话 |
| `materials` | 发现客户端，校验身份和签名，固定材料，生成目录并登记版本 |
| `spec` | 通过主题注册表校验规格，使用只读目录和关卡回调编译冻结输入及诊断 |
| `assets` | 规划、转换和部署公共环境与单场资源，校验共享库存并回收缓存 |
| `player` | 管理独立进程、生命周期、观察、控制和原版战斗接入 |
| `core` | 提供路径、文件、租约、错误和跨模块契约 |
| `release` | 锁定发行依赖和外部组件 |

CLI 和外部 Python 界面通过公开门面 `arkrogue.ArkRogue` 调用同一套功能。目录发现使用 `status`、`list_topics`、`describe_topic`、`query_catalog`，战前配置使用 `draft_spec` 和 `validate`，运行和观察使用 `run`、`serve`、`start`、`session`、`observe` 和 `control`。门面复用已解析目录，按文件身份检测更新，并支持用 `with ArkRogue(state)` 释放关卡读取器。资源引擎读取材料引擎提供的固定文件和目录。规格引擎接收只读输入。Player 宿主通过 ResourceBridge 接收部署、准备记录和场景映射能力。候选 Player 到达 `EnvironmentReady` 并发布场景映射后，材料引擎原子启用该版本。

公共角色等资料位于 `catalog/<版本>/common-catalog.json`，各主题位于 `catalog/<版本>/topics/<主题编号>.json`。材料层读取签名原表并运行目录提取器。规格层注册各主题的 Schema、字段元数据、编译与摘要规则，并把主题资源清单通过门面传给资源引擎。组合目录摘要取公共文件和所选主题文件的 SHA-256，用冒号拼接后再计算 SHA-256。编辑或新增其他主题的目录不会改变当前主题的组合摘要。

冻结输入绑定材料版本、目录摘要和来源清单摘要。战前校验可以在常驻 Player 持有租约期间只读运行。每场仅增量接入同一库存身份下已验证的文件。`run` 和 `serve` 持有数据目录的独占写入租约，子进程显式继承。本机回环连接转发常驻请求，观察和控制连接原生命名管道。[Player v1 契约](docs/integration/protocol-v1.md)

目录查询使用 `cache/catalog-index/<版本>/catalog.sqlite`。索引以发布的目录 JSON 为准，包含分条数据、关卡摘要和规划时读取的原版表记录。关卡摘要绑定目录、固定材料与生成时已核对的关卡包身份，命中时可离线查询。本地依赖变化时重新生成对应摘要。初始化期间批量写入关卡摘要与规划表记录，缓存缺失时按需读取对应资料。

资源准备优先选用匹配版本的固定文件，也可将已核对的官方资源包转换后直接发布到 `cache/player-resources/`。已发布的清单和共享库存提供重复开战所需的资产，部署阶段从受管目录读取。在同一卷上，不可变运行文件可通过硬链接共享磁盘空间。

| 数据位置 | 内容 |
| --- | --- |
| `materials/`、`catalog/` | 固定材料、索引和目录 |
| `cache/` | 绑定版本的场景映射、Unity 组件及公共和单场资源记录 |
| `runtime/player/` | 当前运行部署 |
| `records/` | 单场输入、结果和作战记录 |

源码默认使用 `.local/`，便携版默认使用 `%LOCALAPPDATA%/ArkRogue`。显式 `--state` 优先。程序、官方客户端材料和 Unity 归档分别维护。

## 多主题扩展点

| 位置 | 新主题需要提供的内容 |
| --- | --- |
| `materials/catalog/topics/` | 注册关卡分组规则和扩展目录提取器。材料层从固定材料生成主题目录。 |
| `spec/topics/` | 注册配置 Schema、字段说明、战斗编译规则和摘要。 |
| `assets` | 在主题规格中声明资源清单，由应用门面传给资源引擎，用于准备主题和单场资产。 |
| `player/native` | 按需为特殊失败面板登记主题及其插件类型。主题入场数据沿用 Player v1 的可选 `topic_entry` 字段。 |
