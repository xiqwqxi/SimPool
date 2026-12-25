"""Exercise the independent archive and offline import validation."""

import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

from arkrogue.assets.deploy.unity_runtime import resolve_unity_runtime, runtime_profile


class UnityRuntimeTests(unittest.TestCase):
    def test_archive_hash_and_component_hash_are_checked_before_cache_publication(self):
        files = {"UnityPlayer.dll": b"engine", "baselib.dll": b"base"}
        content = io.BytesIO()
        with ZipFile(content, "w") as archive:
            for name, value in files.items():
                archive.writestr(f"player/{name}", value)
        payload = content.getvalue()
        profile = {
            "unity_version": "fixture",
            "unity_runtime_archive": {
                "url": "https://example.invalid/runtime.zip",
                "sha256": "0" * 64,
                "files": {
                    name: hashlib.sha256(value).hexdigest()
                    for name, value in files.items()
                },
            },
        }
        with (
            TemporaryDirectory() as directory,
            patch(
                "arkrogue.assets.deploy.unity_runtime.runtime_profile",
                return_value=profile,
            ),
        ):
            state = Path(directory)
            response = io.BytesIO(payload)
            response.geturl = lambda: profile["unity_runtime_archive"]["url"]
            with patch(
                "arkrogue.assets.deploy.unity_runtime.urlopen", return_value=response
            ):
                with self.assertRaisesRegex(ValueError, "运行包 SHA-256"):
                    resolve_unity_runtime(state)
            self.assertFalse(
                (state / "cache/unity-runtime/fixture/verified.json").exists()
            )
            offline = state / "runtime.zip"
            offline.write_bytes(payload)
            cached = resolve_unity_runtime(
                state, explicit_source=offline, allow_download=False
            )
            self.assertEqual(resolve_unity_runtime(state, allow_download=False), cached)
            (cached / "baselib.dll").chmod(0o666)
            (cached / "baselib.dll").write_bytes(b"changed")
            with self.assertRaises(FileNotFoundError):
                resolve_unity_runtime(state, allow_download=False)

    def test_runtime_profile_pins_https_unity_archive_and_sha256(self):
        spec = runtime_profile()["unity_runtime_archive"]
        self.assertEqual(urlsplit(spec["url"]).scheme, "https")
        self.assertRegex(spec["sha256"], r"^[0-9a-f]{64}$")
        self.assertIn(spec["tag"], spec["url"])
