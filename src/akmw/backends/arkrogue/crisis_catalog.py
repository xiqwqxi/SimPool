"""Crisis V2 free-play maps, node selections and battle effects.

The season map ID identifies a contract board. Two boards can use the same
level, and multiple positions on one board can carry the same battle package.
Keep all three identities separate, even for zero-point assistance nodes.
"""

import json
import re
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key in crisis season data")
    return obj


def _restrictions(pack):
    limit = None
    mask = 0
    for effect in pack["runes"]:
        if effect["key"] == "global_squad_num_limit":
            values = [v["value"] for v in effect["blackboard"] if v["key"] == "value"]
            if len(values) != 1 or type(values[0]) is not int or values[0] < 1:
                raise ValueError(f"Invalid squad size limit in {pack['id']}")
            limit = min(limit or values[0], values[0])
        elif effect["key"] == "char_exclude":
            selector = effect["selector"]
            professions = selector["professionMask"]
            if (
                type(professions) is not int
                or professions < 1
                or any(value for key, value in selector.items() if key.endswith("Filter"))
            ):
                raise ValueError(f"Unsupported character exclusion in {pack['id']}")
            mask |= professions
    return limit, mask


def _bags(stage, detail, nodes):
    """HIGHEST_TOTAL_SCORE takes one maximum per exclusion group plus all free nodes."""
    members = {}
    for node, row in nodes.items():
        if row["bag"] is not None:
            members.setdefault(row["bag"], []).append(node)
    source = detail.get("bagDataMap", {})
    if members.keys() != source.keys():
        raise ValueError(f"Inconsistent crisis pack membership for {stage}")
    result = {}
    for bag, row in source.items():
        score, dim = row["rewardScore"], row["dimension"]
        if (
            row["slotPackId"] != bag
            or row["mapId"] != stage
            or row["slotPackType"] != "HIGHEST_TOTAL_SCORE"
            or type(score) is not int
            or score < 0
            or type(dim) is not int
            or dim not in range(6)
        ):
            raise ValueError(f"Invalid crisis pack {stage}/{bag}")
        maxima = {}
        for key in members[bag]:
            group = nodes[key]["exclusion"]
            slot = ("group", group) if group is not None else ("node", key)
            maxima[slot] = max(maxima.get(slot, 0), nodes[key]["score"])
        result[bag] = dict(
            name=row["slotPackName"],
            members=members[bag],
            target=sum(maxima.values()),
            score=score,
            dimension=dim,
        )
    return result


def _map(key, stage, detail, season, digest):
    if (
        not re.fullmatch(r"crisis_v2_[0-9]+-[0-9]+(?:_b)?", key)
        or stage["mapId"] != key
        or stage["stageId"] != "level_" + key.removesuffix("_b")
        or stage["levelId"] != "Obt/Crisis/V2/" + stage["stageId"]
    ):
        raise ValueError(f"Invalid crisis map identity for {key}")
    dimensions = [item["desc"].strip() for item in detail["dimensionItemList"]]
    if len(dimensions) != 6 or not all(dimensions):
        raise ValueError(f"Invalid score dimensions for {key}")
    graph = detail["nodeDataMap"]
    starts = []
    keypoints = {}
    nodes = {}
    packs = {}
    for node, row in graph.items():
        edges = row["adjacentNodeList"]
        if not isinstance(edges, list) or any(
            adj not in graph or node not in graph[adj]["adjacentNodeList"] for adj in edges
        ):
            raise ValueError(f"Broken crisis road at {key}/{node}")
        rune_id = row["runeId"]
        if row["nodeType"] != "NORMAL":
            # Some TREASURE records use a single space instead of null.
            if (rune_id or "").strip() or row["nodeType"] not in ("START", "KEYPOINT", "TREASURE"):
                raise ValueError(f"Unexpected non-contract node at {key}/{node}")
            if row["nodeType"] == "START":
                starts.append(node)
            elif row["nodeType"] == "KEYPOINT":
                keypoints[node] = edges
            continue
        rune = detail["runeDataMap"][rune_id]
        pack = rune["packedRune"]
        if not rune_id or rune_id != rune["runeId"] or pack["id"] != rune_id or not pack["runes"]:
            raise ValueError(f"Broken rune identity at {key}/{node}")
        # Every packedRune.points in the first five seasons is zero.
        score, dimension = rune["score"], rune["dimension"]
        if (
            type(score) is not int
            or score < 0
            or type(dimension) is not int
            or not (0 <= dimension < 6 or (dimension == -1 and score == 0))
        ):
            raise ValueError(f"Invalid crisis score at {key}/{node}")
        exclusion = row["mutualExclusionGroup"]
        if exclusion is not None and exclusion not in detail["exclusionDataMap"]:
            raise ValueError(f"Unknown exclusion at {key}/{node}")
        limit, mask = _restrictions(pack)
        packs[rune_id] = pack
        nodes[node] = dict(
            rune_id=rune_id,
            name=rune["runeName"],
            description=pack["description"],
            # Many display strings have unresolved tokens such as {atk:0%}.
            effects=[
                dict(key=e["key"], blackboard=deepcopy(e.get("blackboard", [])))
                for e in pack["runes"]
            ],
            score=score,
            dimension=dimension,
            exclusion=exclusion,
            bag=row.get("slotPackId"),
            adjacent=edges,
            unlock=detail.get("dailyRuneUnlcokDataMap", {}).get(node),
            squad_limit=limit,
            excluded_profession_mask=mask,
        )
    if not starts or not nodes:
        raise ValueError(f"Empty crisis board or missing start for {key}")
    return dict(
        stage=key,
        stage_id=stage["stageId"],
        level_id=stage["levelId"],
        name=stage["name"].strip(),
        code=stage["code"].strip(),
        stage_type=stage["stageType"],
        season=season,
        source_sha256=digest,
        dimension_names=dimensions,
        starts=starts,
        keypoints=keypoints,
        bags=_bags(key, detail, nodes),
        nodes=nodes,
        packs=packs,
    )


def load_maps(directory: Path) -> dict[str, dict]:
    """Read local season exports, retaining the source hash of each board."""
    result = {}
    for path in sorted(Path(directory).glob("crisis_v2_season_*_1.json")):
        raw = path.read_bytes()
        digest = sha256(raw).hexdigest()
        try:
            data = json.loads(raw, object_pairs_hook=_object)
            season = data["seasonId"]
            stages, details = data["mapStageDataMap"], data["mapDetailDataMap"]
            if path.stem != season or not stages or stages.keys() != details.keys():
                raise ValueError("Inconsistent season identity or maps")
            for key, stage in stages.items():
                if key in result:
                    raise ValueError(f"Ambiguous crisis map {key}")
                result[key] = _map(key, stage, details[key], season, digest)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid {path.name}: {exc}") from exc
    if not result:
        raise ValueError("Expected crisis_v2_season_*_1.json in the crisis seasons directory")
    return result


def _warnings(entry, nodes, packs):
    # Keypoints can connect two selected nodes. We cannot assume that the
    # account already cleared a challenge, which would add another start.
    edges = {k: entry["nodes"][k]["adjacent"] for k in nodes} | entry["keypoints"]
    pending = set(edges)
    reached = set(entry["starts"])
    while linked := {k for k in pending if reached.intersection(edges[k])}:
        reached.update(linked)
        pending -= linked
    if loose := pending.intersection(nodes):
        yield "no_selected_path_to_start:" + ",".join(sorted(loose))
    gated = [k for k in nodes if entry["nodes"][k]["unlock"]]
    if gated:
        yield "daily_unlock_unchecked:" + ",".join(gated)
    for rune_id, count in Counter(p["id"] for p in packs).items():
        if count > 1:
            yield f"stacking_unverified:{rune_id}"


def _resolve_nodes(entry, nodes, operators):
    if not isinstance(nodes, list) or any(not isinstance(k, str) for k in nodes):
        raise ValueError("Select an ordered list of crisis node IDs")
    if len(nodes) != len(set(nodes)):
        raise ValueError("Repeated crisis node")
    exclusions = set()
    packs = []
    limit = None
    mask = 0
    for key in nodes:
        if key not in entry["nodes"]:
            raise ValueError(f"Unknown or non-selectable crisis node {key}")
        row = entry["nodes"][key]
        # The original package's mutexGroupKey is not a board exclusion.
        group = row["exclusion"]
        if group is not None:
            if group in exclusions:
                raise ValueError(f"Mutually exclusive crisis nodes in {group}")
            exclusions.add(group)
        if row["squad_limit"] is not None:
            limit = min(limit or row["squad_limit"], row["squad_limit"])
        mask |= row["excluded_profession_mask"]
        # Distinct positions carrying the same effect may stack. Conversion
        # of selector enums must never modify the next position or plan.
        packs.append(deepcopy(entry["packs"][row["rune_id"]]))
    if operators is not None and limit is not None and len(operators) > limit:
        raise ValueError(f"Crisis squad limit is {limit}, received {len(operators)} operators")
    return packs, limit, mask


def selection(entry: dict, nodes: list[str], operators: list[dict] | None = None) -> dict:
    """Resolve ordered node IDs without mutating a board or claiming season eligibility."""
    packs, limit, mask = _resolve_nodes(entry, nodes, operators)
    base = [0] * 6
    extra = [0] * 6
    totals = Counter()
    for key in nodes:
        row = entry["nodes"][key]
        if row["score"]:
            base[row["dimension"]] += row["score"]
        if row["bag"] is not None:
            totals[row["bag"]] += row["score"]
    bonuses = []
    for key in sorted(totals):
        bag = entry["bags"][key]
        if bag["score"] and totals[key] >= bag["target"]:
            extra[bag["dimension"]] += bag["score"]
            bonuses.append(key)
    dimensions = [a + b for a, b in zip(base, extra, strict=True)]
    return dict(
        stage=entry["stage"],
        stage_id=entry["stage_id"],
        level_id=entry["level_id"],
        name=entry["name"],
        code=entry["code"],
        season=entry["season"],
        source_sha256=entry["source_sha256"],
        scope="free_play",
        node_score=sum(base),
        node_dimensions=base,
        bonus_score=sum(extra),
        bonus_dimensions=extra,
        bonuses=bonuses,
        score=sum(dimensions),
        dimensions=dimensions,
        nodes=nodes.copy(),
        packs=packs,
        warnings=list(_warnings(entry, nodes, packs)),
        excluded_profession_mask=mask,
        squad_limit=limit,
    )
