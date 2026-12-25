"""CLI access to the resident coordinator and the Player channels."""

from arkrogue.player.control_options import DIRECTIONS, SPEED_LEVELS


def add_session_commands(commands):
    group_help = {
        "control": "实时控制战斗（需启动时带 --enable-control）",
        "observe": "只读观察战斗快照、单位、波次与事件（Observation API v1）",
        "session": "管理托管 Player 会话生命周期（status/end/restart/quit）",
    }
    action_help = {
        "map": "查询地图地块（默认打印 ASCII 地图，加 --json 输出原始数据）",
        "state": "查询当前费用、生命、波次、手牌与场上单位态势",
        "pause": "暂停战斗逻辑帧",
        "resume": "恢复战斗运行",
        "speed": "切换战斗倍速（standard 或 fast）",
        "step": "精确步进指定帧数或秒数后暂停",
        "deploy": "部署指定手牌干员到目标格与朝向",
        "skill": "开启已部署干员技能",
        "withdraw": "撤退已部署干员",
        "wait": "轮询直到满足 --until 条件表达式后自动暂停",
        "diagnostics": "增量读取原版日志、BGM 与资源诊断（需 --enable-diagnostics）",
        "snapshot": "读取当前战斗快照",
        "units": "分页读取场上我方或敌方单位属性",
        "waves": "读取波次调度组、计划数量与已出场数量",
        "events": "按游标增量读取生命周期、波次与敌人事件",
        "status": "查询当前 Player 宿主会话状态",
        "end": "结束当前战斗并回到 EnvironmentReady",
        "restart": "重新开始当前战斗",
        "quit": "退出 Player 并结束常驻宿主进程",
    }
    for group, actions in {
        "control": (
            "map",
            "state",
            "pause",
            "resume",
            "speed",
            "step",
            "deploy",
            "skill",
            "withdraw",
            "wait",
            "diagnostics",
        ),
        "observe": ("snapshot", "units", "waves", "events"),
        "session": ("status", "end", "restart", "quit"),
    }.items():
        parser = commands.add_parser(group, help=group_help[group])
        parser.add_argument(
            "--pid",
            type=int,
            help="目标 Player 进程 PID（默认查找当前数据目录的唯一常驻会话）",
        )
        action = parser.add_subparsers(dest="action", required=True, metavar="动作")
        for name in actions:
            sub = action.add_parser(name, help=action_help[name])
            sub.add_argument("--json", action="store_true", help="以 JSON 格式输出")
            if name == "units":
                sub.add_argument(
                    "kind", choices=("character", "enemy"), help="单位集合类型"
                )
                sub.add_argument(
                    "--offset", type=int, default=0, help="分页起始偏移（默认 0）"
                )
            if name in {"events", "diagnostics"}:
                sub.add_argument(
                    "--after", type=int, default=0, help="增量读取起始游标（默认 0）"
                )
            if name == "speed":
                sub.add_argument(
                    "level", choices=SPEED_LEVELS, help="倍速档位（standard 或 fast）"
                )
            if name == "step":
                target = sub.add_mutually_exclusive_group(required=True)
                target.add_argument(
                    "--frames", type=int, help="步进逻辑帧数（1–18000）"
                )
                target.add_argument(
                    "--seconds", type=float, help="步进战斗秒数（0.03–600）"
                )
                sub.add_argument(
                    "--timeout",
                    type=float,
                    default=30,
                    help="等待步进完成超时秒数（默认 30）",
                )
                sub.add_argument(
                    "--no-wait", action="store_true", help="仅发送步进指令，不等待完成"
                )
            if name in {"deploy", "skill", "withdraw"}:
                sub.add_argument(
                    "target", help="干员原版 ID（如 char_123_fang）或实例/手牌 UID"
                )
            if name == "deploy":
                sub.add_argument("row", type=int, help="目标行坐标")
                sub.add_argument("col", type=int, help="目标列坐标")
                sub.add_argument("direction", choices=DIRECTIONS, help="部署朝向")
            if name == "wait":
                sub.add_argument(
                    "--until",
                    required=True,
                    help="等待条件，如 cost>=20、skill:char_123_fang、finished",
                )
                sub.add_argument(
                    "--timeout", type=float, default=60, help="等待超时秒数（默认 60）"
                )


def session_command(args, service, publish):
    if args.command == "session":
        publish(service.session(args.action, pid=args.pid))
        return
    dispatch = service.observe if args.command == "observe" else service.control
    arguments = {
        "units": ("kind", "offset"),
        "events": ("after",),
        "diagnostics": ("after",),
        "speed": ("level",),
        "deploy": ("target", "row", "col", "direction"),
        "skill": ("target",),
        "withdraw": ("target",),
    }
    if args.action == "wait":
        result = dispatch("wait_until", args.until, timeout=args.timeout, pid=args.pid)
    elif args.action == "step":
        result = dispatch(
            "step",
            pid=args.pid,
            frames=args.frames,
            seconds=args.seconds,
            timeout=args.timeout,
            wait=not args.no_wait,
        )
    else:
        result = dispatch(
            args.action,
            *(getattr(args, name) for name in arguments.get(args.action, ())),
            pid=args.pid,
        )
    if args.action == "map" and not args.json:
        from arkrogue.player.dev_control import render_ascii_map

        print(render_ascii_map(result))
    else:
        publish(result)
