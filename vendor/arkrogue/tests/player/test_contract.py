"""Check protocol boundaries without starting Unity or a named pipe."""

import copy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import jsonschema
from referencing import Registry, Resource

from arkrogue.player.control import PlayerClient, encode_request, validate_response
from arkrogue.core.battle_wire import encode_battle_input
from arkrogue.player.observe import ObservationError, ObserverClient
from arkrogue.player.protocol import (
    INPUT_FILE_LIMIT,
    OBSERVATION_SCHEMA,
    BATTLE_INPUT_SCHEMA,
    PREPARED_RESOURCES_SCHEMA,
    RESULTS,
    RUNTIME_PROFILE,
)

ROOT = Path(__file__).resolve().parents[2]


class ContractTests(unittest.TestCase):
    def test_player_client_uses_authenticated_pipe(self):
        token = "a" * 64
        with patch("arkrogue.player.control._call_pipe", return_value={}) as call:
            client = PlayerClient(42, pipe_token=token)
            client.transport(42, "status\n")
        call.assert_called_once_with(r"\\.\pipe\ArkRogue.42." + token, "status\n")
        for bad in ("a" * 63, "A" * 64, 123):
            with self.assertRaises(ValueError):
                PlayerClient(42, pipe_token=bad)

    def test_repeated_operator_slot_indices_validate_across_entry_targets(self):
        from arkrogue.core.contracts import validate

        snapshot = json.loads((ROOT / "schemas/player/examples.json").read_bytes())[
            "battle-input"
        ]
        second = copy.deepcopy(snapshot["operators"][0])
        snapshot["operators"].append(second)
        base_id = second["base_id"]
        entry = snapshot["roguelike"]["entry"]
        entry["char_buffs"] = [
            {
                "id": "rogue_6_from_relic_1",
                "operators": [base_id, base_id],
                "operator_indices": [0, 1],
            }
        ]
        entry["random_targets"] = [
            {
                "relic_id": snapshot["roguelike"]["relics"][0]["id"],
                "relic_index": 0,
                "feature_index": 0,
                "feature_key": "char_random_target_attribute",
                "operators": [base_id],
                "operator_indices": [1],
            }
        ]
        validate("player/battle-input.schema.json", snapshot)

    def test_enemy_hp_ratios_require_unique_ids_and_valid_fractions(self):
        from arkrogue.spec.resolution import ValidatedConfiguration
        from arkrogue.core.errors import DomainError

        snapshot = json.loads((ROOT / "schemas/player/examples.json").read_bytes())[
            "battle-input"
        ]
        snapshot["schema"] = BATTLE_INPUT_SCHEMA
        snapshot["roguelike"]["topic_id"] = "rogue_6"
        snapshot["roguelike"]["topic_entry"] = {
            "enemy_hp_ratios": [{"id": "enemy_1007_slime", "ratio": 0.5}]
        }
        values = snapshot["roguelike"]["topic_entry"]["enemy_hp_ratios"]
        values[0]["ratio"] = 0
        ValidatedConfiguration.from_frozen(snapshot)
        values[0]["ratio"] = 1
        ValidatedConfiguration.from_frozen(snapshot)
        values[0]["ratio"] = 1.1
        with self.assertRaises(DomainError):
            ValidatedConfiguration.from_frozen(snapshot)
        values[0]["ratio"] = 0.5
        values.append({"id": values[0]["id"], "ratio": 0.25})
        with self.assertRaises(DomainError) as rejected:
            ValidatedConfiguration.from_frozen(snapshot)
        self.assertTrue(rejected.exception.path.endswith("/1/id"))

    def test_temporary_operator_instance_ids_are_distinct_from_the_roster(self):
        from arkrogue.spec.resolution import ValidatedConfiguration
        from arkrogue.core.errors import DomainError

        snapshot = json.loads((ROOT / "schemas/player/examples.json").read_bytes())[
            "battle-input"
        ]
        snapshot["schema"] = BATTLE_INPUT_SCHEMA
        snapshot["roguelike"]["topic_id"] = "rogue_6"
        temp = copy.deepcopy(snapshot["operators"][0])
        temp["player_instance_id"] = 101
        temp["skill_id"] = None
        snapshot["roguelike"]["topic_entry"] = {"temporary_operators": [temp]}
        temporary = snapshot["roguelike"]["topic_entry"]["temporary_operators"]
        ValidatedConfiguration.from_frozen(snapshot)
        temporary[0]["player_instance_id"] = 1
        with self.assertRaises(DomainError) as rejected:
            ValidatedConfiguration.from_frozen(snapshot)
        self.assertEqual(
            rejected.exception.path,
            "/roguelike/topic_entry/temporary_operators/0/player_instance_id",
        )
        temporary[0]["player_instance_id"] = 101
        temporary.append(dict(temporary[0]))
        with self.assertRaises(DomainError) as duplicate:
            ValidatedConfiguration.from_frozen(snapshot)
        self.assertTrue(duplicate.exception.path.endswith("/1/player_instance_id"))

    def test_resolved_outer_buffs_use_a_generic_topic_id(self):
        from arkrogue.core.contracts import validate
        from arkrogue.core.errors import DomainError

        examples = json.loads((ROOT / "schemas/player/examples.json").read_bytes())
        snapshot = examples["battle-input"]
        snapshot["schema"] = BATTLE_INPUT_SCHEMA
        rogue = snapshot["roguelike"]
        rogue["topic_id"] = "rogue_6"
        effects = examples["background-effects"]["outer_buffs"]
        rogue["topic_entry"] = {"outer_buffs": effects}
        validate("player/battle-input.schema.json", snapshot)

        rogue["topic_id"] = "rogue_4"
        validate("player/battle-input.schema.json", snapshot)
        rogue["topic_id"] = ""
        with self.assertRaises(DomainError):
            validate("player/battle-input.schema.json", snapshot)

        rogue["topic_id"] = "rogue_6"
        effects[0]["blackboard"][0]["value"] = "1"
        with self.assertRaises(DomainError):
            validate("player/battle-input.schema.json", snapshot)

    def test_frozen_input_file_uses_compact_utf8_when_indentation_does_not_fit(self):
        from arkrogue.spec.resolution import ValidatedConfiguration
        from arkrogue.assets.planning.resolution import resolve

        snapshot = json.loads((ROOT / "schemas/player/examples.json").read_bytes())[
            "battle-input"
        ]
        snapshot["schema"] = BATTLE_INPUT_SCHEMA
        snapshot["roguelike"]["topic_id"] = "rogue_6"
        pretty = json.dumps(snapshot, ensure_ascii=False, indent=2).replace(
            "\n", os.linesep
        )
        self.assertEqual(
            encode_battle_input(snapshot), (pretty + os.linesep).encode("utf-8")
        )

        snapshot["rune_packages"] = [
            {
                "id": str(index),
                "points": 0,
                "mutexGroupKey": None,
                "description": "战" * 970,
                "runes": [],
            }
            for index in range(350)
        ]
        frozen = ValidatedConfiguration.from_frozen(snapshot)
        wire = encode_battle_input(snapshot)
        self.assertGreater(
            len(json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")),
            INPUT_FILE_LIMIT,
        )
        self.assertLessEqual(len(wire), INPUT_FILE_LIMIT)
        self.assertEqual(json.loads(wire), frozen.battle_input.read())

        snapshot["rune_packages"].append(
            {**snapshot["rune_packages"][-1], "id": "extra"}
        )
        snapshot["rune_packages"].append(
            {**snapshot["rune_packages"][-1], "id": "too-large"}
        )
        planner = Mock()
        result = resolve(
            ValidatedConfiguration.from_frozen(snapshot).battle_input.read(), planner
        )
        planner.assert_not_called()
        self.assertEqual(result.status, "failed")
        failure = result.diagnostics[0]
        self.assertEqual(
            (failure.code, failure.phase, failure.path),
            ("player.input_too_large", "contract", "/"),
        )

    def test_observer_resumes_after_eviction_and_detects_process_reuse(self):
        calls = []
        response = {
            "schema": OBSERVATION_SCHEMA,
            "api": {"major": 1, "minor": 0},
            "kind": "events",
            "pid": 123,
            "stream_id": "123-1",
            "oldest_sequence": 8,
            "latest_sequence": 9,
            "next_cursor": 9,
            "gap": True,
            "events": [
                {
                    "sequence": 8,
                    "session": 1,
                    "frame": 20,
                    "event": "wave_started",
                    "wave": 0,
                },
                {
                    "sequence": 9,
                    "session": 1,
                    "frame": 21,
                    "event": "enemy_born",
                    "instance_uid": 24,
                },
            ],
        }

        def transport(pipe, message):
            calls.append((pipe, message))
            return response.copy()

        client = ObserverClient(123, transport)
        self.assertEqual(next(client.subscribe(4)), response)
        self.assertEqual(calls, [(r"\\.\pipe\ArkRogueObserve.123", "events 4\n")])
        response["stream_id"] = "123-2"
        with self.assertRaisesRegex(ObservationError, "stream_changed"):
            client.events(9)
        response["stream_id"] = "123-1"
        response["events"] = response["events"][1:]
        with self.assertRaisesRegex(ObservationError, "invalid_event_page"):
            client.events(4)

    def test_packed_runes_are_versioned_and_preserve_native_field_ranges(self):
        from arkrogue.core.contracts import validator

        value = json.loads((ROOT / "schemas/player/examples.json").read_bytes())[
            "battle-input"
        ]
        value["schema"] = BATTLE_INPUT_SCHEMA
        value["roguelike"]["topic_id"] = "rogue_6"
        selector = {
            "playerSideMask": 255,
            "heightTypeMask": -2147483648,
            "charIdFilter": ["char_123_fang"],
            "mapTagFilter": [],
            "skillIdFilter": None,
        }
        value["rune_packages"] = [
            {
                "id": "example",
                "points": 1.5,
                "mutexGroupKey": None,
                "description": "",
                "runes": [
                    {
                        "key": "char_cost_add",
                        "selector": selector,
                        "blackboard": [
                            {"key": "cost", "value": 1, "valueStr": None},
                            {"key": "cost", "value": 2, "valueStr": ""},
                        ],
                    },
                ],
            },
            {
                "id": None,
                "points": 0,
                "mutexGroupKey": "",
                "description": None,
                "runes": [],
            },
        ]
        contract = validator("player/battle-input.schema.json")
        contract.validate(value)
        selector["playerSideMask"] = 256
        self.assertFalse(contract.is_valid(value))
        selector["playerSideMask"] = 1
        selector["unknownMask"] = 0
        self.assertFalse(contract.is_valid(value))

    def test_startup_inventory_requires_the_supported_runtime_profile(self):
        directory = ROOT / "schemas/player"
        value = json.loads((directory / "examples.json").read_bytes())[
            "prepared-resources"
        ]
        validator = jsonschema.Draft202012Validator(
            json.loads((directory / "prepared-resources.schema.json").read_bytes())
        )
        self.assertEqual(value["schema"], PREPARED_RESOURCES_SCHEMA)
        self.assertEqual(value["runtime_profile"], RUNTIME_PROFILE)
        validator.validate(value)
        for field in RUNTIME_PROFILE:
            broken = copy.deepcopy(value)
            broken["runtime_profile"][field] = "unsupported"
            self.assertFalse(validator.is_valid(broken))
        broken = copy.deepcopy(value)
        del broken["runtime_profile"]
        self.assertFalse(validator.is_valid(broken))
        self.assertFalse(
            validator.is_valid({**value, "schema": "arkrogue-prepared-resources-v2"})
        )

    def test_startup_inventory_can_request_scene_pair_export(self):
        directory = ROOT / "schemas/player"
        value = json.loads((directory / "examples.json").read_bytes())[
            "prepared-resources"
        ]
        validator = jsonschema.Draft202012Validator(
            json.loads((directory / "prepared-resources.schema.json").read_bytes())
        )
        output = r"D:\ArkRoguePlayer\staging\scene-pairs\export.json"
        validator.validate({**value, "scene_pairs_output": output})
        for invalid in (None, 42, "", output + "\n", output + "\r", output + "\0"):
            with self.subTest(invalid=invalid):
                self.assertFalse(
                    validator.is_valid({**value, "scene_pairs_output": invalid})
                )

    def test_operation_records_exclude_configuration_and_bind_run_identity(self):
        directory = ROOT / "schemas/player"
        examples = json.loads((directory / "examples.json").read_bytes())
        record = examples["operation-record"]
        validator = jsonschema.Draft202012Validator(
            json.loads((directory / "operation-record.schema.json").read_bytes())
        )
        validator.validate(record)
        self.assertFalse(
            validator.is_valid({**record, "schema": "arkrogue-operation-record-v3"})
        )
        old_identity = {"uid": "old-game-uid", "start": 1234, "theme": "rogue_6"}
        self.assertFalse(validator.is_valid({**record, "run": old_identity}))
        for field, value in (("input", {}), ("operators", []), ("relics", [])):
            self.assertFalse(validator.is_valid({**record, field: value}))
        for field in ("squad", "runeList"):
            broken = copy.deepcopy(record)
            broken["journal"][field] = []
            self.assertFalse(validator.is_valid(broken))
        for account_id in ("a\nb", "a\rb", "a\0b", ""):
            broken = copy.deepcopy(record)
            broken["run"]["account_id"] = account_id
            self.assertFalse(validator.is_valid(broken))
        for start in (True, 0, -1, 2**63):
            broken = copy.deepcopy(record)
            broken["run"]["start"] = start
            self.assertFalse(validator.is_valid(broken))
        broken = copy.deepcopy(record)
        broken["journal"]["logs"][0]["timestamp"] = -1
        self.assertFalse(validator.is_valid(broken))
        duel = examples["operation-record-duel"]
        validator.validate(duel)
        for example in (record, duel):
            run = {**example["run"], "theme": "rogue_5"}
            self.assertFalse(validator.is_valid({**example, "run": run}))
        self.assertFalse(
            validator.is_valid({**duel, "duel_confirmation": {"frame": 2**32}})
        )

    def test_session_start_requires_the_account_scoped_v2_identity(self):
        directory = ROOT / "schemas/player"
        value = json.loads((directory / "examples.json").read_bytes())["session-start"]
        validator = jsonschema.Draft202012Validator(
            json.loads((directory / "session-start.schema.json").read_bytes())
        )
        validator.validate(value)
        self.assertFalse(
            validator.is_valid({**value, "schema": "arkrogue-session-start-v2"})
        )
        old_identity = {"uid": "old-game-uid", "start": 1234, "theme": "rogue_6"}
        self.assertFalse(validator.is_valid({**value, "run": old_identity}))
        run = {**value["run"], "theme": "rogue_5"}
        self.assertFalse(validator.is_valid({**value, "run": run}))

    def test_original_entry_effects_require_provenance_and_exclude_reconstructed_runes(
        self,
    ):
        directory = ROOT / "schemas/player"
        schema = json.loads((directory / "background-effects.schema.json").read_bytes())
        examples = json.loads((directory / "examples.json").read_bytes())
        validator = jsonschema.Draft202012Validator(schema)
        for key in ("background-effects", "pending-background-effects"):
            with self.subTest(key=key):
                value = examples[key]
                validator.validate(value)
                for field in ("provenance", "runes"):
                    broken = copy.deepcopy(value)
                    if field == "provenance":
                        del broken[field]
                    else:
                        broken[field] = [
                            {"key": "enemy_attribute_mul", "blackboard": []}
                        ]
                    self.assertFalse(validator.is_valid(broken))
        pending = copy.deepcopy(examples["pending-background-effects"])
        pending["provenance"][0]["origin"] = "prts_reconstruction"
        self.assertFalse(validator.is_valid(pending))

    def test_record_and_request_size_boundaries(self):
        for path in (
            Path("relative.json"),
            Path("D:/invalid\nrecord.json"),
            Path("D:/" + "x" * 16384),
        ):
            with self.assertRaises(ValueError):
                encode_request("start", 1, 1, path)
        for session, sequence in ((-1, 1), (1, 0), (True, 1), (1, 2**64)):
            with self.assertRaises(ValueError):
                encode_request("end", session, sequence)

    def test_versions_prevent_mutation_and_transport_errors_are_not_retried(self):
        calls = []

        def old(pid, message):
            calls.append(message)
            return {"protocol_version": 3}

        with self.assertRaisesRegex(ValueError, "版本"):
            PlayerClient(1, old).end_battle(1, 1)
        self.assertEqual(calls, ["status\n"])

        def unavailable(pid, message):
            calls.append(message)
            raise TimeoutError("unknown execution result")

        with self.assertRaises(TimeoutError):
            PlayerClient(1, unavailable).get_status()
        self.assertEqual(len(calls), 2)

    def test_wire_samples(self):
        cases = json.loads((ROOT / "schemas/player/request-examples.json").read_bytes())
        for case in cases:
            if "command" not in case:
                continue
            arguments = [
                case["command"],
                case.get("session"),
                case.get("sequence"),
                Path(case["record"]) if case.get("record") else None,
            ]
            if case["valid"]:
                self.assertEqual(encode_request(*arguments), case["wire"])
            else:
                with self.assertRaises(ValueError):
                    encode_request(*arguments)

    def test_only_an_unfinished_loss_presentation_can_offer_confirmation(self):
        example = json.loads((ROOT / "schemas/player/examples.json").read_bytes())[
            "control-response"
        ]
        ready = {
            **example,
            "state": 7,
            "state_name": "Finished",
            "failure_confirmation_ready": True,
        }
        validate_response(ready)
        for broken in (
            {**example, "failure_confirmation_ready": True},
            {**ready, "presentation_complete": True},
            {**ready, "failure_confirmation_ready": 1},
        ):
            with self.assertRaises(ValueError):
                validate_response(broken)

    def test_schema_examples_and_invalid_types(self):
        directory = ROOT / "schemas/player"
        registry = Registry().with_resources(
            (path.name, Resource.from_contents(json.loads(path.read_bytes())))
            for path in directory.glob("*.schema.json")
        )
        examples = json.loads((directory / "examples.json").read_bytes())
        for name, value in examples.items():
            definition = {
                "pending-background-effects": "background-effects",
                "operation-record-duel": "operation-record",
            }.get(name, name)
            schema = json.loads(
                (directory / (definition + ".schema.json")).read_bytes()
            )
            validator = jsonschema.Draft202012Validator(schema, registry=registry)
            validator.validate(value)
            if name == "battle-input":
                for version in (3, 4, 5, 6, 7, 8, 17):
                    self.assertFalse(
                        validator.is_valid(
                            {**value, "schema": f"arkrogue-battle-input-v{version}"}
                        )
                    )
                unknown = copy.deepcopy(value)
                inventory = unknown["roguelike"]["topic_entry"]["scrap_inventory"]
                inventory["value"] = None
                validator.validate(unknown)
                unknown["roguelike"]["entry"]["scrap_inventory"] = inventory
                self.assertFalse(validator.is_valid(unknown))
                for field in ("relic_index", "feature_index"):
                    broken = copy.deepcopy(value)
                    del broken["roguelike"]["entry"]["random_targets"][0][field]
                    self.assertFalse(validator.is_valid(broken))
                broken = copy.deepcopy(value)
                broken["roguelike"]["official_opening"] = {}
                self.assertFalse(validator.is_valid(broken))
            broken = copy.deepcopy(value)
            required_object, required_schema = (
                (broken[0], schema["items"])
                if isinstance(broken, list)
                else (broken, schema)
            )
            del required_object[required_schema["required"][0]]
            self.assertTrue(list(validator.iter_errors(broken)), name)
        for result in RESULTS:
            response = {**examples["control-response"], "result": result}
            validate_response(response)
        with self.assertRaisesRegex(ValueError, "编号"):
            validate_response({**examples["control-response"], "session": "1"})
