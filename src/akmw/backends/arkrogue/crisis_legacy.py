"""Archived risk contracts for the original permanent maps and training boards."""

import json
import re
from hashlib import sha256
from pathlib import Path

from .crisis_catalog import _object, _resolve_nodes, _restrictions

_SEASON = re.compile(r"archive_(?:cc(?:beta|[0-9]|1[0-2])|training_[0-9]+)")


def _contract(key, row, descriptions):
    pack = row["packedRune"]
    score, group = row["score"], row["exclusiveGroupId"]
    if (
        not key
        or row["runeId"] != key
        or pack.get("id") != key
        or not isinstance(pack["runes"], list)
        or not pack["runes"]
        or row["essential"] is not False
    ):
        raise ValueError("Invalid legacy contract or package identity")
    # Unlike V2, the old boards repeat the score and mutual exclusion on the package.
    if (
        type(score) is not int
        or score < 0
        or type(pack["points"]) not in (int, float)
        or score != pack["points"]
        or group != pack["mutexGroupKey"]
        or (group is not None and (not isinstance(group, str) or not group))
    ):
        raise ValueError("Inconsistent legacy score or exclusion")
    limit, mask = _restrictions(pack)
    name = row.get("runeName")
    description = pack["description"]
    return dict(
        rune_id=key,
        name=key if not name or name == "None" else name,
        description=descriptions.get(description, description),
        score=score,
        dimension=-1,
        bag=None,
        exclusion=group,
        adjacent=[],
        unlock=None,
        squad_limit=limit,
        excluded_profession_mask=mask,
    )


def _board(season, key, row, digest, descriptions):
    training = season.startswith("archive_training_")
    if (
        not re.fullmatch(r"(?:tr_)?level_rune_[0-9]+-[0-9]+", key)
        or training != key.startswith("tr_")
        or row["stageId"] != key
        or row["levelId"] != "Obt/Rune/" + key.removeprefix("tr_")
    ):
        raise ValueError(f"Invalid legacy map identity for {key}")
    # The UI adds an empty, mandatory archive marker. It carries no battle effects.
    base = row["runes"]["archive_base"]
    if (
        base["runeId"] != "archive_base"
        or base["essential"] is not True
        or base["score"] != 0
        or base["packedRune"]["id"] != "archive_base"
        or base["packedRune"]["runes"] != []
    ):
        raise ValueError(f"Unexpected archive base for {key}")
    nodes, packs, unavailable = {}, {}, {}
    for node, item in row["runes"].items():
        if node == "archive_base":
            continue
        try:
            nodes[node] = _contract(node, item, descriptions)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            # Some historical entries have no package ID. Never invent one.
            unavailable[node] = str(exc)
            continue
        packs[node] = item["packedRune"]
    return dict(
        stage=key,
        stage_id=key,
        level_id=row["levelId"],
        name=row["levelName"].strip(),
        code=row["levelCode"].strip(),
        season=season,
        stage_type="TRAINING" if training else "PERMANENT",
        source_sha256=digest,
        dimension_names=[],
        bags={},
        starts=[],
        keypoints={},
        nodes=nodes,
        packs=packs,
        unavailable=unavailable,
    )


def load_legacy(path: Path) -> dict[str, dict]:
    """Read only first-generation boards, keyed by their archive stage ID."""
    raw = Path(path).read_bytes()
    digest = sha256(raw).hexdigest()
    boards = {}
    try:
        archive = json.loads(raw, object_pairs_hook=_object)
        descriptions = archive.get("legacyDescriptions", {})
        for season, data in archive["seasons"].items():
            if not _SEASON.fullmatch(season):
                continue
            if season != data["seasonId"]:
                raise ValueError(f"Inconsistent legacy season {season}")
            for key, stage in data["stages"].items():
                if key in boards:
                    raise ValueError(f"Ambiguous legacy map {key}")
                boards[key] = _board(season, key, stage, digest, descriptions)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {Path(path).name}: {exc}") from exc
    if not boards:
        raise ValueError("Expected legacy crisis boards in the permanent archive")
    return boards


def legacy_selection(entry: dict, nodes: list[str], operators: list[dict] | None = None) -> dict:
    """Resolve the selected contracts and report their nominal free-play risk."""
    if isinstance(nodes, list):
        for key in nodes:
            if isinstance(key, str) and key in entry["unavailable"]:
                raise ValueError(f"Unavailable legacy contract {key}: {entry['unavailable'][key]}")
    packs, limit, mask = _resolve_nodes(entry, nodes, operators)
    warnings = [f"assistance:{k}" for k in nodes if entry["nodes"][k]["score"] == 0]
    score = sum(entry["nodes"][k]["score"] for k in nodes)
    return dict(
        stage=entry["stage"],
        stage_id=entry["stage_id"],
        level_id=entry["level_id"],
        name=entry["name"],
        code=entry["code"],
        season=entry["season"],
        source_sha256=entry["source_sha256"],
        scope="free_play",
        node_score=score,
        node_dimensions=[],
        bonus_score=0,
        bonus_dimensions=[],
        bonuses=[],
        score=score,
        dimensions=[],
        nodes=nodes.copy(),
        packs=packs,
        warnings=warnings,
        excluded_profession_mask=mask,
        squad_limit=limit,
    )
