"""Run one fresh screening battle inside the resident experiment Player."""

import hashlib
import json
import os
import time

from arkrogue.core.battle_wire import encode_battle_input
from arkrogue.player.dev_control import DevCommandError
from arkrogue.player.session_client import BattleSessionClient

from .effects import action_groups, observe_immediate, witness
from .replay import submit, wait_ready
from .standard import verify_standard


# Only a confirmed *negative* reply can be isolated in the same session.
# A transport failure leaves the operation's disposition unknown.
REJECTIONS = frozenset(
    {
        "ambiguous_card",
        "ambiguous_unit",
        "card_not_found",
        "card_not_ready",
        "insufficient_cost",
        "invalid_tile",
        "not_withdrawable",
        "operation_rejected",
        "skill_not_ready",
        "skill_unavailable",
        "tile_not_buildable",
        "unit_not_found",
    }
)


def attempt(client, action, state, *, immediate=False):
    if action.get("skill") and [
        unit["skill_id"]
        for unit in state["characters"]
        if unit["id"] == action["target"]
    ] != [action["skill"]]:
        return None, {"code": "equipped_skill_or_target_mismatch"}
    try:
        if "instance_uid" in action:
            uid = action["instance_uid"]
            if action["kind"] != "retreat" or not any(
                unit["instance_uid"] == uid and unit["id"] == action["target"]
                for unit in state["characters"]
            ):
                return None, {"code": "unit_not_found"}
            receipt = client.withdraw(uid)
            if receipt.get("instance_uid") != uid:
                raise RuntimeError("Withdrawal instance mismatch")
        else:
            receipt = submit(client, action, immediate=immediate)
    except DevCommandError as exc:
        response = exc.response
        if (
            exc.code not in REJECTIONS
            or not response
            or response.get("ok") is not False
            or response.get("pid") != state["pid"]
            or response.get("cmd")
            != {"retreat": "withdraw"}.get(action["kind"], action["kind"])
        ):
            raise
        return None, {"code": exc.code, "message": exc.message}
    expected_queued = not immediate
    if receipt.get("queued") is not expected_queued or receipt["pid"] != state["pid"]:
        raise RuntimeError("Uncertain operation receipt")
    return receipt, None


def check_state(state, pid, session, plan, batch):
    if (
        state["pid"],
        state["session"],
        state["stage_id"],
        state["observed_seed"],
        state["step_batch"],
    ) != (pid, session, plan["stage"], plan["seed"], batch) or state[
        "diagnostics_enabled"
    ]:
        raise RuntimeError("Screen observation does not match the request")
    if state["is_playing"] and (
        state["state"] != "Running"
        or not state["paused"]
        or state["stepping"]
        or state["pending_ops"]
    ):
        raise RuntimeError("Unstable screening boundary")


def drive(
    client, state, task, batch, log, decide, *, reply_state=False, selective=False
):
    """Observe each held action immediately and each queued action on the next frame."""
    plan = task["plan"]
    horizon = task["horizon"]
    actions = action_groups(plan["actions"])
    decisions = set(task["decide_at"])
    gates = task["stop_when"]
    guards = {}
    for rule in gates:
        if rule["on"] == "enemy_exit":
            guards["until_exit"] = True
        elif rule["on"] == "unit_left":
            guards["until_left"] = rule["target"]
        elif rule["on"] == "frame":
            decisions.add(rule["at"])
        else:
            raise ValueError("Unknown screening condition")
    ticks = {
        horizon,
        *plan["checkpoints"],
        *decisions,
        *actions,
        *range(18000, horizon, 18000),
    }
    if reply_state:
        guards["reply_state"] = True
    # Only unrequested probes following an empty callback may be elided.
    # Explicit clocks, script witnesses and the step-size cap always win.
    ticks.update(t + 1 for t in actions)
    probes = {t + 1 for t in task["decide_at"]} - ticks
    ticks.update(probes)
    pid, session = state["pid"], state["session"]
    if min(ticks) < state["frame"]:
        return state, {"kind": "missed_opening", "requested": min(ticks)}
    pending = stop = None
    for tick in sorted(t for t in ticks if t <= horizon):
        if selective and tick in probes and pending is None:
            continue
        if tick > state["frame"]:
            reply = client.step(
                frames=tick - state["frame"], timeout=180, poll_interval=0.01, **guards
            )
            previous_frame = state["frame"]
            state = reply.pop("state")
            if (reply["target_frame"], reply["start_frame"]) != (tick, previous_frame):
                raise RuntimeError("Screen step target mismatch")
            check_state(state, pid, session, plan, batch)
            if not previous_frame <= state["frame"] <= tick:
                raise RuntimeError("Player crossed a screening boundary")
        log("sample", target=tick, state=state)
        if pending:
            action, receipt, previous = pending
            if state["frame"] != action["at"] + 1:
                raise RuntimeError("Missing frame after operation")
            log(
                "effect",
                at=action["at"],
                frame=state["frame"],
                effect=witness(action, receipt, previous, state),
            )
            pending = None
        if not state["is_playing"]:
            break
        if state.get("screen_hit"):
            stop = {"kind": state["screen_hit"], "at": state["frame"]}
            if stop["kind"] == "unit_left":
                stop["target"] = guards["until_left"]
            break
        if state["frame"] != tick:
            raise RuntimeError("Early pause without a native screening event")
        group = actions.get(tick, ())
        if tick in decisions:
            decision = decide(state)
            log("decision", at=tick, decision=decision)
            if "stop" in decision:
                stop = {"at": tick, **decision["stop"]}
                break
            if "action" in decision:
                if group or tick not in task["decide_at"]:
                    raise RuntimeError("Conflicting decision")
                group = (decision["action"],)
        if tick == horizon:
            stop = {"kind": "horizon", "at": tick}
            break
        immediate = len(group) > 1
        for action in group:
            receipt, error = attempt(client, action, state, immediate=immediate)
            if error:
                stop = {"kind": "rejected", "at": tick, "action": action, **error}
                log("rejected", action=action, error=error)
                return state, stop
            log("submit", action=action, receipt=receipt)
            if immediate:
                state = observe_immediate(client, action, receipt, state, log)
                check_state(state, pid, session, plan, batch)
            else:
                pending = action, receipt, state
    return state, stop


def start_screen(app, host, resources, version, frozen, caches):
    """Reuse a live resource receipt only when the full selection stays identical."""
    request = {"kind": "frozen", "value": frozen}
    checked = app._frozen(request)
    raw = encode_battle_input(checked)
    # Cache only hashes. The host owns live receipts and rechecks them on every use.
    shape = dict(checked, roguelike={**checked["roguelike"], "seed": None})
    del shape["config_sha256"]
    key = hashlib.sha256(encode_battle_input(shape)).digest()
    current = hashlib.sha256(raw).hexdigest()
    bindings = caches["bindings"]
    # Matching resource receipts are checked by both find_ready and start.
    # Never consume a caller's pending preload or change seed-variant evidence.
    if (
        key in bindings
        and checked["roguelike"]["topic_id"] == "rogue_6"
        and current not in (caches.get("preloaded") or {})
        and (current != bindings[key] or os.environ.get("ARKROGUE_SCREEN_FAST") == "1")
    ):
        ready = host.find_ready(bindings[key])
        if ready is not None:
            variant = current != bindings[key]
            receipt = host.start(
                ready["prepared"], screen_input=raw if variant else None
            )
            return receipt["session"], variant
    session = app._start(
        host,
        resources,
        version,
        request,
        "rogue_6",
        **{k: v for k, v in caches.items() if k != "bindings"},
    )["session"]
    if key not in bindings and len(bindings) >= 16:
        bindings.pop(next(iter(bindings)))
    bindings[key] = current
    return session, False


def run_screen(
    app,
    host,
    resources,
    version,
    task,
    frozen,
    caches,
    batch,
    directory,
    decide,
    *,
    reply_state=False,
    selective=False,
):
    started = time.monotonic()
    plan = task["plan"]
    with (directory / "events.jsonl").open("x", encoding="utf-8") as stream:

        def log(kind, **data):
            event = dict(
                kind=kind, seconds=round(time.monotonic() - started, 5), **data
            )
            print(
                json.dumps(event, ensure_ascii=False, allow_nan=False),
                file=stream,
                flush=True,
            )

        session, variant = start_screen(app, host, resources, version, frozen, caches)
        pid = host.snapshot()["pid"]
        client = BattleSessionClient(pid)
        opening = wait_ready(host, client, session, opening=True)
        check_state(opening, pid, session, plan, batch)
        if os.environ.get("ARKROGUE_SCREEN_FAST") == "1" and opening["frame"] != 0:
            raise RuntimeError("First simulation frame was not held")
        if not opening["is_playing"] or (
            "standard" not in frozen["stage"]
            and opening["life_point"] != frozen["roguelike"]["hp"]
        ):
            raise RuntimeError("Invalid screening opening")
        log("opening", state=opening, seed_variant=variant)
        drive_start = time.monotonic()
        state, stop = drive(
            client,
            opening,
            task,
            batch,
            log,
            decide,
            reply_state=reply_state,
            selective=selective,
        )
        elapsed = time.monotonic() - drive_start
        if not state["is_playing"] and state["state"] == "Running":
            deadline = time.monotonic() + 5
            while host.refresh()["state_name"] != "Finished":
                if time.monotonic() > deadline:
                    raise TimeoutError("No native result")
                time.sleep(0.02)
        if stop:
            # In particular, never reuse a slot after an uncertain command.
            confirmed = client.state()
            check_state(confirmed, pid, session, plan, batch)
            if not confirmed["is_playing"] or confirmed["frame"] != state["frame"]:
                raise RuntimeError("Screen pause was not held")
        host.control("end")
        record = wait_ready(host, client, session, opening=False)
        if record.resolve(strict=True).parent != (app.state / "records").resolve():
            raise RuntimeError("Invalid screen record location")
        result = json.loads(record.read_bytes())
        wire = encode_battle_input(json.loads(json.dumps(frozen, sort_keys=True)))
        if (
            result["snapshot_sha256"] != hashlib.sha256(wire).hexdigest()
            or (result["pid"], result["session"], result["input"])
            != (pid, session, frozen)
            or "scout" in result
            or (
                result["outcome"] not in ("win", "lose")
                if stop is None
                else result["outcome"] != "user_ended"
            )
        ):
            raise RuntimeError("Screen archive mismatch")
        if "standard" in frozen["stage"]:
            verify_standard(frozen["stage"], result.get("standard"))
        log(
            "finish",
            record=record.name,
            stop=stop,
            frame=state["frame"],
            outcome=result["outcome"],
            drive_seconds=round(elapsed, 5),
        )
    return record
