"""Exercise the shared application and compiler with two independent topic catalogs."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from arkrogue import ArkRogue
from arkrogue.core.client_version import SUPPORTED_CLIENT
from arkrogue.core.contracts import TopicResources, validate
from arkrogue.materials.catalog.builder import build_topic_catalog
from arkrogue.materials.catalog.data import Catalog
from arkrogue.materials.catalog.store import catalog_reference
from arkrogue.materials.catalog.stage_selection import (
    register_stage_selector,
    select_stages,
    unregister_stage_selector,
)
from arkrogue.materials.catalog.topic_extractors import (
    extract_topic_extensions,
    register_extractor,
    unregister_extractor,
)
from arkrogue.materials.catalog.topics import registered_catalog_topic_ids
from arkrogue.spec.battle_configuration import ENTRY_SCHEMA, default_configuration
from arkrogue.spec.catalog_views import catalog_rows
from arkrogue.spec.compiler import _operators
from arkrogue.spec.topics.registry import register_topic, unregister_topic
from arkrogue.spec.topics.shared import shared_inputs
from tests.cli.test_spec_adapter import fixture_catalog
from tests.materials.catalog_fixture import common_catalog, topic_catalog
from tests.materials.test_service import installation


class FakeTopic:
    ID = "fake_topic"
    NAME = "测试主题"
    resources = TopicResources(("fixture/root",), ())

    @staticmethod
    def describe():
        return {
            "id": "fake_topic",
            "name": "测试主题",
            "capabilities": ["meters"],
            "catalog_extensions": ["meters"],
            "topic_schema": {
                "type": "object",
                "properties": {"meter": {"type": "string"}},
                "required": ["meter"],
                "additionalProperties": False,
            },
            "fields": [
                {
                    "path": "/topic/meter",
                    "label": "计量器",
                    "group": "入场",
                    "source": "meters",
                }
            ],
        }

    @staticmethod
    def catalog_rows(kind, catalog):
        if kind == "meters":
            return list(catalog.data["extensions"]["meters"].values())
        return catalog_rows(kind, catalog)

    @staticmethod
    def default_topic_options():
        return {"meter": "meter_1"}

    @staticmethod
    def adapt_spec(spec, catalog, diagnostics, stage_details):
        operators, _, warnings = _operators(spec, catalog, diagnostics)
        meter = (
            spec.get("topic", {}).get("meter")
            if diagnostics.usable("/topic/meter")
            else None
        )
        if meter is not None and meter not in catalog.data["extensions"]["meters"]:
            diagnostics.add("/topic/meter", "未知计量器")
        return {
            "schema": ENTRY_SCHEMA,
            "material_version": catalog.data["material_version"],
            "topic_id": "fake_topic",
            "operators": operators,
            "stage_id": spec["stage"]["id"],
            "roguelike": {
                "seed": spec.get("seed", 1),
                "hp": 1,
                "max_hp": 1,
                "shield": 0,
                "gold": 0,
                "remain_population": 1,
                "relics": [],
                "squad": None,
            },
        }, warnings

    @staticmethod
    def expand(configuration, catalog, *, stage_details, allow_unknown_zone_visits):
        operators, rogue, relics, squad = shared_inputs(configuration, catalog)
        row = catalog.data["stages"][configuration["stage_id"]]
        return (
            {
                "operators": operators,
                "stage": {**row, "level_id": row["levelId"], "node_type": 1},
                "roguelike": {**rogue, "relics": relics, "squad": squad},
            },
            [],
            {},
        )

    @staticmethod
    def validate_compiled(spec, compiled, diagnostics):
        pass

    @staticmethod
    def effect_warnings(*args):
        return []

    @staticmethod
    def effect_hints(*args):
        return []

    @staticmethod
    def summarize(*args):
        return {"fixture_summary": "第二主题摘要"}


class MultiTopicSeamTests(TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.version = SUPPORTED_CLIENT["version_id"]
        installation(self.state, self.version, SUPPORTED_CLIENT)
        self.directory = self.state / "catalog" / self.version
        raw = (self.state / "materials" / self.version / "manifest.json").read_bytes()
        fixture = fixture_catalog().data
        common_catalog(
            self.directory,
            self.version,
            raw,
            **{
                key: fixture[key]
                for key in ("operators", "templates", "skills", "modules", "favor")
            },
        )
        self.raw, self.stages = raw, fixture["stages"]
        self.write_fake_topic("充能计量器")
        register_topic(FakeTopic)
        self.addCleanup(unregister_topic, FakeTopic.ID)
        self.app = self.enterContext(ArkRogue(self.state))

    def write_fake_topic(self, name):
        topic_catalog(
            self.directory,
            FakeTopic.ID,
            self.version,
            self.raw,
            stages=self.stages,
            stage_selection=select_stages(FakeTopic.ID, self.stages),
            extensions={"meters": {"meter_1": {"id": "meter_1", "name": name}}},
        )

    def test_catalog_builder_dispatches_both_registered_topic_rules(self):
        topic_id = FakeTopic.ID
        builtin_topics = registered_catalog_topic_ids()
        default_selection = select_stages(topic_id, self.stages)
        stage_groups = {**default_selection, "layers": {"cross_layer": "自定义层"}}
        extensions = {"meters": {"meter_1": {"id": "meter_1", "name": "充能计量器"}}}
        raw_topic = {
            "topics": {topic_id: {"id": topic_id}},
            "details": {
                topic_id: {
                    "stages": self.stages,
                    "items": {},
                    "init": [],
                    "difficulties": [],
                    "charBuffData": {},
                    "squadBuffData": {},
                    "gameConst": {},
                }
            },
            "modules": {topic_id: extensions},
        }
        reader = SimpleNamespace(
            manifest={"hot_update_version": self.version},
            sources={"manifest": {"sha256": "a" * 64}},
        )

        def group_stages(stages):
            self.assertIs(stages, self.stages)
            return stage_groups

        with ExitStack() as cleanup:
            register_stage_selector(topic_id, group_stages)
            cleanup.callback(unregister_stage_selector, topic_id)
            register_extractor(topic_id, lambda raw: raw["modules"][topic_id])
            cleanup.callback(unregister_extractor, topic_id)
            self.assertCountEqual(
                registered_catalog_topic_ids(), (*builtin_topics, topic_id)
            )
            with patch(
                "arkrogue.materials.catalog.builder.read_topic",
                return_value=(raw_topic, {"selected_topic": topic_id}),
            ) as read_topic:
                catalog = build_topic_catalog(reader, topic_id)
            read_topic.assert_called_once_with(reader, topic_id)
            self.assertIs(catalog["stage_selection"], stage_groups)
            self.assertIs(catalog["extensions"], extensions)

        self.assertEqual(registered_catalog_topic_ids(), builtin_topics)
        self.assertEqual(select_stages(topic_id, self.stages), default_selection)
        self.assertEqual(extract_topic_extensions(topic_id, raw_topic), {})

    def test_default_configuration_reads_the_selected_topic_initial_values(self):
        catalog = fixture_catalog()
        fixture_operator = catalog.data["operators"]["fixture_operator"]
        catalog.data["skills"]["fixture_skill"] = {"levels": [{"name": "测试技能"}] * 7}
        for operator_id in ("char_123_fang", "char_124_kroos"):
            catalog.data["operators"][operator_id] = {
                **fixture_operator,
                "base_id": operator_id,
                "max_levels": {"0": 30, "1": 55},
                "skills": [{"skillId": "fixture_skill", "initialUnlockCond": None}],
                "skill_limits": [
                    {
                        "skill_id": "fixture_skill",
                        "max_skill_level": 7,
                        "max_mastery": 0,
                    }
                ],
            }
        initial_values = {
            "modeId": 2,
            "modeGrade": 0,
            "initialHp": 3,
            "initialMaxHp": 0,
            "initialShield": 2,
            "initialGold": 12,
            "initialPopulation": 4,
        }
        catalog.data["topic_id"] = FakeTopic.ID
        catalog.data["theme_inputs"]["init"] = [initial_values]
        result = default_configuration(catalog)
        self.assertEqual(result["topic_id"], FakeTopic.ID)
        self.assertEqual(result["stage_id"], "fixture_stage")
        rogue = result["roguelike"]
        self.assertEqual(
            {
                key: rogue[key]
                for key in ("hp", "max_hp", "shield", "gold", "remain_population")
            },
            {"hp": 3, "max_hp": 3, "shield": 2, "gold": 12, "remain_population": 4},
        )

    def test_catalogs_load_independently_and_cache_checks_both_inputs(self):
        self.assertEqual(
            Catalog.available_topics(state=self.state), ("fake_topic", "rogue_6")
        )
        self.assertNotIn("stages", Catalog.load_common(state=self.state).data)
        first = Catalog.load(state=self.state, topic_id="rogue_6")
        second = Catalog.load(state=self.state, topic_id=FakeTopic.ID)
        self.assertEqual(
            catalog_reference(second.sha256, state=self.state).data["topic_id"],
            FakeTopic.ID,
        )
        self.assertEqual(
            self.app.query_catalog("meters", topic_id=FakeTopic.ID, query="充能")[0][
                "id"
            ],
            "meter_1",
        )
        self.write_fake_topic("冷却计量器")
        self.assertEqual(
            Catalog.load(state=self.state, topic_id="rogue_6").sha256, first.sha256
        )
        self.assertNotEqual(
            Catalog.load(state=self.state, topic_id=FakeTopic.ID).sha256, second.sha256
        )
        self.assertEqual(
            self.app.query_catalog("meters", topic_id=FakeTopic.ID, query="充能"), []
        )
        self.assertEqual(
            self.app.query_catalog("meters", topic_id=FakeTopic.ID, query="冷却")[0][
                "name"
            ],
            "冷却计量器",
        )
        active = self.app._version()
        cached = self.app._catalogs.catalog(active, topic_id=FakeTopic.ID)
        common = dict(Catalog.load_common(state=self.state).data)
        common_catalog(
            self.directory, self.version, self.raw, **{**common, "revision": 2}
        )
        updated = self.app._catalogs.catalog(self.app._version(), topic_id=FakeTopic.ID)
        self.assertNotEqual(updated.sha256, cached.sha256)
        self.assertNotEqual(
            Catalog.load(state=self.state, topic_id="rogue_6").sha256, first.sha256
        )

    def test_draft_and_validate_use_only_requested_topic_rules(self):
        metadata = self.app.describe_topic(FakeTopic.ID)
        self.assertEqual(metadata["catalog_extensions"], ["meters"])
        self.assertEqual(self.app.status()["built_topics"], ["fake_topic", "rogue_6"])
        spec = self.app.draft_spec(
            FakeTopic.ID,
            stage="测试地图",
            operators=["测试干员"],
            topic_options={"meter": "meter_1"},
        )
        spec["stage"] = "fixture_stage"
        spec["operators"] = ["fixture_operator"]
        result = self.app.validate(spec)
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(result["summary"]["fixture_summary"], "第二主题摘要")
        frozen = result["battle_input"]
        validate("player/battle-input.schema.json", frozen)
        self.assertEqual(frozen["roguelike"]["topic_id"], "fake_topic")
        self.assertNotIn("topic_entry", frozen["roguelike"])
        request = self.app._catalogs._request(
            frozen, version=self.app._version(), client=self.state
        )
        self.assertEqual(request.catalog, self.directory / "topics/fake_topic.json")
        self.assertEqual(
            request.topic_resources(request.topic_id).battle_roots(1), ("fixture/root",)
        )
        spec["topic"] = {"meter": 42}
        self.assertEqual(
            [row["path"] for row in self.app.validate(spec)["errors"]], ["/topic/meter"]
        )
