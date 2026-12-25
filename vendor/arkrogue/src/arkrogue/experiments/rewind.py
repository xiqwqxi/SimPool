"""Experimental same-session rollback. Run only inside a disposable Player."""

import time

from .checkpoint import digest, state_digest
from .effects import action_groups, witness


def branches(cases, at, through):
    if not cases or not 0 < at < through <= at + 18000:
        raise ValueError("Expected a bounded forward window")
    prefix = None
    arms = []
    for case in cases:
        if "resume" in case or "save_at" in case:
            raise ValueError("Cannot combine replay and live checkpoints")
        groups = action_groups(case["actions"])
        if any(at <= t < through and len(group) > 1 for t, group in groups.items()):
            raise ValueError("Same-frame deployments must precede the rewind window")
        common = {k: case[k] for k in ("seed", "stage", "runes", "operators")}
        if "crisis" in case:
            common["crisis"] = case["crisis"]
        common["actions"] = [a for a in case["actions"] if a["at"] < at]
        if prefix is not None and common != prefix:
            raise ValueError("Different branch prefixes")
        prefix = common
        arms.append([a for a in case["actions"] if at <= a["at"] < through])
    # Revisit the first condition after all interventions as a drift check.
    return dict(at=at, through=through, arms=[*arms, arms[0]])


def boundary(state, tick, opening):
    if not (
        state["frame"] == tick
        and state["paused"]
        and state["is_playing"]
        and not state["stepping"]
        and state["state"] == "Running"
        and not state["pending_ops"]
        and all(
            state[k] == opening[k]
            for k in ("pid", "session", "stage_id", "observed_seed")
        )
    ):
        raise RuntimeError("Managed experiment stopped outside a live paused boundary")


def probe(client, original, spec, log, submit):
    at, through = spec["at"], spec["through"]
    boundary(original, at, original)

    def command(name):
        started = time.perf_counter()
        result = client.battle._request({"cmd": "lab_" + name})
        result["roundtrip_ms"] = round((time.perf_counter() - started) * 1000, 3)
        if (
            result.get("ok") is not True
            or result["cmd"] != "lab_" + name
            or result["pid"] != original["pid"]
        ):
            raise RuntimeError("Unexpected managed frame receipt")
        return result

    baseline = state_digest(original)

    def roster(state):
        return {
            (group, u["id"], u["instance_uid"])
            for group in ("enemies", "characters")
            for u in state[group]
        }

    def identity(state):
        return digest({k: state[k] for k in ("hand", "characters", "enemies")})

    log("lab_save", at=at, receipt=command("save"), state_sha256=baseline)
    for i, actions in enumerate(spec["arms"]):
        state = original
        if i:
            receipt = command("restore")
            state = client.state()
            log(
                "lab_restore",
                arm=i,
                receipt=receipt,
                state=state,
                state_sha256=state_digest(state),
            )
            boundary(state, at, original)
            if state_digest(state) != baseline or identity(state) != identity(original):
                raise RuntimeError("Managed checkpoint mismatch before branch")
        start = time.monotonic()
        log("lab_arm", arm=i, actions=actions)
        for action in actions:
            tick = action["at"]
            if state["frame"] < tick:
                state = client.step(
                    frames=tick - state["frame"], timeout=180, poll_interval=0.01
                )["state"]
            boundary(state, tick, original)
            if action.get("skill") and [
                u.get("skill_id")
                for u in state["characters"]
                if u["id"] == action["target"]
            ] != [action["skill"]]:
                raise ValueError("Equipped skill mismatch")
            receipt = submit(client, action)
            if not receipt.get("queued"):
                raise RuntimeError("Branch command not queued")
            after = client.step(frames=1, timeout=180, poll_interval=0.01)["state"]
            boundary(after, tick + 1, original)
            effect = witness(action, receipt, state, after)
            log("lab_effect", arm=i, action=action, receipt=receipt, effect=effect)
            if not effect:
                raise RuntimeError("Unconfirmed branch action")
            state = after
        if state["frame"] < through:
            state = client.step(
                frames=through - state["frame"], timeout=180, poll_interval=0.01
            )["state"]
        boundary(state, through, original)
        log(
            "lab_result",
            arm=i,
            state=state,
            state_sha256=state_digest(state),
            seconds_in_arm=time.monotonic() - start,
        )
        if roster(state) != roster(original):
            raise RuntimeError(
                "Active unit left the saved generation or a new one appeared"
            )
    log("lab_release", receipt=command("release"))
