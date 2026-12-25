"""Focused checks for text format and EOL enforcement in hygiene checks."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import check_opensource_hygiene as hygiene


class TextFormatHygieneTests(unittest.TestCase):
    def test_accepts_lf_utf8_and_crlf_batch_files(self):
        self.assertEqual(hygiene._check_text_format("src/demo.py", b"a = 1\n"), [])
        self.assertEqual(
            hygiene._check_text_format("arkrogue.cmd", b"@echo off\r\nexit /b 0\r\n"),
            [],
        )
        self.assertEqual(
            hygiene._check_text_format(
                "scripts/build.ps1", b"$ErrorActionPreference = 'Stop'\n"
            ),
            [],
        )

    def test_rejects_crlf_and_mixed_eol_in_text_files(self):
        self.assertEqual(
            hygiene._check_text_format("src/demo.py", b"a = 1\r\n"),
            ["src/demo.py：文本文件必须统一使用 LF 行尾"],
        )
        self.assertEqual(
            hygiene._check_text_format("docs/note.md", b"a\rb\n"),
            ["docs/note.md：文本文件必须统一使用 LF 行尾"],
        )

    def test_rejects_non_crlf_batch_files(self):
        self.assertEqual(
            hygiene._check_text_format("arkrogue.cmd", b"@echo off\n"),
            ["arkrogue.cmd：批处理文件必须统一使用 CRLF 行尾"],
        )
        self.assertEqual(
            hygiene._check_text_format("run.bat", b"@echo off\r\necho hi\n"),
            ["run.bat：批处理文件必须统一使用 CRLF 行尾"],
        )

    def test_rejects_utf8_bom_except_allowlisted_upstream_license(self):
        self.assertEqual(
            hygiene._check_text_format("src/demo.py", hygiene.UTF8_BOM + b"a = 1\n"),
            ["src/demo.py：禁止使用 UTF-8 BOM"],
        )
        self.assertEqual(
            hygiene._check_text_format(
                "src/arkrogue/player/native/licenses/minhook.txt",
                hygiene.UTF8_BOM + b"MinHook\n",
            ),
            [],
        )
        self.assertEqual(
            hygiene._check_text_format(
                "src/arkrogue/player/native/licenses/minhook.txt",
                hygiene.UTF8_BOM + b"MinHook\r\n",
            ),
            [
                "src/arkrogue/player/native/licenses/minhook.txt：文本文件必须统一使用 LF 行尾"
            ],
        )

    def test_rejects_non_ascii_in_powershell_scripts(self):
        self.assertEqual(
            hygiene._check_text_format(
                "scripts/build.ps1", "# 中文注释\n".encode("utf-8")
            ),
            [
                "scripts/build.ps1：PowerShell 脚本须保持纯 ASCII 以兼容 Windows PowerShell 5.1"
            ],
        )

    def test_check_tree_reports_bom_and_crlf_violations(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            files = {
                "LICENSE": b"GNU AFFERO GENERAL PUBLIC LICENSE\nEND OF TERMS AND CONDITIONS\n",
                "NOTICE": b"AGPL-3.0-or-later\nsection 7\nUnity Player\nArknights\n",
                "THIRD_PARTY.md": b"BSD-2-Clause\nBSD-3-Clause\nUnity 2021.3.39f1\n",
                "src/arkrogue/player/native/licenses/minhook.txt": (
                    hygiene.UTF8_BOM + b"Tsuda Kageyu\n"
                ),
                "src/arkrogue/materials/formats/licenses/ark-unpacker.txt": b"BSD\n",
                "src/arkrogue/materials/compatibility.json": (
                    b'{"lua_variants":[{"id":"v1","scripts_sha256":"'
                    + b"0" * 64
                    + b'"}]}\n'
                ),
                "bad.py": hygiene.UTF8_BOM + b"x = 1\r\n",
            }
            for relative, content in files.items():
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)

            with patch.object(hygiene, "source_paths", return_value=sorted(files)):
                with self.assertRaises(ValueError) as context:
                    hygiene.check_tree(root)

            message = str(context.exception)
            self.assertIn("bad.py：禁止使用 UTF-8 BOM", message)
            self.assertIn("bad.py：文本文件必须统一使用 LF 行尾", message)

    def test_check_tree_allows_doc_assets_images_only(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            files = {
                "LICENSE": b"GNU AFFERO GENERAL PUBLIC LICENSE\nEND OF TERMS AND CONDITIONS\n",
                "NOTICE": b"AGPL-3.0-or-later\nsection 7\nUnity Player\nArknights\n",
                "THIRD_PARTY.md": b"BSD-2-Clause\nBSD-3-Clause\nUnity 2021.3.39f1\n",
                "src/arkrogue/player/native/licenses/minhook.txt": (
                    hygiene.UTF8_BOM + b"Tsuda Kageyu\n"
                ),
                "src/arkrogue/materials/formats/licenses/ark-unpacker.txt": b"BSD\n",
                "src/arkrogue/materials/compatibility.json": (
                    b'{"lua_variants":[{"id":"v1","scripts_sha256":"'
                    + b"0" * 64
                    + b'"}]}\n'
                ),
                "docs/assets/demo.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
                "bad.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
            }
            for relative, content in files.items():
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)

            with patch.object(hygiene, "source_paths", return_value=sorted(files)):
                with self.assertRaises(ValueError) as context:
                    hygiene.check_tree(root)

            message = str(context.exception)
            self.assertNotIn("docs/assets/demo.jpg", message)
            self.assertIn("无法检查源码文本：bad.jpg", message)


if __name__ == "__main__":
    unittest.main()
