"""Offline comparison of isolated Player samples with the two RecalRune controls."""

import argparse
import hashlib
import json
from pathlib import Path

from arkrogue.core.battle_wire import encode_battle_input

from .effects import ACTION_TIMING, witness


def focus_result(states, case):
    """Pair across sessions by a unique live target in a fixed observation window."""
    ref = case["reference"]
    if ref.get("last_hp") is None:
        return {}
    h11 = case["stage"] == "level_recalrune_02-04"
    target = "enemy_1270_nhstlk_2" if h11 else "enemy_1078_sotisc"
    t = 7607 if h11 else 7661

    def read(frame):
        return {
            u["instance_uid"]: u for u in states[frame]["enemies"] if u["id"] == target
        }

    live = [uid for uid, u in read(t - 1).items() if u["hp"] > 0]
    if len(live) != 1:
        raise ValueError(f"Expected one live {target} at {t - 1}, got {live}")
    uid = live[0]
    hp = read(t)[uid]["hp"]
    if not h11:
        for tick, enemy in [(6980, "enemy_1084_sotidm"), (7455, target)]:
            if not any(
                u["id"] == enemy and u["hp"] == 0 for u in states[tick]["enemies"]
            ):
                raise ValueError(f"Missing zero HP witness for {enemy} at {tick}")
    return dict(
        target=target,
        frame=t,
        before=read(t - 1)[uid]["hp"],
        hp=hp,
        local_goal=(hp == 0 if h11 else hp <= 3100),
    )


def recorded_effects(rows, states):
    """Replay held groups against each intermediate snapshot, not a shared final unit."""
    timing = rows[0].get("action_timing") if rows else None
    if timing not in (None, ACTION_TIMING):
        raise ValueError("Unknown action timing")
    effects = []
    previous = None
    for index, row in enumerate(rows):
        if row["kind"] != "submit":
            continue
        action, receipt = row["action"], row["receipt"]
        tick = action["at"]
        if not receipt.get("immediate"):
            if timing == ACTION_TIMING:
                raise ValueError("Queued command in a held-frame recording")
            effects.append(witness(action, receipt, states[tick], states[tick + 1]))
            previous = None
            continue
        before = previous if previous and previous["frame"] == tick else states[tick]
        event = rows[index + 1]
        if (
            event["kind"] != "effect"
            or event["action"] != action
            or event["at"] != tick
            or event["frame"] != tick
        ):
            raise ValueError("Missing ordered paused-frame evidence")
        previous = event["state"]
        observed = witness(action, receipt, before, previous)
        if event["effect"] != observed:
            raise ValueError("Paused-frame effect mismatch")
        effects.append(observed)
    return effects


def compare(directory, case):
    data = (directory / "events.jsonl").read_bytes()
    rows = [json.loads(s) for s in data.splitlines()]
    if rows[0]["kind"] != "opening" or rows[-1]["kind"] != "finish":
        raise ValueError(f"Incomplete run: {directory}")
    finish = rows[-1]
    opening = rows[0]["state"]
    archive = json.loads(Path(finish["record"]).read_bytes())
    ref = case["reference"]
    frozen = archive["input"]
    session = opening["session"]
    samples = [row["state"] for row in rows if row["kind"] == "sample"]
    states = {s["frame"]: s for s in samples}
    end = samples[-1]
    steps = [r["response"] for r in rows if r["kind"] == "step"]
    requested_frames = [r["target"] for r in rows if r["kind"] == "sample"]
    team = [
        (
            op["id"],
            op["skill_id"],
            op["skill_index"],
            op["skill_level"],
            (op["module"] or {}).get("id", ""),
            (op["module"] or {}).get("level", 0),
        )
        for op in frozen["operators"]
    ]
    expected_team = [
        (
            op["actor"],
            op["skill_id"],
            op["skill_index"],
            op["skill_level"],
            op["module"],
            op["module_level"],
        )
        for op in case["raw_slots"]
    ]
    due = [a for a in case["actions"] if a["at"] < end["frame"]]
    submitted = [row for row in rows if row["kind"] == "submit"]
    effects = recorded_effects(rows, states)
    focus = focus_result(states, case)
    observed = {
        u["id"]: u["max_hp"]
        for s in samples
        for u in s["characters"]
        if u["id"].startswith("char_")
    }
    checks = {
        "session": archive["session"] == session
        and archive["pid"] == opening["pid"]
        and all(
            s["pid"] == opening["pid"] and s["session"] == session for s in samples
        ),
        "input": hashlib.sha256(encode_battle_input(frozen)).hexdigest()
        == archive["snapshot_sha256"],
        "stage": opening["stage_id"] == case["stage"] == frozen["stage"]["id"]
        and frozen["stage"]["level_id"] == case["level"],
        "team": team == expected_team,
        "steps": [r["target_frame"] for r in steps] == requested_frames
        and [r["start_frame"] for r in steps]
        == [opening["frame"], *[s["frame"] for s in samples[:-1]]]
        and all(
            s["frame"] == f and s["paused"] and not s["pending_ops"]
            for s, f in zip(samples[:-1], requested_frames)
        )
        and end["frame"] <= requested_frames[-1],
        "runes": [p["id"] for p in frozen["rune_packages"]]
        == case["runes"]
        == rows[0]["runes"],
        "seed": opening["observed_seed"] == case["seed"] == frozen["roguelike"]["seed"],
        "opening": opening["life_point"] == ref["initial_life"]
        and opening["cost"] == ref["initial_dp"],
        "hp_max": observed == ref["operator_hp_max"],
        "cards": "initial_cards" not in ref
        or {c["char_id"]: c["cost"] for c in opening["hand"]} == ref["initial_cards"],
        "requests": rows[0]["actions"] == case["actions"]
        and [row["action"] for row in submitted] == due
        and len(due) == ref["matched"] == finish["submitted"],
        "effects": all(effects),
        "cost": all(
            (states[t]["cost"], states[t + 1]["cost"]) == (before, after)
            for t, before, after in ref.get("dp_changes", [])
        ),
        "outcome": end["life_point"] == 0
        and archive["outcome"] == finish["outcome"] == "lose"
        and ref["outcome"] == "defeat",
        "end_frame": end["frame"] == ref["end_frame"],
        "target_hp": not focus or abs(focus["hp"] - ref["last_hp"]) < 0.001,
    }
    return {
        "case": directory.name,
        "pid": archive["pid"],
        "session": session,
        "seed": opening["observed_seed"],
        "batch": opening["step_batch"],
        "events_sha256": hashlib.sha256(data).hexdigest(),
        "snapshot_sha256": archive["snapshot_sha256"],
        "checks": checks,
        "passed": all(checks.values()),
        "observed_actions": sum(map(bool, effects)),
        "requested": len(submitted),
        "missing": [a["action"]["at"] for a, e in zip(submitted, effects) if not e],
        "target": focus,
        "outcome": archive["outcome"],
        "end": end["frame"],
        "seconds": finish["seconds"],
        "drive_seconds": round(finish["drive_seconds"], 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--cases", type=Path, required=True)
    args = parser.parse_args()
    reports = []
    for directory in sorted(args.run.glob("[0-9][0-9]-*")):
        path = args.cases / (directory.name[3:] + ".json")
        reports.append(compare(directory, json.loads(path.read_bytes())))
    if not reports:
        raise ValueError("No trials")
    meta = args.run / "execution.json"
    if meta.exists():
        execution = json.loads(meta.read_bytes())
        if [r["case"] for r in reports] != [
            f"{i:02}-{name}" for i, name in enumerate(execution["plans"])
        ]:
            raise ValueError("Missing or unexpected plans")
        if any(
            r["pid"] != execution["pid"]
            or r["session"] != i + 1
            or r["batch"] != execution["batch"]
            for i, r in enumerate(reports)
        ):
            raise ValueError("Session identity mismatch")
    print(json.dumps(reports, indent=2))
    return int(not all(r["passed"] for r in reports))


if __name__ == "__main__":
    raise SystemExit(main())
