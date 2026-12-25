"""Check the publishable source tree and run the client-free gates."""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
from posixpath import normpath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from unicodedata import category
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_DIRECTORIES = {
    ".local",
    ".cache",
    ".claude",
    ".cursor",
    ".codex",
    ".vscode",
    ".idea",
    "streamingassets",
    "__pycache__",
}
FORBIDDEN_FILES = {"agents.local.md", "claude.local.md"}
CRLF_SUFFIXES = {".bat", ".cmd"}
DOC_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
UTF8_BOM = b"\xef\xbb\xbf"
UTF8_BOM_ALLOWED_FILES = {"src/arkrogue/player/native/licenses/minhook.txt"}
FORBIDDEN_PATTERNS = {
    "process memory reader": "ReadProcess" + "Memory",
    "developer absolute path": (
        r"(?:[A-Z]:[\\/]+(?:Users|Project|Software|Work)[\\/]+[^<%{\s]"
        r"|/(?:Users|home)/[^/\s]+/)"
    ),
    "GitHub credential": r"\b(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}\b",
    "AWS access key": r"\bAKIA[A-Z0-9]{16}\b",
    "private key": r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
}
FORBIDDEN_SUFFIXES = {
    ".ab",
    ".bundle",
    ".assets",
    ".ress",
    ".resource",
    ".dll",
    ".exe",
    ".pyd",
    ".obj",
    ".pdb",
    ".pyc",
    ".zip",
    ".sqlite",
    ".dat",
    ".whl",
    ".i64",
    ".idb",
    ".bndb",
    ".rzdb",
    ".dmp",
    ".pcap",
    ".pcapng",
    ".luac",
    ".bytes",
    ".pck",
    ".bnk",
    ".wem",
    ".fsb",
    ".tpk",
    ".unity3d",
    ".7z",
    ".rar",
    ".exp",
    ".ilk",
    ".iobj",
    ".ipdb",
    ".pch",
    ".tlog",
}
FENCE = re.compile(r" {0,3}(\x60{3,}|~{3,})(.*)")
ATX_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$")
SETEXT_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*$")
INLINE_CODE = re.compile(r"(?<!\x60)(\x60+)(?!\x60)(.*?)(?<!\x60)\1(?!\x60)")
LINK_DESTINATION = r"(?:<([^>\n]*)>|((?:\\.|[^\s()\\]|\([^()\n]*\))+))"
INLINE_LINK = re.compile(
    r"(?<!\\)\[(?:\\.|[^\]\\])*\]\([ \t]*" + LINK_DESTINATION + r"(?=[ \t)]|$)"
)
REFERENCE_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:[ \t]*" + LINK_DESTINATION)


def source_paths(root=ROOT):
    output = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
    ).decode("utf-8")
    return sorted(set(filter(None, output.split("\0"))))


def _markdown_lines(text):
    lines = []
    fence = None
    for line in text.splitlines():
        match = FENCE.fullmatch(line)
        if match:
            marker, info = match.groups()
            if fence is None and (marker.startswith("~") or "\x60" not in info):
                fence = marker
                lines.append("")
                continue
            if fence and marker.startswith(fence) and not info.strip():
                fence = None
                lines.append("")
                continue
        lines.append("" if fence else line)
    # Leave newlines in comments intact so diagnostics can report source line numbers.
    return re.sub(
        r"<!--.*?-->",
        lambda match: "\n" * match[0].count("\n"),
        "\n".join(lines),
        flags=re.DOTALL,
    ).splitlines()


def _heading_slug(heading):
    heading = INLINE_CODE.sub(r"\2", heading)
    heading = re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", heading)
    heading = re.sub(r"<[^>]+>", "", heading)
    heading = re.sub(r"(?<!\w)(_+)([^_]+)\1(?!\w)", r"\2", heading)
    return "".join(
        char
        for char in heading.strip().lower().replace(" ", "-")
        if char in "-_" or category(char)[0] in "LMN"
    )


def _markdown_anchors(lines):
    anchors = set()
    previous = ""
    for line in lines:
        match = ATX_HEADING.fullmatch(line)
        if match:
            heading = match[1]
        elif previous.strip() and SETEXT_UNDERLINE.fullmatch(line):
            heading = previous
        else:
            previous = line
            continue
        slug = _heading_slug(heading)
        anchor = slug
        suffix = 0
        while anchor in anchors:
            suffix += 1
            anchor = f"{slug}-{suffix}"
        anchors.add(anchor)
        previous = ""
    return anchors


def _check_markdown_links(root, names):
    available = {"."}
    documents = {}
    for name in names:
        path = root / name
        if not path.exists():
            continue
        # GitHub paths are case-sensitive even when the checker runs on Windows.
        available.add(name)
        available.update(parent.as_posix() for parent in PurePosixPath(name).parents)
        if path.suffix.lower() == ".md" and path.is_file() and not path.is_symlink():
            try:
                documents[name] = _markdown_lines(path.read_text(encoding="utf-8-sig"))
            except UnicodeError:
                # The source check reports unreadable text.
                continue
    anchors = {name: _markdown_anchors(lines) for name, lines in documents.items()}
    problems = []
    for name, lines in documents.items():
        for number, line in enumerate(lines, 1):
            line = INLINE_CODE.sub("", line)
            reference = REFERENCE_DEFINITION.match(line)
            for link in [
                *INLINE_LINK.finditer(line),
                *([reference] if reference else []),
            ]:
                destination = link[1] if link[1] is not None else link[2]
                destination = re.sub(r"\\([^\w\s])", r"\1", destination)
                target = urlsplit(destination)
                if target.scheme or target.netloc:
                    continue
                path = unquote(target.path)
                if path.startswith("/"):
                    linked = normpath(path.lstrip("/"))
                elif path:
                    linked = normpath((PurePosixPath(name).parent / path).as_posix())
                else:
                    linked = name
                if linked not in available:
                    problem = "Markdown 相对路径不存在"
                elif (
                    target.fragment
                    and PurePosixPath(linked).suffix.lower() == ".md"
                    and unquote(target.fragment) not in anchors.get(linked, set())
                ):
                    problem = "Markdown 标题锚点不存在"
                else:
                    continue
                problems.append(f"{name}:{number}：{problem}：{destination}")
    return problems


def _check_text_format(name, raw):
    problems = []
    has_bom = raw.startswith(UTF8_BOM)
    if has_bom and name not in UTF8_BOM_ALLOWED_FILES:
        problems.append(f"{name}：禁止使用 UTF-8 BOM")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in CRLF_SUFFIXES:
        crlf = raw.count(b"\r\n")
        if raw.count(b"\n") != crlf or raw.count(b"\r") != crlf:
            problems.append(f"{name}：批处理文件必须统一使用 CRLF 行尾")
    elif b"\r" in raw:
        problems.append(f"{name}：文本文件必须统一使用 LF 行尾")
    if suffix == ".ps1" and not has_bom and any(byte > 127 for byte in raw):
        problems.append(
            f"{name}：PowerShell 脚本须保持纯 ASCII 以兼容 Windows PowerShell 5.1"
        )
    return problems


def check_tree(root=ROOT):
    root = root.resolve()
    names = source_paths(root)
    problems = []
    for name in names:
        path = root / name
        if not path.exists() and not path.is_symlink():
            continue
        relative = PurePosixPath(name)
        if (
            relative.name.lower() in FORBIDDEN_FILES
            or any(
                part in FORBIDDEN_DIRECTORIES or part.endswith("_data")
                for part in (part.lower() for part in relative.parts[:-1])
            )
            or relative.suffix.lower() in FORBIDDEN_SUFFIXES
            or path.is_symlink()
            or path.is_junction()
            or not path.resolve().is_relative_to(root)
        ):
            problems.append(f"禁止发布文件：{name}")
            continue
        limit = 256 * 1024 if relative.suffix.lower() == ".json" else 512 * 1024
        if path.stat().st_size > limit:
            problems.append(f"文件超过 {limit // 1024} KiB：{name}")
            continue
        if (
            len(relative.parts) >= 3
            and relative.parts[:2] == ("docs", "assets")
            and relative.suffix.lower() in DOC_IMAGE_SUFFIXES
        ):
            continue
        raw = path.read_bytes()
        try:
            encoding = "utf-8-sig" if name in UTF8_BOM_ALLOWED_FILES else "utf-8"
            value = raw.decode(encoding)
        except UnicodeError:
            problems.append(f"无法检查源码文本：{name}")
            continue
        problems.extend(_check_text_format(name, raw))
        for reason, pattern in FORBIDDEN_PATTERNS.items():
            if re.search(pattern, value, flags=re.IGNORECASE):
                problems.append(f"{name}：{reason}")
    problems.extend(_check_markdown_links(root, names))
    for name, markers in {
        "LICENSE": ("GNU AFFERO GENERAL PUBLIC LICENSE", "END OF TERMS AND CONDITIONS"),
        "NOTICE": ("AGPL-3.0-or-later", "section 7", "Unity Player", "Arknights"),
        "THIRD_PARTY.md": ("BSD-2-Clause", "BSD-3-Clause", "Unity 2021.3.39f1"),
        "src/arkrogue/player/native/licenses/minhook.txt": ("Tsuda Kageyu",),
        "src/arkrogue/materials/formats/licenses/ark-unpacker.txt": ("BSD",),
    }.items():
        path = root / name
        if not path.is_file() or any(
            marker not in path.read_text(encoding="utf-8-sig") for marker in markers
        ):
            problems.append(f"缺少完整的许可声明：{name}")
    profile = json.loads(
        (root / "src/arkrogue/materials/compatibility.json").read_bytes()
    )
    for row in profile["lua_variants"]:
        if set(row) != {"id", "scripts_sha256"} or not re.fullmatch(
            "[0-9a-f]{64}", row["scripts_sha256"]
        ):
            problems.append("Lua 兼容性声明只能包含版本标识和整组 SHA-256")
    if problems:
        raise ValueError("\n".join(problems))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree-only", action="store_true")
    args = parser.parse_args()
    check_tree()
    print("Open source tree hygiene: OK", flush=True)
    if args.tree_only:
        return
    with TemporaryDirectory(prefix="arkrogue-unit-") as state:
        env = {
            **os.environ,
            "ARKROGUE_STATE_ROOT": state,
            "PYTHONUTF8": "1",
            "PYTHONPATH": os.pathsep.join(
                filter(
                    None, (str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH"))
                )
            ),
        }
        for command in (
            [sys.executable, "tools/check_player_contract.py"],
            [sys.executable, "-m", "tools.check_configuration_contract"],
            [sys.executable, "-m", "ruff", "check", "."],
            [sys.executable, "-m", "ruff", "format", "--check"],
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        ):
            subprocess.run(command, cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    main()
