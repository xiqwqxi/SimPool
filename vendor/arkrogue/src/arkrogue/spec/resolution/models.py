"""Immutable configuration values shared by analysis and resource planning."""

from __future__ import annotations

from dataclasses import dataclass
import json

from arkrogue.core.json_identity import encoded, identity as identity


@dataclass(frozen=True)
class JsonValue:
    """Keep no mutable references; readers receive independent decoded values."""

    text: str

    @classmethod
    def of(cls, value):
        return cls(encoded(value))

    def read(self):
        return json.loads(self.text)


@dataclass(frozen=True)
class ValidatedConfiguration:
    configuration: JsonValue
    battle_input: JsonValue
    rules_version: str
    summary: JsonValue | None = None

    @classmethod
    def from_frozen(cls, value):
        from arkrogue.core.contracts import validate
        from arkrogue.core.errors import DomainError

        validate(
            "player/battle-input.schema.json",
            value,
            code="configuration.frozen_input_invalid",
        )
        topic_entry = value.get("roguelike", {}).get("topic_entry", {})
        seen_enemies = set()
        for index, enemy in enumerate(topic_entry.get("enemy_hp_ratios", ())):
            identifier = enemy["id"]
            if identifier in seen_enemies:
                raise DomainError(
                    f"敌人生命比例重复指定 {identifier}",
                    code="configuration.frozen_input_invalid",
                    phase="contract",
                    path=f"/roguelike/topic_entry/enemy_hp_ratios/{index}/id",
                )
            seen_enemies.add(identifier)
        temporary = topic_entry.get("temporary_operators", ())
        if temporary:
            roster_size = len(value["operators"])
            instances = set()
            for index, operator in enumerate(temporary):
                instance = operator["player_instance_id"]
                if instance <= roster_size or instance in instances:
                    raise DomainError(
                        f"临时角色实例编号 {instance} 与本场编队或临时名单重复",
                        code="configuration.frozen_input_invalid",
                        phase="contract",
                        path=f"/roguelike/topic_entry/temporary_operators/{index}/player_instance_id",
                    )
                instances.add(instance)
        return cls(JsonValue.of({}), JsonValue.of(value), "frozen-input")
