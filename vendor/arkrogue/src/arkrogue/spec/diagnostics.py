"""Collect validation failures and preserve paths into the submitted JSON."""

import re


def pointer(parts):
    return "/" + "/".join(
        str(part).replace("~", "~0").replace("/", "~1") for part in parts
    )


def issue(path, code, message):
    return {"path": path, "code": code, "message": message}


def validation_result(
    errors=(), warnings=(), hints=(), *, summary=None, battle_input=None
):
    return {
        "valid": not errors,
        "errors": list(errors),
        "warnings": list(warnings),
        "hints": list(hints),
        "summary": summary,
        "battle_input": battle_input,
    }


def schema_issues(validator, value, code, *, prefix=()):
    types = {
        "object": "对象",
        "array": "数组",
        "boolean": "布尔值",
        "integer": "整数",
        "string": "字符串",
    }

    def message(error):
        rule, expected = error.validator, error.validator_value
        if rule == "type" and isinstance(expected, str) and expected in types:
            return f"必须是{types[expected]}"
        if rule in {"minimum", "maximum"}:
            limit = "至少为" if rule == "minimum" else "最多为"
            return f"数值必须{limit} {expected}"
        if rule == "minItems":
            return f"至少需要 {expected} 项"
        if rule == "minLength":
            return f"长度至少为 {expected} 个字符"
        if rule == "const":
            return f"必须为 {expected!r}"
        if rule == "uniqueItems":
            return "列表中的项目必须互不重复"
        if rule == "enum":
            return "允许值为 " + "、".join(str(value) for value in expected)
        if rule == "anyOf":
            return "值的类型或取值不符合规格定义"
        return error.message

    def describe(error):
        parts = (*prefix, *error.absolute_path)
        if error.validator == "required":
            for key in error.validator_value:
                if key not in error.instance:
                    yield issue(pointer((*parts, key)), code, "缺少必填字段")
        elif error.validator == "additionalProperties" and "properties" in error.schema:
            for key in sorted(
                error.instance.keys() - error.schema["properties"].keys()
            ):
                yield issue(pointer((*parts, key)), code, "未知字段")
        elif error.validator == "anyOf":
            relevant = [
                item
                for item in error.context
                if item.validator not in {"type", "const"}
                or item.absolute_path != error.absolute_path
            ]
            if relevant and not any(item.validator == "enum" for item in relevant):
                for item in relevant:
                    yield from describe(item)
            else:
                yield issue(pointer(parts), code, message(error))
        else:
            yield issue(pointer(parts), code, message(error))

    result = []
    seen = set()
    for error in validator.iter_errors(value):
        for item in describe(error):
            key = (item["path"], item["message"])
            if key not in seen:
                seen.add(key)
                result.append(item)
    return result


def _spec_path(path):
    if path.startswith("/"):
        return path
    path = path.removeprefix("configuration.")
    if path.startswith("roguelike.topic_options."):
        path = path.removeprefix("roguelike.topic_options.")
        if path.startswith("scrap_inventory."):
            path = "scraps." + path.removeprefix("scrap_inventory.")
        if path.split(".")[0] not in {"box_layout", "emergency_operators"}:
            path = "topic." + path
    elif path.startswith("roguelike."):
        path = path.removeprefix("roguelike.")
        if path in {"hp", "max_hp", "shield", "gold", "remain_population"}:
            path = "entry." + path
        elif path.startswith("entry.special_enemies"):
            path = path.removeprefix("entry.")
    if path.startswith("stage_selection") or path == "stage_id":
        return "/stage"
    fields = {
        "template_id": "template",
        "phase": "elite",
        "skill_index": "skill",
        "difficulty_id": "grade",
    }
    return pointer(fields.get(part, part) for part in re.findall(r"\w+", path))


class SpecDiagnostics:
    def __init__(self, schema_errors):
        self.errors = list(schema_errors)
        self.invalid_paths = {item["path"] for item in schema_errors}
        self.invalid_subtrees = {
            path[:i]
            for path in self.invalid_paths
            for i, character in enumerate(path)
            if i and character == "/"
        }

    def usable(self, path, *, subtree=True):
        return (
            "/" not in self.invalid_paths
            and path not in self.invalid_paths
            and not any(
                path[:i] in self.invalid_paths
                for i, character in enumerate(path)
                if i and character == "/"
            )
            and not (subtree and path in self.invalid_subtrees)
        )

    def add(self, path, message, code="configuration.invalid"):
        self.errors.append(issue(path, code, message))

    def check(self, path, validate):
        try:
            return validate()
        except ValueError as error:
            context = getattr(error, "context", None) or {}
            for message in context.get("issues", [str(error)]):
                source_path = getattr(error, "path", None)
                if source_path is None:
                    match = re.match(
                        r"((?:configuration|roguelike)\.[\w.\[\]]+)", message
                    )
                    source_path = match[1] if match else None
                self.add(
                    _spec_path(source_path) if source_path else path,
                    message,
                    getattr(error, "code", "configuration.invalid"),
                )
            return None
