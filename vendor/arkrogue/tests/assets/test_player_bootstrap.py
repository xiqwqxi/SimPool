"""Verify original confirmation-dialog preparation without starting Unity."""

from pathlib import Path
import tempfile
import unittest

from arkrogue.core.runtime_paths import STATE, PYTHON_TOOLS, CODEC_SOURCE
from arkrogue.materials.context import material_directory
from arkrogue.assets.conversion.player_builder import (
    battle_popup_schema,
    camera_schema,
    configure_shared_reader,
    load_unity,
    prepare_unity_file,
    scene_hierarchy_objects,
)


class CommonDialogBootstrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.client = STATE / "materials" / material_directory() / "client"
        except FileNotFoundError as error:
            raise unittest.SkipTest(
                "Fixed official scene materials are not installed"
            ) from error
        if not (cls.client / "Arknights_Data/level4").is_file():
            raise unittest.SkipTest("Fixed official scene materials are not installed")
        if not (PYTHON_TOOLS / "UnityPy").is_dir():
            raise unittest.SkipTest("Installed Unity reader is unavailable")
        cls.reader = configure_shared_reader(PYTHON_TOOLS, CODEC_SOURCE)
        cls.camera_schemas = camera_schema(cls.reader, cls.client)

    def test_common_confirmation_keeps_original_configuration_and_camera(self):
        source_path = self.client / "Arknights_Data/level4"
        source = next(iter(load_unity(self.reader, source_path).files.values()))
        original = source.objects[319].read_typetree(
            nodes=battle_popup_schema(source.version)
        )
        staging = STATE / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=staging) as directory:
            output_path = Path(directory) / "level0"
            details = prepare_unity_file(
                self.reader,
                self.client / "Arknights_Data/level0",
                output_path,
                self.camera_schemas,
            )
            output = next(iter(load_unity(self.reader, output_path).files.values()))
            restored = output.objects[319].read_typetree(
                nodes=battle_popup_schema(output.version)
            )
            self.assertEqual(restored, original)
            self.assertEqual(
                scene_hierarchy_objects(output, 58),
                scene_hierarchy_objects(source, 58),
            )
            self.assertEqual(
                output.objects[319].get_raw_data(), source.objects[319].get_raw_data()
            )
            self.assertFalse(output.objects[58].read_typetree()["m_IsActive"])
            self.assertEqual(
                output.objects[219].read_typetree()["m_Father"],
                {"m_FileID": 0, "m_PathID": 0},
            )
            self.assertFalse(output.objects[80].read_typetree()["m_IsActive"])
            self.assertEqual(
                output.objects[131].read_typetree()["m_GameObject"],
                {"m_FileID": 0, "m_PathID": 80},
            )
            cameras = [
                row for row in details["object_conversions"] if row["type"] == "Camera"
            ]
            loading_camera = source.objects[187].read_typetree()["m_Camera"]
            self.assertCountEqual(
                [row["path_id"] for row in cameras],
                [original["_uiCamera"]["m_PathID"], loading_camera["m_PathID"]],
            )
            self.assertEqual(details["serialized_files_verified"], 1)


if __name__ == "__main__":
    unittest.main()
