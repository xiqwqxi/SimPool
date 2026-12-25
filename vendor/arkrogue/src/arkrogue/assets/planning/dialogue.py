"""Read command names and literal attributes used for original dialogue resources."""

import re


_COMMAND = re.compile(r'^\s*\[([A-Za-z_]\w*)((?:"(?:\\.|[^"\\])*"|[^\]"])*)\]')
_ATTRIBUTE = re.compile(r'(?:^|[(,])\s*([A-Za-z_]\w*)\s*=\s*"((?:\\.|[^"\\])*)"')
_SIGNAL_FORMAT = re.compile(r"\{\{|\}\}|\{0+ *(?:, *(-?[0-9]+) *)?(?::[^{}]*)?\}|[{}]")


def dialogue_signal(key):
    # DialogController.StartDialog (85425/85426) calls String.Format(key, ".txt").
    def replace(match):
        token = match[0]
        if token in ("{{", "}}"):
            return token[0]
        if token in ("{", "}"):
            raise ValueError("原版对话信号的格式参数必须使用 {0}")
        width = int(match[1] or 0)
        if abs(width) > 4096:
            raise ValueError("原版对话资源路径超出允许长度")
        return ".txt".ljust(-width) if width < 0 else ".txt".rjust(width)

    return _SIGNAL_FORMAT.sub(replace, key)


def dialogue_commands(raw):
    text = raw.decode("utf-8-sig")
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("["):
            continue
        match = _COMMAND.match(line)
        if match is None:
            raise ValueError(f"原版对话第 {number} 行的命令格式无法解析")
        name, attributes = match.groups()
        # A speaker line uses [name="…", avatarId="…"] followed by the text.
        if attributes.lstrip().startswith("="):
            attributes = name + attributes
        yield number, name.lower(), dict(_ATTRIBUTE.findall(attributes))
