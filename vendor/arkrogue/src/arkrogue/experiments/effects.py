"""Evidence for queued and paused Player operations."""

DIRECTIONS = ("up", "right", "down", "left")


def action_groups(actions):
    """Keep the submitted order. A held-frame group starts with deployment."""
    groups = {}
    last = -1
    for action in actions:
        tick = action["at"]
        if type(tick) is not int or tick < 0 or tick < last:
            raise ValueError("Actions need nondecreasing frame numbers")
        group = groups.setdefault(tick, [])
        if group and (
            group[-1]["kind"] != "deploy"
            or action["kind"] not in ("deploy", "skill")
            or (
                action["kind"] == "deploy"
                and any(a["target"] == action["target"] for a in group)
            )
        ):
            raise ValueError(
                "Same-frame actions require distinct deployments and an optional final skill"
            )
        group.append(action)
        last = tick
    return groups


def observe_immediate(client, action, receipt, before, log):
    """Observe this action before submitting the next, without advancing time."""
    tick = action["at"]
    if (
        receipt.get("immediate") is not True
        or receipt.get("queued") is not False
        or receipt.get("applied_frame") != tick
        or receipt.get("pending_ops") != 0
        or receipt.get("pid") != before["pid"]
        or receipt.get("char_id") != action["target"]
        or receipt.get("cmd") != action["kind"]
    ):
        raise RuntimeError("Unconfirmed immediate operation")
    after = client.state()
    if (
        after["frame"] != tick
        or before["frame"] != tick
        or not after["is_playing"]
        or after["state"] != "Running"
        or not after["paused"]
        or after["stepping"]
        or after["pending_ops"]
        or any(
            after[k] != before[k]
            for k in ("session", "pid", "stage_id", "observed_seed", "step_batch")
        )
    ):
        raise RuntimeError("Immediate operation left the held battle frame")
    log(
        "effect",
        action=action,
        at=tick,
        frame=tick,
        state=after,
        effect=witness(action, receipt, before, after),
    )
    return after


def witness(action, receipt, before, after):
    """Name a visible effect. An accepted command alone has no effect evidence."""
    target = action["target"]
    immediate = receipt.get("immediate") is True
    if immediate and (
        receipt.get("applied_frame") != action["at"]
        or receipt.get("pending_ops") != 0
        or action["kind"] not in ("deploy", "skill")
    ):
        return None
    expected_queued = not immediate
    if (
        receipt.get("queued") is not expected_queued
        or receipt.get("char_id") != target
        or before["frame"] != action["at"]
        or after["frame"] != action["at"] + (0 if immediate else 1)
        or after["pending_ops"]
        or before["session"] != after["session"]
    ):
        return None

    def units(state):
        return {u["instance_uid"]: u for u in state["characters"] if u["id"] == target}

    prev = units(before)
    curr = units(after)
    if action["kind"] == "deploy":
        prior_ids = {unit["instance_uid"] for unit in before["characters"]}
        for uid, unit in curr.items():
            if (
                uid not in prior_ids
                and unit["card_uid"] == receipt["card_uid"]
                and unit["grid_pos"] == {"row": action["row"], "col": action["col"]}
                and unit["direction"] == DIRECTIONS[action["dir"]]
            ):
                return "landed"
        return None
    uid = receipt["instance_uid"]
    if uid not in prev:
        return None
    if action["kind"] == "retreat":
        if uid not in curr:
            return "removed"
        if (
            target == "token_10066_closur_ourbase"
            and prev[uid]["withdrawable"]
            and not curr[uid]["withdrawable"]
            and prev[uid]["hp"] > 1
            and curr[uid]["hp"] == 1
        ):
            return "base_disabled"
    elif action["kind"] == "skill" and uid in curr:
        b, c = prev[uid], curr[uid]
        if c["in_skill"] != b["in_skill"]:
            return "skill_state"
        if c["sp"] == 0 and b["sp"] > 0:
            return "sp_reset"
        if (
            target == "char_4247_oxi"
            and b["skill_ready"]
            and not c["skill_ready"]
            and b["sp"] == c["sp"] == 0
        ):
            return "fire_stopped"
    return None
