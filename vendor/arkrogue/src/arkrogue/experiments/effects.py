"""Adjacent-frame evidence for Player requests."""

DIRECTIONS = ("up", "right", "down", "left")


def witness(action, receipt, before, after):
    """Name a visible effect. An accepted command alone has no effect evidence."""
    target = action["target"]
    if (
        not receipt.get("queued")
        or receipt.get("char_id") != target
        or before["frame"] != action["at"]
        or after["frame"] != action["at"] + 1
        or after["pending_ops"]
        or before["session"] != after["session"]
    ):
        return None

    def units(state):
        return {u["instance_uid"]: u for u in state["characters"] if u["id"] == target}

    prev = units(before)
    curr = units(after)
    if action["kind"] == "deploy":
        for uid, unit in curr.items():
            if (
                uid not in prev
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
