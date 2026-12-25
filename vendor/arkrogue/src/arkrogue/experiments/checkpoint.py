"""Portable replay checkpoints at the paused pre-request boundary."""

import hashlib
import json

from .effects import ACTION_TIMING


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def state_digest(state):
    # Runtime UIDs and presentation state can vary between Player processes.
    observed = {
        k: state[k]
        for k in (
            "stage_id",
            "frame",
            "observed_seed",
            "cost",
            "max_cost",
            "cost_timer_progress",
            "life_point",
            "temp_life_point",
            "remaining_character_cnt",
            "remaining_enemies",
            "character_limit",
            "pending_ops",
        )
    }
    for group in ("characters", "enemies", "hand"):
        units = [
            {
                k: v
                for k, v in row.items()
                if k not in ("unique_id", "instance_uid", "card_uid")
            }
            for row in state[group]
        ]
        observed[group] = sorted(units, key=digest)
    return digest(observed)


def checkpoint(case, frozen, identity, state):
    at = state["frame"]
    if (
        not (state["paused"] and state["is_playing"] and state["state"] == "Running")
        or state["pending_ops"]
    ):
        raise ValueError("Replay checkpoint needs a stable live frame")
    prefix = {k: case[k] for k in ("stage", "runes", "seed", "operators")}
    if "crisis" in case:
        prefix["crisis"] = case["crisis"]
    prefix["actions"] = [a for a in case["actions"] if a["at"] < at]
    return {
        "schema": "arkrogue-replay-checkpoint-v1",
        "action_timing": ACTION_TIMING,
        "before": at,
        "prefix": prefix,
        "runtime": identity,
        "input_sha256": digest(frozen),
        "state_sha256": state_digest(state),
    }


def verify_checkpoint(expected, actual):
    if expected != actual:
        raise RuntimeError("Replay checkpoint mismatch before suffix")
