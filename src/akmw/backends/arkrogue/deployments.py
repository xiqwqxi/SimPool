"""Validate ordered same-frame operations against synchronous Player receipts."""

from akmw.contracts.errors import AKMWError

EFFECTS = {
    "deploy": {"landed"},
    "skill": {"skill_state", "sp_reset", "fire_stopped"},
    "retreat": {"removed", "base_disabled"},
}


def by_frame(actions):
    grouped = {}
    for action in actions:
        grouped.setdefault(action["at"], []).append(action)
    return grouped


def _check(ok):
    if not ok:
        raise AKMWError("TRACE_GAP", "Inconsistent same-frame operation evidence")


def held_actions(first, *others):
    """An unmarked archive queued singles. Receipts cannot change this contract."""
    declared = "action_timing" in first
    for item in (first, *others):
        _check(("action_timing" in item) == declared)
        _check(not declared or item["action_timing"] == "held")
    return declared


def held_ticks(actions, opening):
    held = held_actions(opening)
    return {tick for tick, group in by_frame(actions).items() if held or len(group) > 1}


def check_requests(actions, rows, pid, last, *, won=False):
    """Verify a complete replay prefix with the timing declared at startup."""
    groups = held_ticks(actions, rows[0])
    submitted = [r for r in rows if r["kind"] == "submit"]
    effects = [r for r in rows if r["kind"] == "effect"]
    if (
        [r["action"] for r in submitted] != actions
        or len(effects) != len(actions)
        or any(
            r["action"]["at"] not in groups
            and (r["receipt"]["queued"] is not True or r["receipt"].get("immediate"))
            for r in submitted
        )
        or [(e["at"], e["frame"]) for e in effects]
        != [(a["at"], a["at"] if a["at"] in groups else a["at"] + 1) for a in actions]
    ):
        raise AKMWError("TRACE_GAP", "Missing request or post-action witness")
    if groups:
        check_groups(actions, rows, pid, last, won=won)
    return effects


def check_steps(group, steps, pid, *, rejected=None, won=False):
    """Validate the small retained receipt, including a partially rejected group."""
    tick = group[0]["at"]
    _check(all(a["at"] == tick and a["kind"] in EFFECTS for a in group))
    if rejected is None:
        _check(len(steps) == len(group))
    else:
        _check(len(steps) < len(group) and group[len(steps)] == rejected)
    for action, step in zip(group, steps):
        r = step["receipt"]
        kind = action["kind"]
        _check(
            step["action"] == action
            and r.get("pid") == pid
            and r.get("cmd") == ("withdraw" if kind == "retreat" else kind)
            and r.get("queued") is False
            and r.get("immediate") is True
            and r.get("ok") is True
            and r.get("char_id") == action["target"]
            and type(r.get("applied_frame")) is int
            and r["applied_frame"] == tick
            and type(r.get("pending_ops")) is int
            and r["pending_ops"] == 0
        )
        deploy = kind == "deploy"
        uid = r.get("card_uid" if deploy else "instance_uid")
        _check(type(uid) is int and 0 <= uid < 2**32)
        if deploy:
            _check(
                r.get("row") == action["row"]
                and r.get("col") == action["col"]
                and r.get("direction") == ("up", "right", "down", "left")[action["dir"]]
            )
        elif "instance_uid" in action:
            _check(uid == action["instance_uid"])
        _check(step["effect"] in EFFECTS[kind] or (not won and step["effect"] is None))
        if step["effect"] == "base_disabled":
            _check(action["target"] == "token_10066_closur_ourbase")


def _observed(action, receipt, before, after):
    target = action["target"]
    if action["kind"] == "deploy":
        previous = {u["instance_uid"] for u in before["characters"]}
        landed = [
            u
            for u in after["characters"]
            if u["id"] == target
            and u["instance_uid"] not in previous
            and u["card_uid"] == receipt["card_uid"]
            and u["grid_pos"] == {"row": action["row"], "col": action["col"]}
            and u["direction"] == receipt["direction"]
        ]
        return "landed" if len(landed) == 1 else None

    def unit(state):
        matches = [
            u
            for u in state["characters"]
            if u["id"] == target and u["instance_uid"] == receipt["instance_uid"]
        ]
        _check(len(matches) <= 1)
        return matches[0] if matches else None

    old, new = unit(before), unit(after)
    if action["kind"] == "retreat":
        if old is not None and new is None:
            return "removed"
        if (
            target == "token_10066_closur_ourbase"
            and old is not None
            and new is not None
            and old["withdrawable"]
            and not new["withdrawable"]
            and old["hp"] > 1
            and new["hp"] == 1
        ):
            return "base_disabled"
        return None
    if old is None or new is None:
        return None
    _check(not action.get("skill") or action["skill"] == old.get("skill_id"))
    if old["in_skill"] != new["in_skill"]:
        return "skill_state"
    if new["sp"] == 0 and old["sp"] > 0:
        return "sp_reset"
    if (
        target == "char_4247_oxi"
        and old["skill_ready"]
        and not new["skill_ready"]
        and old["sp"] == new["sp"] == 0
    ):
        return "fire_stopped"
    return None


def check_chain(group, steps, pid, before, *, rejected=None, won=False):
    """Require each effect to follow from the previous state, even for repeated targets."""
    check_steps(group, steps, pid, rejected=rejected, won=won)
    tick = group[0]["at"]
    _check(
        isinstance(before, dict)
        and before["pid"] == pid
        and before["frame"] == tick
        and not before["pending_ops"]
        and before["is_playing"] is True
        and before.get("paused") is True
    )
    for step in steps:
        after = step.get("state")
        _check(
            isinstance(after, dict)
            and after.get("frame") == tick
            and all(
                before[k] == after.get(k)
                for k in ("pid", "session", "stage_id", "observed_seed", "step_batch")
            )
            and after.get("pending_ops") == 0
            and after.get("paused") is True
            and after.get("is_playing") is True
            and after.get("state") == "Running"
            and after.get("stepping") is False
            and after.get("diagnostics_enabled") is False
        )
        _check(step["effect"] == _observed(step["action"], step["receipt"], before, after))
        before = after


def check_groups(actions, rows, pid, last, *, rejection=None, won=False):
    """Replay each ordered submit/effect pair from the previous state at the same tick."""
    held = held_actions(rows[0])
    groups = {
        tick: group
        for tick, group in by_frame(actions).items()
        if (held or len(group) > 1) and (tick < last or (tick == last and rejection is not None))
    }
    if not groups:
        return
    samples = {}
    submits = {tick: [] for tick in groups}
    effects = {tick: [] for tick in groups}
    for i, row in enumerate(rows):
        kind = row["kind"]
        if kind == "sample":
            state = row["state"]
            samples[state["frame"]] = (i, state)
        elif kind == "submit" and (tick := row["action"]["at"]) in groups:
            submits[tick].append(i)
        elif kind == "effect" and row["at"] in groups:
            effects[row["at"]].append(i)
    for tick, group in groups.items():
        rejected = rejection if tick == last else None
        _check(tick in samples and len(submits[tick]) == len(effects[tick]))
        start, before = samples[tick]
        steps = []
        for i, j in zip(submits[tick], effects[tick], strict=True):
            _check(start < i and j == i + 1 and (not steps or i == start + 1))
            submit, event = rows[i], rows[j]
            _check(event.get("action") == submit["action"] and event["frame"] == tick)
            steps.append(dict(event, receipt=submit["receipt"]))
            start = j
        check_chain(group, steps, pid, before, rejected=rejected, won=won)
        if rejected is None:
            _check(tick + 1 in samples and start < samples[tick + 1][0])
