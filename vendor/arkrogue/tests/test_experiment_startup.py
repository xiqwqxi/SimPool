"""Cold-start overlap never authorizes a different Player input."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from arkrogue.app import ArkRogue
from arkrogue.experiments.replay import input_spec, preload


class ExperimentStartupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.record = Path(directory.name) / "prepared.json"
        self.record.write_bytes(b"prepared")
        self.app = Mock()
        self.app._frozen.side_effect = lambda request: request["value"]
        self.resources = Mock()
        self.resources.needs_scene_pairs.return_value = False
        self.prepare = self.mock("arkrogue.app.prepare_battle_input")
        self.prepare.return_value = self.record
        encode = self.mock("arkrogue.core.battle_wire.encode_battle_input")
        encode.side_effect = lambda frozen: frozen["name"].encode()
        self.host = Mock()
        self.host.find_ready.return_value = None

    def mock(self, name):
        replacement = patch(name)
        self.addCleanup(replacement.stop)
        return replacement.start()

    @staticmethod
    def frozen(name):
        return {"name": name, "roguelike": {"topic_id": "rogue_6"}}

    def start(self, entries, name="first"):
        ArkRogue._start(
            self.app,
            self.host,
            self.resources,
            None,
            {"kind": "frozen", "value": self.frozen(name)},
            "rogue_6",
            preloaded=entries,
        )

    def prefetch(self, specs, freeze=None):
        return preload(self.app, self.resources, None, specs, freeze or self.frozen, {})

    def test_distinct_inputs_preserve_order_and_ignore_only_timeline(self):
        case = dict(stage="a", seed=4, operators=[1, 2], runes=["x", "y"])
        key = input_spec(case)
        self.assertEqual(key, input_spec(dict(case, actions=[1], save_at=8)))
        for changed in (
            dict(stage="b"),
            dict(seed=5),
            dict(operators=[2, 1]),
            dict(runes=["y", "x"]),
        ):
            self.assertNotEqual(key, input_spec({**case, **changed}))

    def test_initial_map_or_expired_budget_skips_preload(self):
        self.resources.needs_scene_pairs.return_value = True
        self.assertEqual(self.prefetch(["first"]), {})
        self.resources.needs_scene_pairs.return_value = False
        with patch("arkrogue.experiments.replay.time.monotonic", side_effect=[0, 7]):
            self.assertEqual(self.prefetch(["first"]), {})
        self.prepare.assert_not_called()

    def test_input_must_still_connect_and_start(self):
        entries = self.prefetch(["first", "first"])
        self.start(entries)
        self.assertEqual(entries, {})
        self.prepare.assert_called_once()
        self.host.connect.assert_called_once_with(
            self.record,
            self.app.progress,
            input_key=hashlib.sha256(b"first").hexdigest(),
        )
        self.host.start.assert_called_once_with(self.record)

    def test_changed_pruned_and_foreign_inputs_prepare_again(self):
        for change in ("replace", "remove", "different"):
            with self.subTest(change=change):
                self.record.write_bytes(b"prepared")
                entries = self.prefetch(["first"])
                if change == "replace":
                    self.record.write_bytes(b"changed")
                elif change == "remove":
                    self.record.unlink()
                self.prepare.reset_mock()
                self.start(entries, "other" if change == "different" else "first")
                self.prepare.assert_called_once()

    def test_bad_later_spec_does_not_prevent_earlier_battle(self):
        freeze = Mock(side_effect=[self.frozen("first"), ValueError("invalid")])
        self.start(self.prefetch(["first", "bad", "other"], freeze))
        self.host.start.assert_called_once()
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.prefetch(["bad"], Mock(side_effect=ValueError("invalid")))

    def test_bounded_preparation_and_no_suppression_of_io_errors(self):
        self.assertEqual(len(self.prefetch([str(i) for i in range(10)])), 6)
        self.prepare.side_effect = [self.record, OSError("storage")]
        with self.assertRaisesRegex(OSError, "storage"):
            self.prefetch(["first", "bad"])
