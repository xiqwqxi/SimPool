"""Validate same-frame deployment groups against synchronous Player receipts."""

from akmw.contracts.errors import AKMWError


def by_frame(actions):
    grouped = {}
    for action in actions:
        grouped.setdefault(action["at"], []).append(action)
    return grouped


def _check(ok):
    if not ok:
        raise AKMWError("TRACE_GAP", "Inconsistent same-frame operation evidence")


def check_requests(actions, rows, pid, last, *, won=False):
    """Verify a complete replay prefix without imposing the new format on old singles."""
    groups = {tick for tick, group in by_frame(actions).items() if len(group) > 1}
    submitted = [r for r in rows if r["kind"] == "submit"]
    effects = [r for r in rows if r["kind"] == "effect"]
    if (
        [r["action"] for r in submitted] != actions
        or len(effects) != len(actions)
        or any(
            r["action"]["at"] not in groups and r["receipt"]["queued"] is not True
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
    deployments = group[:-1] if group[-1]["kind"] == "skill" else group
    _check(all(a["kind"] == "deploy" for a in deployments))
    _check(len({a["target"] for a in deployments}) == len(deployments))
    if rejected is None:
        _check(len(steps) == len(group))
    else:
        _check(len(steps) < len(group) and group[len(steps)] == rejected)
    cards = set()
    for action, step in zip(group, steps):
        r = step["receipt"]
        _check(
            step["action"] == action
            and r.get("pid") == pid
            and r.get("cmd") == action["kind"]
            and r.get("queued") is False
            and r.get("immediate") is True
            and r.get("ok") is True
            and r.get("char_id") == action["target"]
            and type(r.get("applied_frame")) is int
            and r["applied_frame"] == tick
            and type(r.get("pending_ops")) is int
            and r["pending_ops"] == 0
        )
        deploy = action["kind"] == "deploy"
        uid = r.get("card_uid" if deploy else "instance_uid")
        _check(type(uid) is int and 0 <= uid < 2**32)
        if deploy:
            _check(
                uid not in cards
                and r.get("row") == action["row"]
                and r.get("col") == action["col"]
                and r.get("direction") == ("up", "right", "down", "left")[action["dir"]]
            )
            cards.add(uid)
        allowed = ("landed",) if deploy else ("skill_state", "sp_reset", "fire_stopped")
        _check(step["effect"] in allowed or (not won and step["effect"] is None))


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
        return matches[0] if len(matches) == 1 else None

    old, new = unit(before), unit(after)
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


def check_groups(actions, rows, pid, last, *, rejection=None, won=False):
    """Replay each ordered submit/effect pair from the previous state at the same tick."""
    groups = {
        tick: group
        for tick, group in by_frame(actions).items()
        if len(group) > 1 and (tick < last or (tick == last and rejection is not None))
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
        _check(
            before["pid"] == pid
            and not before["pending_ops"]
            and before["is_playing"] is True
            and before.get("paused") is True
        )
        steps = []
        for i, j in zip(submits[tick], effects[tick], strict=True):
            _check(start < i and j == i + 1 and (not steps or i == start + 1))
            submit, event = rows[i], rows[j]
            action, receipt = submit["action"], submit["receipt"]
            after = event.get("state")
            _check(
                event.get("action") == action
                and event["frame"] == tick
                and isinstance(after, dict)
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
            steps.append(dict(action=action, receipt=receipt, effect=event["effect"]))
            _check(event["effect"] == _observed(action, receipt, before, after))
            start, before = j, after
        check_steps(group, steps, pid, rejected=rejected, won=won)
        if rejected is None:
            _check(tick + 1 in samples and start < samples[tick + 1][0])
