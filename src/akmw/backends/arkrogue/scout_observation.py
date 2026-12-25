"""An in-memory index of verified native state changes. All intervals are inclusive."""

import json
from bisect import bisect_right
from collections import Counter, defaultdict
from io import BytesIO
from operator import itemgetter

from .trace import SCOUT_EVENTS, require


class _Unit:
    """Store per-field changes, including map coordinates and fixed point HP/SP."""

    def __init__(self, row, ordinal, through):
        self.unit = row["id"]
        self.side = row["side"]
        self.uid = row["uid"]
        self.ordinal = ordinal
        self.first = row["frame"]
        self.left = None
        self.last = through
        self.exit = None
        self.series = defaultdict(list)
        self.sample(row)

    def sample(self, row):
        t = row["frame"]
        require(self.first <= t <= self.last, "Sample outside unit lifetime")
        for key, value in row.items():
            if key not in ("kind", "frame", "side", "uid", "id", "hp_before_raw"):
                pairs = self.series[key]
                if not pairs or pairs[-1][1] != value:
                    pairs.append((t, value))

    def at(self, t):
        return {
            k: pairs[bisect_right(pairs, t, key=itemgetter(0)) - 1][1]
            for k, pairs in self.series.items()
            if pairs[0][0] <= t
        }

    def spans(self, *keys, through=None):
        last = self.last if through is None else min(through, self.last)
        times = sorted({t for k in keys for t, _ in self.series.get(k, ()) if t <= last})
        for i, t in enumerate(times):
            state = self.at(t)
            end = times[i + 1] - 1 if i + 1 < len(times) else last
            yield dict(start=t, end=end, **{k: state.get(k) for k in keys})

    def reference(self):
        return dict(side=self.side, uid=self.uid, unit=self.unit, ordinal=self.ordinal)

    def summary(self):
        require(
            self.series.get("attacking") and self.series["attacking"][0][0] == self.first,
            "Missing initial scout unit state",
        )

        def windows(key):
            return [[r["start"], r["end"]] for r in self.spans(key) if r[key]]

        row = dict(
            **self.reference(),
            born=self.first,
            left=self.left,
            last=self.last,
            path=list(self.spans("row", "col", through=self.exit)),
            attack_state=windows("attacking"),
        )
        if self.side == "enemy":
            row.update(
                exit=self.exit,
                blocks=[s for s in self.spans("blocker", through=self.exit) if s["blocker"]],
                properties=list(self.spans("volume", "life_cost")),
            )
        else:
            row.update(
                skill_id=self.at(self.first).get("skill_id"),
                ready=windows("skill_ready"),
                active=windows("in_skill"),
                block_load=list(self.spans("capacity", "occupied")),
            )
        return row


def _index(blob, end):
    """Frame offsets into the same immutable bytes used for all later event queries."""
    grouped = defaultdict(list)
    counts = Counter()
    units = {}
    offsets = []
    stream = BytesIO(blob)
    for line in iter(stream.readline, b""):
        row = json.loads(line)
        kind = row["kind"]
        if kind in ("start", "end"):
            continue
        t = row["frame"]
        require(
            type(t) is int and 0 <= t <= end and t in (len(offsets) - 1, len(offsets)),
            "Scout event outside continuous frame order",
        )
        if t == len(offsets):
            offsets.append(stream.tell() - len(line))
        if kind in ("appeared", "changed", "scout_unit", "left"):
            key = row["side"], row["uid"]
            if kind == "appeared":
                require(key not in units, "Reused unit identity")
                spec = row["side"], row["id"]
                counts[spec] += 1
                units[key] = _Unit(row, counts[spec], end)
            else:
                require(key in units, "Unbound unit change")
                if kind == "left":
                    units[key].left = t
                    units[key].last = t - 1
                else:
                    units[key].sample(row)
        elif kind in SCOUT_EVENTS or kind in ("frame", "wave_started", "enemy_born", "enemy_exit"):
            grouped[kind].append({k: v for k, v in row.items() if k != "kind"})
    require(len(offsets) == end + 1, "Missing frame data")
    offsets.append(len(blob))
    return grouped, units, offsets


def _schedule(data, defeat):
    (header,) = data["scout_schedule"]
    require(
        header["frame"] == 0 and type(header["waves"]) is int and header["waves"] >= 0,
        "Invalid initial schedule",
    )
    waves = {}
    for w in data["scout_wave"]:
        idx = w["wave"]
        require(w["frame"] == 0 and idx not in waves, "Repeated wave")
        waves[idx] = dict(
            w, started=None, planned=0, observed=0, after_defeat=0, first=None, last=None
        )
    require(list(waves) == list(range(header["waves"])), "Missing wave metadata")
    for w in data["wave_started"]:
        item = waves.get(w["wave"])
        require(item is not None and item["started"] is None, "Unexpected wave start")
        item["started"] = w["frame"]
    actions = {}
    for spec in data["scout_action"]:
        key = tuple(spec["action_id"])
        require(
            spec["frame"] == 0
            and len(key) == 3
            and all(type(v) is int and v >= 0 for v in key)
            and key[:2] == (spec["wave"], spec["fragment"])
            and key[0] in waves
            and key not in actions
            and spec["key"]
            and type(spec["count"]) is int
            and spec["count"] > 0,
            "Invalid or repeated enabled spawn action",
        )
        actions[key] = dict(spec, observed=0, frames=[])
        waves[key[0]]["planned"] += spec["count"]
    spawns = {}
    unbound = []
    for r in data["scout_spawn"]:
        uid = r["uid"]
        entry = r
        entry.update(source="summon" if r["summon"] else "other", sequence=None)
        if r["main"]:
            key = tuple(r["action_id"])
            action = actions.get(key)
            if action is None or any(r[k] != action[k] for k in ("key", "route", "extra_route")):
                # A dynamic wave can differ from the initial schedule. Preserve
                # the callback for analysis without counting it as a matched slot.
                entry["source"] = "changed_schedule"
            else:
                require(not r["summon"], "Summon bound to a main wave")
                action["observed"] += 1
                action["frames"].append(r["frame"])
                entry.update(source="scheduled", sequence=action["observed"])
                wave = waves[key[0]]
                wave["observed"] += 1
                wave["after_defeat"] += int(r["frame"] > defeat)
                if wave["first"] is None:
                    wave["first"] = r["frame"]
                wave["last"] = r["frame"]
        if uid and uid not in spawns:
            spawns[uid] = entry
        else:
            unbound.append(entry)
    missing = excess = 0
    for action in actions.values():
        delta = action["count"] - action["observed"]
        missing += max(0, delta)
        excess += max(0, -delta)
        action["pending"] = max(0, delta)
    return dict(
        native_total=header["total"],
        waves=list(waves.values()),
        actions=list(actions.values()),
        missing=missing,
        excess=excess,
        unbound_spawns=unbound,
    ), spawns


def _intervals(rows, start, last):
    """Open on a real state sample. Close just before the next change."""
    for i, r in enumerate(rows):
        first = r["frame"]
        end = last if i + 1 == len(rows) else rows[i + 1]["frame"] - 1
        require(start <= first <= end <= last, "Invalid tactical sample interval")
        yield dict(
            start=first,
            end=end,
            **{k: v for k, v in r.items() if k not in ("frame", "side", "uid")},
        )


def _resources(data, end, board):
    status = data["scout_status"]
    require(
        status
        and status[0]["frame"] == 0
        and data["scout_hand"]
        and data["scout_hand"][0]["frame"] == 0,
        "Missing scout resources",
    )
    timeline = []
    cursor = 0
    for frame in data["frame"]:
        t = frame["frame"]
        if cursor + 1 < len(status) and status[cursor + 1]["frame"] == t:
            cursor += 1
        last = timeline[-1] if timeline else None
        if (
            not last
            or status[cursor]["frame"] == t
            or (last["life"], last["cost"]) != (frame["life"], frame["cost"])
        ):
            timeline.append({**status[cursor], **frame})
    require(cursor + 1 == len(status), "Repeated or out-of-order status")
    cards = []
    masks = []
    samples = []
    signatures = {}
    hand_by_frame = data["scout_hand"]
    for group in _intervals(hand_by_frame, 0, end):
        seen = set()
        for card in group["hand"]:
            require(card["card"] not in seen, "Duplicate hand card")
            seen.add(card["card"])
            cards.append(dict(card, start=group["start"], end=group["end"]))
    cursor = 0
    previous = -1
    width, height = board["width"], board["height"]
    for sample in data["scout_tiles"]:
        t = sample["frame"]
        require(previous < t and sample["width"] == width, "Map or placement clock changed")
        previous = t
        while cursor + 1 < len(hand_by_frame) and hand_by_frame[cursor + 1]["frame"] <= t:
            cursor += 1
        ready = {
            c["card"]: c
            for c in hand_by_frame[cursor]["hand"]
            if c["ready"] and not c.get("hidden")
        }
        options = []
        for option in sample["options"]:
            uid = option["card"]
            cells = tuple(option["cells"])
            require(
                uid in ready
                and sorted(set(cells)) == list(cells)
                and all(type(i) is int and 0 <= i < width * height for i in cells),
                "Invalid scout placement sample",
            )
            card = ready.pop(uid)
            if cells not in signatures:
                signatures[cells] = len(masks)
                masks.append([list(divmod(i, width)) for i in cells])
            options.append(
                dict(actor=card["id"], card=uid, price=card["cost"], mask=signatures[cells])
            )
        require(not ready, "Missing ready card tile check")
        samples.append(dict(frame=t, options=options))
    required = (
        set(range(0, end + 1, 30))
        | {r["frame"] for r in hand_by_frame}
        | {r["frame"] for r in data["lab_scout"]}
    )
    require(required.issubset({s["frame"] for s in samples}), "Skipped tile check")
    return dict(changes=timeline, hand=cards, masks=masks, placements=samples)


def _leaks(data, units, board, defeat):
    """An exit receipt measures a debit. A later 'left' is a different event."""
    callbacks = data["enemy_exit"]
    receipts = data["scout_exit"]

    def key(r):
        return r["frame"], r["uid"]

    require(Counter(map(key, callbacks)) == Counter(map(key, receipts)), "Missing exit observation")
    events = {key(r): r for r in callbacks}
    ambiguous = {r["frame"] for r in receipts if r["nested"]}
    goals = {(r["row"], r["col"]) for r in board["tiles"] if r["is_end"]}
    leaks = []
    for r in receipts:
        t = r["frame"]
        unit = units.get(("enemy", r["uid"])) if r["uid"] else None
        bound = unit is not None and unit.first <= t <= unit.last + 1
        tile = None
        if bound:
            require(unit.exit is None, "Repeated exit for one enemy")
            unit.exit = t
            pos = unit.at(min(t, unit.last))
            tile = pos.get("row"), pos.get("col")
        callback = events[key(r)]
        require(callback["finish_reason"] == 1, "Invalid exit reason")
        delta = r["life_before"] + r["temp_before"] - r["life"] - r["temporary"]
        leaks.append(
            dict(
                **r,
                unit=unit.unit if bound else None,
                ordinal=unit.ordinal if bound else None,
                born=unit.first if bound else None,
                gate=list(tile) if tile in goals else None,
                hp_raw=callback["hp_raw"] if r["uid"] else None,
                phase="before" if t < defeat else "fatal" if t == defeat else "later",
                debit=None if t in ambiguous else delta,
            )
        )
    return leaks


def _appearance_index(data, units, defeat):
    schedule, spawns = _schedule(data, defeat)
    born = Counter((r["uid"], r["frame"]) for r in data["enemy_born"])
    enemies = [u for u in units.values() if u.side == "enemy"]
    appearances = Counter((u.uid, u.first) for u in enemies)
    unbound = []
    for unit in enemies:
        entry = spawns.get(unit.uid)
        if not entry:
            unbound.append(unit.uid)
            continue
        require(
            entry["id"] == unit.unit and entry["frame"] <= unit.first,
            "Spawn differs from observed enemy",
        )
        entry.update(ordinal=unit.ordinal, appeared=unit.first, exit=unit.exit, left=unit.left)
    # Preserve callback order, including unresolved creations and summons.
    records = data["scout_spawn"]
    sources = Counter(r["source"] for r in records)
    bindings = dict(
        unbound_created=[r for r in records if "appeared" not in r],
        unbound_appearances=unbound,
        unmatched_birth_callbacks=sum((born - appearances).values()),
        missing_birth_callbacks=sum((appearances - born).values()),
    )
    totals = dict(
        main_planned=sum(w["planned"] for w in schedule["waves"]),
        main_observed=sum(w["observed"] for w in schedule["waves"]),
        summoned=sources["summon"],
        other=sources["other"] + sources["changed_schedule"],
        created=len(records),
        birth_callbacks=born.total(),
        appeared=len(enemies),
        births_after_defeat=sum(u.first > defeat for u in enemies),
        spawned_after_defeat=sum(r["frame"] > defeat for r in records),
        last_spawn=records[-1]["frame"] if records else None,
        pending=schedule["missing"],
        excess=schedule["excess"],
        main_complete=(
            schedule["missing"] == schedule["excess"] == 0
            and not sources["changed_schedule"]
            and not schedule["unbound_spawns"]
            and all(w["started"] is not None or not w["planned"] for w in schedule["waves"])
        ),
    )
    return schedule, records, bindings, totals


class ScoutTimeline:
    """Use load_scout() to open a verified pair. No engine or action methods."""

    def __init__(self, scout, defeat):
        self.end = scout["end"]
        self.defeat = defeat
        self._passive = scout["passive"]
        cutoff = defeat if defeat is not None else self.end + 1
        self._blob = scout["path"].read_bytes()
        data, self._units, self._offsets = _index(self._blob, self.end)
        board = {k: scout["board"][k] for k in ("width", "height", "tiles")}
        board["sampled_at"] = scout["board_frame"]
        leaks = _leaks(data, self._units, board, cutoff)
        schedule, spawns, bindings, totals = _appearance_index(data, self._units, cutoff)
        resources = _resources(data, self.end, board)
        bindings["unbound_exits"] = sum(r["born"] is None for r in leaks)
        final = resources["changes"][-1]
        terminal = scout["final"]
        require(
            (final["life"], final["temporary"], final["slots"], final["cost"], final["remaining"])
            == (
                terminal["life_point"],
                terminal["temp_life_point"],
                terminal["remaining_character_cnt"],
                terminal["cost"],
                terminal["remaining_enemies"],
            ),
            "Scout final resource mismatch",
        )
        bound = not any(bindings.values())
        settled = scout["stop"] == "finished" and final["remaining"] == 0
        coverage = dict(
            **totals,
            **bindings,
            remaining_at_end=final["remaining"],
            bindings_complete=bound,
            settled=settled,
            complete=totals["main_complete"] and bound and settled,
            checked_placement_frames=len(resources["placements"]),
        )
        self.report = dict(
            coverage=coverage,
            schedule=schedule,
            spawns=spawns,
            leaks=leaks,
            resources=resources,
            board=board,
            units=[u.summary() for u in self._units.values()],
        )
        self._tiles = {s["frame"]: s["options"] for s in resources["placements"]}
        require(
            all(t in self._tiles for t in scout["tile_at"] if t <= self.end),
            "Missing requested tile check",
        )

    def events(self, first, last, kinds=()):
        """Original callbacks, in native order, including unbound IDs and exact HP writes."""
        if type(first) is not int or type(last) is not int or not 0 <= first <= last <= self.end:
            raise ValueError("Outside the observed scout interval")
        wanted = set(kinds)
        rows = self._blob[self._offsets[first] : self._offsets[last + 1]]
        for line in BytesIO(rows):
            r = json.loads(line)
            if r["kind"] != "end" and (not wanted or r["kind"] in wanted):
                yield r

    def frame(self, t):
        if type(t) is not int or not 0 <= t <= self.end:
            raise ValueError("Outside the observed scout interval")
        resources = self.report["resources"]
        changes = resources["changes"]
        status = changes[bisect_right(changes, t, key=itemgetter("frame")) - 1]
        tiles = self._tiles.get(t)
        units = []
        for u in self._units.values():
            if u.first <= t <= u.last:
                state = dict(**u.reference(), **u.at(t))
                if u.side == "enemy":
                    state["exited"] = u.exit is not None and u.exit <= t
                units.append(state)
        return dict(
            frame=t,
            protected=not self._passive and t >= self.defeat,
            resources=status,
            hand=[c for c in resources["hand"] if c["start"] <= t <= c["end"]],
            placements=[dict(v, cells=resources["masks"][v["mask"]]) for v in tiles]
            if tiles is not None
            else None,
            units=units,
        )

    def unit(self, name, ordinal=None):
        if ordinal is not None and (type(ordinal) is not int or ordinal < 1):
            raise ValueError("Expected a positive appearance ordinal")
        return [
            u
            for u in self.report["units"]
            if u["unit"] == name and (ordinal is None or u["ordinal"] == ordinal)
        ]

    def cell(self, row, col):
        board = self.report["board"]
        if not (
            type(row) is int
            and type(col) is int
            and 0 <= row < board["height"]
            and 0 <= col < board["width"]
        ):
            raise ValueError("Outside the observed board")
        visits = []
        for u in self.report["units"]:
            for p in u["path"]:
                if (p["row"], p["col"]) == (row, col):
                    visits.append(
                        dict(
                            **{k: u[k] for k in ("unit", "side", "uid", "ordinal")},
                            start=p["start"],
                            end=p["end"],
                        )
                    )
        return sorted(visits, key=itemgetter("start"))
