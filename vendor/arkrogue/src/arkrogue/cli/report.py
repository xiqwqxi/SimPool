"""Render the same preflight result for interactive and scripted callers."""


def _messages(items):
    return [f"- {row['path']}  {row['message']}" for row in items]


def _active_effects(summary):
    return [row for row in summary["effects"] if row.get("active") is not False]


def _stage_label(stage):
    suffix = " · 追猎" if stage.get("is_hunting") else ""
    return f"{stage['name']}（{stage['id']}）{suffix}"


def _operator_label(label, frozen):
    parts = [
        f"{label['name']}  精英化 {frozen['phase']} · 等级 {frozen['level']}",
        f"潜能 {frozen['potential_rank'] + 1}",
    ]
    if "trust" in label:
        parts.append(f"信赖 {label['trust']}%")
    if frozen["skill_index"] >= 0:
        tier = f"等级 {frozen['skill_level']}"
        if "mastery" in label:
            tier = f"等级 {label['skill_level']} · 专精 {label['mastery']}"
        parts.append(f"技能 {frozen['skill_index'] + 1}（{tier}）")
    if module := frozen["module"]:
        parts.append(f"模组 {module['id']} {module['level']} 级")
    else:
        parts.append("无模组")
    return " · ".join(parts)


def format_validation_report(result, *, strict=False):
    errors, warnings = result["errors"], result["warnings"]
    allowed = result["valid"] and not (strict and warnings)
    status = "通过" if allowed else "未通过"
    lines = [f"战前校验{status}（{len(errors)} 项错误，{len(warnings)} 项警告）"]
    if strict and warnings:
        lines.append("严格模式要求处理全部生效警告。")
    for heading, items in (
        ("阻断错误", errors),
        ("生效警告", warnings),
        ("联动提示", result["hints"]),
    ):
        if items:
            lines.extend(["", f"[{heading}]", *_messages(items)])

    summary, battle = result["summary"], result["battle_input"]
    if summary and battle:
        lines.extend(["", "[生效清单]", f"关卡  {_stage_label(battle['stage'])}"])
        lines.append(f"编队  {len(battle['operators'])} 名")
        for label, frozen in zip(summary["operators"], battle["operators"]):
            lines.append("- " + _operator_label(label, frozen))
        if effects := _active_effects(summary):
            lines.append(f"效果来源  {len(effects)} 项")
            for row in effects:
                detail = " ".join((row.get("description") or "").split())
                targets = (
                    " → " + "、".join(row["targets"]) if row.get("targets") else ""
                )
                line = f"- {row['category']} · {row['name']}{targets}"
                lines.append(f"{line}  {detail}" if detail else line)
    return "\n".join(lines)


def format_preflight_stderr(result):
    summary = result["summary"]
    stage = _stage_label(result["battle_input"]["stage"])
    count = len(_active_effects(summary))
    lines = [
        f"战前检查通过  {stage} · {len(summary['operators'])} 名干员 · {count} 项效果来源"
    ]
    if result["warnings"]:
        lines.extend(["[生效警告]", *_messages(result["warnings"])])
    return "\n".join(lines)


def format_status(result):
    built = result["built_topics"]
    lines = [
        f"数据目录  {result['state']}",
        f"启用材料  {result['material_version'] or '未就绪'}",
        f"Unity 运行时  {'就绪' if result['unity_ready'] else '未就绪'}",
        "已注册主题  "
        + ("、".join(row["id"] for row in result["registered_topics"]) or "无"),
        "已构建主题  " + ("、".join(built) or "无"),
        f"常驻会话  {len(result['sessions'])} 个",
    ]
    if result["material_issue"]:
        lines.insert(2, result["material_issue"])
    for row in result["sessions"]:
        lines.append(
            f"- PID {row['pid']}  {row['topic_id'] or '主题未知'}  {row['state']}"
        )
    return "\n".join(lines)


def format_catalog_groups(kind, groups, fields):
    labels = {
        field["source"]: field["label"] for field in fields if field.get("source")
    }
    lines = []
    for key, rows in groups.items():
        if lines:
            lines.append("")
        lines.append(f"[{labels.get(kind + '.' + key, key)}]")
        for row in rows:
            if "name" in row:
                lines.append(f"{row.get('id', '')}\t{row['name']}")
            else:
                lines.append(
                    "\t".join(str(value) for value in row.values() if value is not None)
                )
    return "\n".join(lines)
