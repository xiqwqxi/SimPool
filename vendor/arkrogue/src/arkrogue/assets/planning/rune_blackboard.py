"""Project the pinned runtime's cross-Rune preprocessing for resource selection."""

from ctypes import c_float
from math import floor


RUNE_BLACKBOARD_WRITERS = {
    "assign_other_rune_blackb": 502,
    "add_other_rune_blackb": 499,
}
EXCLUDE_OTHER_RUNE = "exclude_other_rune"
RUNE_PREPROCESS_PRIORITY = {**RUNE_BLACKBOARD_WRITERS, EXCLUDE_OTHER_RUNE: 500}


def normalized_rune_key(rune):
    key = rune["key"]
    return key.lower() if isinstance(key, str) else key


def read_blackboard(rows):
    """Blackboard.TryGetString and _TryGetNumber find the first value of each type."""
    values = {}
    for row in rows:
        pair = values.setdefault(row["key"].casefold(), {})
        if row.get("valueStr"):
            pair.setdefault("valueStr", row["valueStr"])
        else:
            pair.setdefault("value", row.get("value"))
    return values


def read_blackboard_int(board, key, default):
    value = board.get(key, {}).get("value", default)
    float32_max = 3.4028234663852886e38
    if not -float32_max <= value <= float32_max:
        raise ValueError(f"黑板 {key} 超出原版单精度数值范围")
    number = c_float(value).value
    # TryGetInt (31477) 先向下取整，固定版的转换指令溢出时返回 Int32.MinValue。
    if not -(1 << 31) <= number < (1 << 31):
        return -(1 << 31)
    return floor(number)


def _assign(target, source):
    # Blackboard.Assign (31459) replaces the first case-insensitive key match.
    indices = {}
    for index, row in enumerate(target):
        indices.setdefault(row["key"].casefold(), index)
    for row in source:
        index = indices.setdefault(row["key"].casefold(), len(target))
        if index == len(target):
            target.append(row)
        else:
            target[index] = row


def _add(target, source):
    # AddBlackboardStrictly (31496) adds only to existing numeric entries.
    for index, row in enumerate(target):
        if row.get("valueStr"):
            continue
        incoming = source.get(row["key"].casefold(), {}).get("value")
        if incoming is not None:
            number = c_float(row.get("value") or 0).value + c_float(incoming).value
            target[index] = {**row, "value": c_float(number).value}


def rune_matches_map(rune, tags):
    # InitIfNot clears mapTagFilter without filter_map_tag. With it present,
    # VerifySelf requires a match against the appended list, even if it is empty.
    board = read_blackboard(rune["blackboard"] or ())
    raw_filter = board.get("filter_map_tag", {}).get("valueStr")
    if not raw_filter:
        return True
    declared = (rune.get("selector") or {}).get("mapTagFilter") or ()
    return not tags.isdisjoint(declared) or any(
        tag and tag in tags for tag in raw_filter.split("|")
    )


def project_rune_preprocessing(records, tags=None):
    # The queue inserts lower priority and newer ties first. PreprocessRuneData
    # (87023) visits it backwards, so equal priorities execute in creation order.
    preprocessors = sorted(
        (
            (key, rune["blackboard"] or ())
            for _, rune in records
            if (key := normalized_rune_key(rune)) in RUNE_PREPROCESS_PRIORITY
            and (tags is None or rune_matches_map(rune, tags))
        ),
        key=lambda entry: -RUNE_PREPROCESS_PRIORITY[entry[0]],
    )
    if not preprocessors:
        return records
    targets = []
    projected = []
    for index, (reason, rune) in enumerate(records):
        if (
            normalized_rune_key(rune) not in RUNE_PREPROCESS_PRIORITY
            and rune["blackboard"]
            and (tags is None or rune_matches_map(rune, tags))
        ):
            board = list(rune["blackboard"])
            rune = {**rune, "blackboard": board}
            targets.append((index, board))
        projected.append((reason, rune))
    excluded = set()
    for kind, source in preprocessors:
        values = read_blackboard(source)
        if kind == EXCLUDE_OTHER_RUNE:
            aliases = set(values.get("key", {}).get("valueStr", "").split("|")) - {""}
        else:
            alias = values.get("rune_alias", {}).get("valueStr")
            aliases = {alias} if alias else set()
        if not aliases:
            continue
        for index, board in targets:
            target_alias = next(
                (
                    row["valueStr"]
                    for row in board
                    if row["key"].casefold() == "rune_alias" and row.get("valueStr")
                ),
                None,
            )
            if target_alias in aliases:
                if kind == EXCLUDE_OTHER_RUNE:
                    excluded.add(index)
                elif kind == "assign_other_rune_blackb":
                    _assign(board, source)
                else:
                    _add(board, values)
    # The original removes invalid runes after all preprocessing calls.
    for index in excluded:
        projected[index] = (projected[index][0], None)
    return projected
