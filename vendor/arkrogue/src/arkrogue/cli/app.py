"""Command-line interface for local roguelike battles."""

import argparse
import json
from pathlib import Path
import sys

ArkRogue = None


def _load(path):
    from arkrogue.core.wire_ids import INPUT_FILE_LIMIT

    with path.open("rb") as stream:
        value = stream.read(INPUT_FILE_LIMIT + 1)
    if len(value) > INPUT_FILE_LIMIT:
        raise ValueError(f"输入超出字节上限：{path}")
    return json.loads(value)


def _publish(value):
    print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)


def _source(parser, *, named=False):
    inputs = parser.add_mutually_exclusive_group()
    if named:
        inputs.add_argument("--spec", type=Path, help="arkrogue-spec-v1 单场规格 JSON")
    else:
        inputs.add_argument(
            "spec", type=Path, nargs="?", help="arkrogue-spec-v1 单场规格 JSON"
        )
    inputs.add_argument(
        "--frozen", type=Path, help="已冻结的 arkrogue-battle-input-v1 JSON"
    )


def _battle_flags(parser):
    parser.add_argument(
        "--enable-control", action="store_true", help="启用 BattleDevChannel 实时控制"
    )
    parser.add_argument(
        "--enable-diagnostics",
        action="store_true",
        help="启用原版日志、BGM 与资源诊断采集",
    )
    parser.add_argument(
        "--review-result", action="store_true", help="保留原版结算界面，等待窗口内确认"
    )


def _validation_flags(parser, *, battle=False):
    parser.add_argument("--strict", action="store_true", help="存在生效警告时拒绝通过")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整校验结果")
    if battle:
        parser.add_argument(
            "--dry-run", action="store_true", help="仅执行战前校验，不启动或提交战斗"
        )


def _parser():
    from .session_cmd import add_session_commands
    from .axis_cmd import add_axis_commands

    parser = argparse.ArgumentParser(
        prog="arkrogue",
        description="游戏单场战斗模拟命令行工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "环境与目录\n  setup 初始化环境，catalog 查询可用配置。\n\n"
            "战前配置与手操开战\n  validate 检查规格，run 打开单场窗口，serve / start 复用窗口，session 管理会话。\n\n"
            "自动化、AI Agent 与帧级控制\n  observe 读取战斗状态，control 通过启用控制的 Player 操作战斗。\n\n"
            "所有命令均可使用 --state <目录> 指定材料与缓存位置。"
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="命令")
    setup = commands.add_parser(
        "setup", help="初始化客户端材料、目录、Unity 运行时与公共环境"
    )
    setup.add_argument(
        "--client", type=Path, help="本机官方 PC 客户端目录（默认自动探测）"
    )
    setup.add_argument(
        "--unity-runtime",
        type=Path,
        help="空白 Unity 2021.3.39f1 Built Player 目录或归档 ZIP",
    )
    setup.add_argument(
        "--no-download", action="store_true", help="缺少缓存时禁止联网下载 Unity 运行包"
    )
    catalog = commands.add_parser("catalog", help="查询主题、关卡、干员与藏品目录")
    catalog.add_argument(
        "kind",
        metavar="类别",
        help="topics、topic、stages、stage、operators、relics、squads 或主题声明的类别",
    )
    catalog.add_argument("identifier", nargs="?", help="主题或关卡标识")
    catalog.add_argument("--topic", help="主题标识")
    catalog.add_argument("--query", help="按关键词过滤目录")
    catalog.add_argument("--limit", type=int, help="最多返回的条数")
    catalog.add_argument(
        "--full", action="store_true", help="包含完整波次、路线和地图数据"
    )
    catalog.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    status = commands.add_parser("status", help="查看本地环境与常驻 Player")
    status.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    draft = commands.add_parser("draft", help="根据关卡、干员和可选配置起草规格")
    _quick_flags(draft, required=True)
    draft.add_argument("--out", type=Path, help="将规格保存为 JSON 文件")
    draft.add_argument("--validate", action="store_true", help="同时运行战前校验")
    _validation_flags(draft)
    validate = commands.add_parser("validate", help="校验单场规格 JSON 并预览生效摘要")
    validate.add_argument("spec", type=Path, help="arkrogue-spec-v1 规格文件路径")
    _validation_flags(validate)
    run = commands.add_parser("run", help="运行单场战斗并在归档结束后退出")
    _source(run)
    _battle_flags(run)
    _validation_flags(run, battle=True)
    run.add_argument(
        "--pause-on-start",
        action="store_true",
        help="战斗进入可操作状态后自动暂停（需与 --enable-control 同用）",
    )
    _quick_flags(run)
    serve = commands.add_parser("serve", help="启动常驻 Player 等待多场战斗提交")
    _source(serve, named=True)
    _battle_flags(serve)
    serve.add_argument("--topic", help="指定常驻 Player 的主题")
    serve.add_argument(
        "--detach", action="store_true", help="在后台启动，就绪后返回终端"
    )
    start = commands.add_parser("start", help="向常驻 Player 提交下一场战斗")
    start.add_argument(
        "--pid",
        type=int,
        help="目标 Player 进程 PID（默认查找当前数据目录的唯一常驻会话）",
    )
    _source(start)
    _quick_flags(start)
    _validation_flags(start, battle=True)
    add_session_commands(commands)
    add_axis_commands(commands)
    ui = commands.add_parser("ui", help="启动本地浏览器可视化配置与开战界面")
    ui.add_argument(
        "--host",
        default="127.0.0.1",
        help="监听地址（仅限本机回环，默认 127.0.0.1）",
    )
    ui.add_argument(
        "--port",
        type=int,
        default=0,
        help="监听端口（默认 0，自动分配空闲端口）",
    )
    ui.add_argument(
        "--no-browser",
        action="store_true",
        help="启动服务但不自动打开系统浏览器",
    )
    return parser


def _quick_flags(parser, *, required=False):
    parser.add_argument("--topic", help="选择主题")
    parser.add_argument("--stage", required=required, help="选择关卡编号或唯一中文名")
    parser.add_argument(
        "--op",
        action="append",
        required=required,
        help="干员编号或名称，可用 干员:技能序号，可重复",
    )
    parser.add_argument("--squad", help="分队编号或名称")
    parser.add_argument(
        "--relic", action="append", help="藏品编号或名称，可用 藏品:层数，可重复"
    )
    parser.add_argument("--level", help="干员等级（整数或 max）")
    parser.add_argument("--mastery", type=int, help="干员技能专精等级（0–3）")
    parser.add_argument(
        "--module", help="模组（0、max 或包含 id 和 level 的 JSON 对象）"
    )
    parser.add_argument("--trust", type=int, help="干员信赖百分比（0–200）")
    parser.add_argument("--seed", type=int, help="随机种子（0–2147483646）")


def _growth(args):
    result = {
        key: getattr(args, key)
        for key in ("level", "mastery", "module", "trust")
        if getattr(args, key, None) is not None
    }
    if "level" in result and result["level"] != "max":
        result["level"] = int(result["level"])
    if "module" in result and result["module"] != "max":
        result["module"] = json.loads(result["module"])
    return result


def _draft(args, service):
    if not args.stage or not args.op:
        raise ValueError("快捷规格需要同时填写 --stage 和至少一个 --op")
    return service.draft_spec(
        args.topic,
        stage=args.stage,
        operators=args.op,
        defaults=_growth(args) or None,
        squad=args.squad,
        relics=args.relic,
        seed=args.seed,
    )


def _battle_request(args, service):
    quick_roster = any(
        getattr(args, name, None) is not None for name in ("op", "squad", "relic")
    )
    overrides = {
        **_growth(args),
        **{
            key: getattr(args, key)
            for key in ("stage", "seed")
            if getattr(args, key, None) is not None
        },
    }
    if args.frozen:
        if quick_roster or overrides or (args.command != "serve" and args.topic):
            raise ValueError("冻结输入不能叠加快捷规格参数")
        return {"kind": "frozen", "value": _load(args.frozen)}
    if args.spec:
        if quick_roster or (args.command != "serve" and args.topic):
            raise ValueError("规格文件不能与 --topic、--op、--squad 或 --relic 混用")
        return {"kind": "spec", "value": _load(args.spec), "overrides": overrides}
    if args.command == "serve":
        return None
    return {"kind": "spec", "value": _draft(args, service)}


def _print_report(result, args, *, stream):
    from .report import format_validation_report

    output = (
        json.dumps(result, ensure_ascii=False, allow_nan=False)
        if args.json
        else format_validation_report(result, strict=args.strict)
    )
    print(output, file=stream, flush=True)


def _rejected(result, strict):
    return not result["valid"] or (strict and bool(result["warnings"]))


def _host_flags(args):
    return {
        "control": args.enable_control,
        "diagnostics": args.enable_diagnostics,
        "review": args.review_result,
        "publish": _publish,
    }


def main(argv=None):
    # Accept the data directory before or after any subcommand.
    location = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    location.add_argument("--state", type=Path)
    paths, remaining = location.parse_known_args(argv)
    parser = _parser()
    args = parser.parse_args(remaining)
    from arkrogue.core.errors import RemoteError, diagnostic

    def progress(message, *unused, **details):
        print(message, file=sys.stderr, flush=True)

    service = None
    try:
        service_type = ArkRogue
        if service_type is None:
            from arkrogue import ArkRogue as service_type

        if args.command == "axis":
            from .axis_cmd import axis_command

            return axis_command(
                args,
                state=paths.state,
                service_factory=lambda: service_type(
                    state=paths.state, progress=progress
                ),
                publish=_publish,
            )
        if args.command == "ui":
            from arkrogue.ui import run_ui_server

            return run_ui_server(
                state=paths.state,
                host=args.host,
                port=args.port,
                open_browser=not args.no_browser,
            )
        service = service_type(state=paths.state, progress=progress)
        if args.command == "setup":
            _publish(
                service.setup(
                    client=args.client,
                    unity_runtime=args.unity_runtime,
                    allow_download=not args.no_download,
                )
            )
        elif args.command == "status":
            result = service.status()
            if args.json:
                _publish(result)
            else:
                from .report import format_status

                print(format_status(result))
        elif args.command == "catalog":
            if args.identifier and args.kind not in {"topic", "stage"}:
                raise ValueError("只有 topic 和 stage 接受位置标识")
            if (
                args.identifier
                and args.kind == "topic"
                and args.topic
                and args.identifier != args.topic
            ):
                raise ValueError("主题标识与 --topic 不一致")
            result = service.query_catalog(
                args.kind,
                args.identifier,
                topic_id=args.topic,
                full=args.full,
                query=args.query,
                limit=args.limit,
            )
            grouped = (
                isinstance(result, dict)
                and result
                and all(
                    isinstance(rows, list)
                    and all(isinstance(row, dict) for row in rows)
                    for rows in result.values()
                )
            )
            if grouped and not args.json:
                from .report import format_catalog_groups

                fields = service.describe_topic(args.topic)["fields"]
                print(format_catalog_groups(args.kind, result, fields))
            elif args.json or isinstance(result, dict):
                _publish(result)
            else:
                for row in result:
                    label = row.get("id") or row.get("stage_id") or row.get("name")
                    print(label, row.get("name", label), sep="\t")
        elif args.command == "draft":
            spec = _draft(args, service)
            result = service.validate(spec) if args.validate else None
            rejected = result is not None and _rejected(result, args.strict)
            if args.out and not rejected:
                from arkrogue.core.files import atomic_json

                atomic_json(args.out, spec)
            if args.json and result is not None:
                _publish({"spec": spec, "validation": result})
            elif not args.out or args.json:
                _publish(spec)
            elif not rejected:
                print(f"已保存规格 {args.out}")
            if result is not None and not args.json:
                _print_report(result, args, stream=sys.stderr)
            return int(rejected)
        elif args.command == "validate":
            result = service.validate(_load(args.spec))
            _print_report(result, args, stream=sys.stdout)
            return int(_rejected(result, args.strict))
        elif args.command == "serve":
            if args.detach:
                from arkrogue.player.resident import launch_detached

                # Strip the flag and abbreviations accepted by argparse.
                foreground = [
                    arg
                    for arg in remaining
                    if not (arg.startswith("--d") and "--detach".startswith(arg))
                ]
                _publish(launch_detached(service.state, foreground))
            else:
                request = _battle_request(args, service)
                source = {} if request is None else {request["kind"]: request["value"]}
                service.serve(topic_id=args.topic, **source, **_host_flags(args))
        elif args.command in {"run", "start"}:
            request = _battle_request(args, service)
            result = service.validate_request(request)
            rejected = _rejected(result, args.strict)
            if args.dry_run or rejected:
                _print_report(
                    result, args, stream=sys.stdout if args.dry_run else sys.stderr
                )
                return int(rejected)
            from .report import format_preflight_stderr

            print(format_preflight_stderr(result), file=sys.stderr, flush=True)
            if args.command == "run":
                service.run(
                    frozen=result["battle_input"],
                    pause=args.pause_on_start,
                    **_host_flags(args),
                )
            else:
                _publish(service.start(frozen=result["battle_input"], pid=args.pid))
        else:
            from .session_cmd import session_command

            session_command(args, service, _publish)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        item = (
            error.diagnostic
            if isinstance(error, RemoteError)
            else diagnostic(
                error,
                domain="cli",
                phase=args.command,
            )
        )
        print(json.dumps(item.to_dict(), ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
    return 0
