import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class DefaultStateRootTests(unittest.TestCase):
    def test_release_default_path_is_readable_as_utf8_under_gbk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            program = root / "release"
            (program / "src/arkrogue/core").mkdir(parents=True)
            (program / "release.json").write_text("{}", encoding="utf-8")
            shutil.copyfile(
                Path(__file__).resolve().parents[2]
                / "src/arkrogue/core/runtime_paths.py",
                program / "src/arkrogue/core/runtime_paths.py",
            )
            local_app_data = root / "张三" / "AppData" / "Local"
            env = dict(os.environ)
            env.pop("ARKROGUE_STATE_ROOT", None)
            env.pop("ARKROGUE_SETTINGS_PATH", None)
            env["LOCALAPPDATA"] = str(local_app_data)
            env["PYTHONIOENCODING"] = "gbk"
            output = subprocess.check_output(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    # Embedded Python ignores PYTHONPATH and may already have
                    # the development checkout on its search path.
                    "import json, sys; "
                    "sys.path.insert(0, 'src/arkrogue/core'); "
                    "sys.stdout.reconfigure(encoding='gbk'); "
                    "from runtime_paths import resolve_runtime_paths; "
                    "print(json.dumps({'state_root': str(resolve_runtime_paths().state)}))",
                ],
                cwd=program,
                env=env,
            )
            self.assertEqual(
                json.loads(output.decode("utf-8")),
                {"state_root": str(local_app_data / "ArkRogue")},
            )
            self.assertFalse(local_app_data.exists())
