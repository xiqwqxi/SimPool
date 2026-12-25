"""Read observed HP writes and keep changes outside the setter separate."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from pathlib import Path

from akmw.backends.arkrogue import inspect_case

_PREVIEW = 100


@dataclass(eq=False)
class _Instance:
    """Identity lasts from one appeared row to its corresponding left row."""

    side: str
    uid: int
    target_id: str | None
    ordinal: int | None
    appeared: int
    left: int | None = None
    hp: int | None = None

    def identity(self):
        return dict(side=self.side, uid=self.uid, target_id=self.target_id, ordinal=self.ordinal)


def _frames(directory, end):
    # Setter callbacks can precede the frame marker. Finish the entire tick,
    # including the last requested one, before reconciling sparse snapshots.
    with (directory / "frames.jsonl").open("rb") as stream:
        kinds = {"frame", "appeared", "left", "changed", "hp_set"}
        rows = (row for row in map(json.loads, stream) if row["kind"] in kinds)
        previous = None
        for tick, group in groupby(rows, key=itemgetter("frame")):
            if tick > end:
                break
            if previous is not None and tick < previous:
                raise ValueError("HP callbacks out of frame order")
            yield tick, list(group)
            previous = tick


def _totals():
    return Counter(
        writes=0,
        direct=0,
        unknown=0,
        skill_confirmed=0,
        lost_raw=0,
        gained_raw=0,
        damage_raw=0,
        healing_raw=0,
    )


def _add(bucket, delta):
    bucket["lost_raw"] += max(0, -delta)
    bucket["gained_raw"] += max(0, delta)


def _source(row):
    # Never infer causality from an active skill or a nearby attack.
    if row.get("attribution") != "direct":
        return None, row.get("attribution_reason") or "no_direct_context"
    if not row["uid"]:
        return None, "unbound_target"
    if not row.get("context") or not row.get("source_id") or not row.get("source_uid"):
        return None, "incomplete_source"
    return row["source_id"], None


class _Ledger:
    """Only observed setter deltas can enter this ledger, never frame-only gaps."""

    def __init__(self):
        self.groups = defaultdict(_totals)
        self.targets = defaultdict(_totals)
        self.totals = _totals()
        self.losses = Counter(direct=0, unknown=0, damage=0, direct_raw=0, unknown_raw=0)
        self.unknown = Counter()
        self.same_frame = Counter()
        self.preview = []

    def record(self, row, instance):
        t, target = row["frame"], instance.target_id
        before, after = row["hp_before_raw"], row["hp_raw"]
        if instance.uid:
            self.same_frame[t, instance] += 1
        source, reason = _source(row)
        skill = (row.get("skill_id") or None) if source else None
        delta = after - before
        damage = bool(source and row.get("is_damage") is True and not row.get("is_heal"))
        heal = bool(source and row.get("is_heal") is True and not row.get("is_damage"))
        if delta < 0:
            credit = "direct" if source else "unknown"
            self.losses[credit] += 1
            self.losses[f"{credit}_raw"] -= delta
            self.losses["damage"] += int(damage)
        if reason:
            self.unknown[reason] += 1
        group = (target, row.get("source_side") if source else None, source, skill)
        for bucket in (self.totals, self.targets[instance.side, target], self.groups[group]):
            bucket["writes"] += 1
            bucket["direct" if source else "unknown"] += 1
            bucket["skill_confirmed"] += int(bool(skill))
            _add(bucket, delta)
            if damage and delta < 0:
                bucket["damage_raw"] -= delta
            if heal and delta > 0:
                bucket["healing_raw"] += delta
        if len(self.preview) < _PREVIEW:
            self.preview.append(
                dict(
                    frame=t,
                    **instance.identity(),
                    hp_before_raw=before,
                    hp_raw=after,
                    requested_hp_raw=row["requested_hp_raw"],
                    source_id=source,
                    source_side=row.get("source_side") if source else None,
                    source_uid=row.get("source_uid") if source else None,
                    skill_id=skill,
                    context=row.get("context"),
                    unknown_reason=reason,
                    is_damage=row.get("is_damage") if source else None,
                    is_heal=row.get("is_heal") if source else None,
                    damage_type=row.get("damage_type") if source else None,
                    ability_uid=row.get("ability_uid") if source else None,
                    ability_class=row.get("ability_class") if source else None,
                    ability_origin=row.get("ability_origin") if source else None,
                )
            )

    def report(self):
        return dict(
            losses=dict(self.losses),
            totals=dict(self.totals),
            by_target=[dict(side=s, target_id=tid, **v) for (s, tid), v in self.targets.items()],
            by_source=[
                dict(target_id=tid, source_side=side, source_id=src, skill_id=skill, **v)
                for (tid, side, src, skill), v in self.groups.items()
            ],
            same_frame_groups=sum(n > 1 for n in self.same_frame.values()),
            same_frame_writes=sum(n for n in self.same_frame.values() if n > 1),
            unknown_reasons=dict(self.unknown),
            events=self.preview,
            omitted_events=self.totals["writes"] - len(self.preview),
        )


def attribute_hp(
    directory: Path,
    *,
    start: int | None = None,
    end: int | None = None,
    unit: str | None = None,
    ordinal: int | None = None,
) -> dict:
    """Filter targets by resource and optionally its one-based enemy appearance in this case."""
    case = inspect_case(directory)
    trace = case["trace"]
    start = trace["first"] if start is None else start
    end = trace["last"] if end is None else end
    if (
        type(start) is not int
        or type(end) is not int
        or not trace["first"] <= start <= end <= trace["last"]
        or (unit is not None and (not isinstance(unit, str) or not unit.strip()))
        or (ordinal is not None and (not unit or type(ordinal) is not int or ordinal < 1))
    ):
        raise ValueError("invalid HP query window, target or enemy ordinal")

    live = {}
    unobserved = {}
    appearances = Counter()
    selected = None
    ledger = _Ledger()
    coverage = Counter()
    missing = {}

    def matches(instance):
        if ordinal is None:
            return unit is None or instance.target_id == unit
        return instance is selected and bool(instance.uid)

    def gap(instance, t, before, after, reason):
        if before is None or before == after or t < start or not matches(instance):
            return
        entry = missing.setdefault(
            (instance, reason),
            dict(
                **instance.identity(),
                reason=reason,
                first=t,
                last=t,
                changes=0,
                lost_raw=0,
                gained_raw=0,
            ),
        )
        entry["last"] = t
        entry["changes"] += 1
        _add(entry, after - before)

    for t, rows in _frames(directory, end):
        # Index births before reading callbacks, but count only appeared rows,
        # never enemy_born callbacks or UID values shared between generations.
        arriving = defaultdict(list)
        for row in rows:
            if row["kind"] != "appeared":
                continue
            side, uid, resource = row["side"], row["uid"], row["id"]
            number = None
            if side == "enemy":
                appearances[resource] += 1
                number = appearances[resource]
            instance = _Instance(side, uid, resource, number, t)
            arriving[side, uid].append(instance)
            if ordinal is not None and number == ordinal and resource == unit:
                selected = instance

        # Keep snapshots and the setter chain independent. An omitted HP field
        # means the snapshot still has its previous value, even after a setter.
        written = {}
        snapshots = {}
        for row in rows:
            kind = row["kind"]
            if kind == "frame":
                continue
            key = row["side"], row["uid"]
            if kind == "appeared":
                instance = live[key] = arriving[key].pop(0)
                snapshots[instance] = row["hp_raw"]
                unobserved.pop(key, None)
                continue
            if kind == "left":
                live.pop(key).left = t
                continue
            if kind == "changed":
                if "hp_raw" in row:
                    snapshots[live[key]] = row["hp_raw"]
                continue

            before, after = row["hp_before_raw"], row["hp_raw"]
            target = row.get("target_id") or None
            instance = live.get(key) if key[1] else None
            visible = instance is not None
            if key[1] and not visible and len(arriving.get(key, ())) == 1:
                instance = arriving[key][0]
            if instance is not None:
                if target and target != instance.target_id:
                    raise ValueError("HP target differs from the observed instance")
                gap(instance, t, written.get(instance, instance.hp), before, "setter_chain_gap")
                written[instance] = after
            elif key[1]:
                # Resource-wide queries can report unbound writes, but cannot
                # carry them through a later appearance into a specific life.
                instance = unobserved.get(key)
                if instance is None or instance.target_id != target:
                    instance = unobserved[key] = _Instance(*key, target, None, t)
                gap(instance, t, instance.hp, before, "setter_chain_gap")
                instance.hp = after
            else:
                instance = _Instance(*key, target, None, t)
            target = instance.target_id
            if t < start or (unit and target != unit):
                continue
            if ordinal is not None and not matches(instance):
                if key[0] == "enemy" and instance.ordinal is None:
                    coverage["excluded_unbound"] += 1
                    coverage["unbound_uid"] += int(not key[1])
                continue
            # Unbound positive initialization is not evidence of a heal.
            if not visible and before == 0 and after > 0:
                coverage["possible_initialization"] += 1
                continue
            if not target:
                coverage["unknown_target_id"] += 1
            if not key[1]:
                coverage["unbound_uid"] += 1
            ledger.record(row, instance)

        for instance in dict.fromkeys((*written, *snapshots)):
            if instance.left is not None:
                # A disappearance provides no HP reading. It does not imply death.
                continue
            final = snapshots.get(instance, instance.hp)
            gap(instance, t, written.get(instance, instance.hp), final, "frame_only")
            instance.hp = final

    status = None
    if ordinal is not None:
        if selected is None:
            status = "not_observed"
        elif not selected.uid:
            status = "unbound_uid"
        elif selected.left is not None and selected.left < start:
            status = "outside_window"
        else:
            status = "observed"
    return dict(
        schema="research-arkrogue-hp/1",
        basis="observed_hp_set",
        stage=case["stage"],
        seed=case["seed"],
        scale=trace["scale"],
        start=start,
        end=end,
        unit=unit,
        ordinal=ordinal,
        instance=(
            dict(**selected.identity(), appeared=selected.appeared, left=selected.left)
            if selected is not None
            else None
        ),
        **ledger.report(),
        coverage=dict(
            observed_setter=bool(trace["counts"].get("hp_set")),
            instance_status=status,
            excluded_unbound=coverage["excluded_unbound"],
            excluded_initialization=coverage["possible_initialization"],
            writes_without_target_id=coverage["unknown_target_id"],
            writes_without_uid=coverage["unbound_uid"],
            uncovered_changes=list(missing.values()),
            limits=["frame_differences_are_not_hits", "no_inferred_skill", "no_overkill_credit"],
        ),
        evidence=case["sha256"]["frames.jsonl"],
    )
