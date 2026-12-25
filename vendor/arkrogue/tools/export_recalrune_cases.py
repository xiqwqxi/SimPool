"""Rebuild paired RecalRune playback inputs from local observations, offline.

Use --check to verify a previous export byte for byte without rewriting.
The cases use native request frames. An action at N goes before update N+1.
"""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from arkrogue.experiments.recalrune import _packages


DEFAULTS = dict(phase=2, level=90, potential=6, trust=100)
KINDS = {"deploy": 3, "skill": 2, "retreat": 1}
SCALE = 1 << 32


def check(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def operator(slot):
    """Native slots number skills from zero. Configuration numbers them from one."""
    level = slot["skill_level"]
    check(1 <= level <= 10 and slot["skill_index"] >= 0, "invalid skill")
    module = slot["module"]
    check(bool(module) == (slot["module_level"] > 0), "module without matching level")
    return dict(
        id=slot["actor"],
        template_id=slot["template"] or None,
        **DEFAULTS,
        skill_index=slot["skill_index"] + 1,
        skill_level=min(7, level),
        mastery=max(0, level - 7),
        module=dict(id=module, level=slot["module_level"]) if module else None,
    )


def confirmed(at, action, accepted, after, receipt, seq):
    check(
        accepted is True
        and after == at + 1
        and receipt["result"] == 1
        and receipt["kind"] == KINDS[action["kind"]]
        and receipt["seq"] == seq
        and receipt["target"] == action["target"]
        and receipt["skill"] == action.get("skill", ""),
        f"bad receipt at {at}",
    )
    return dict(at=at, **action)


def max_hp(units, slots):
    observed = {}
    actors = {s["actor"] for s in slots}
    for u in units:
        if u and u["id"] in actors:
            check(
                observed.setdefault(u["id"], u["hpMax"]) == u["hpMax"], "HP cap changed"
            )
    check(set(observed) == actors, "missing operator HP cap")
    return observed


def assemble(runs, stage, start, state, actions, result, facts, marks, sources):
    slots = start["slots"]
    check(
        start["ok"]
        and start["state"] == "entered"
        and start["stage_id"] == stage
        and start["score"] == 25
        and len(set(start["runes"])) == len(start["runes"])
        and [r["slot"] for r in slots] == list(range(len(slots))),
        "stage/slot mismatch",
    )
    check(
        state["valid"]
        and state["frame"] == 0
        and result["finished"]
        and result["gameResult"] == 2
        and result["life"] == 0,
        "incomplete run",
    )
    times = [a["at"] for a in actions]
    check(
        times
        and times == sorted(set(times))
        and all(type(t) is int and t >= 0 for t in times),
        "expected one action per request frame, in order",
    )
    end = result["endFrame"]
    due = sum(t < end for t in times)
    check(due == facts["matched"], "unconfirmed due action")
    witness_frames = (
        {7457, 7458, 7660, 7661}
        if stage == "level_recalrune_01-01"
        else {7357, 7370, 7443, 7455, 7585, 7606, 7607, 7608}
    )
    marks = sorted(
        t
        for t in {*marks, *times, *witness_frames, *(t + 1 for t in times)}
        if 0 < t <= end
    )
    return dict(
        stage=stage,
        level=start["level_id"],
        score=start["score"],
        runes=start["runes"],
        seed=state["seed"],
        operators=[operator(s) for s in slots],
        raw_slots=slots,
        assumed_operator_fields=DEFAULTS,
        actions=actions,
        checkpoints=marks,
        reference=dict(
            basis="archived_native",
            clock="request_after_N_before_N_plus_1",
            initial_dp=state["dp"],
            initial_life=state["life"],
            battle=state["battle"],
            end_frame=end,
            outcome="defeat",
            result=result,
            due=due,
            **facts,
            sha256={p.relative_to(runs).as_posix(): digest(p) for p in sources},
        ),
    )


def matrix(runs, *, control=False, fresh=False):
    base = runs / "native-l3"
    label = "matrix-col1-" + ("control" if control else "t6881")
    plan = base / (label + ".json")
    folder = runs / "native-l3-next/fresh01" if fresh else base / ("fixed-" + label)
    files = [
        folder / (name + ".json")
        for name in ("start", "initial", "actions", "last-snapshot")
    ]
    start, initial, rows, last = map(read, files)
    state, result = initial["state"], last["result"]
    check(
        initial["battle"] == state["battle"] == last["battle"], "mixed Matrix sessions"
    )
    actions = []
    for i, r in enumerate(rows):
        submit = r["submit"]
        check(submit["seq"] == initial["receipt"]["seq"] + i, "non-contiguous receipt")
        actions.append(
            confirmed(
                submit["frame"],
                r["action"],
                submit["accepted"],
                r["after_frame"],
                r["receipt"],
                submit["seq"] + 1,
            )
        )
    expected = [
        {k: v for k, v in op.items() if k not in ("until", "allow_debt")}
        for op in read(plan)
    ]
    check(
        actions == [a for a in expected if a["at"] < result["endFrame"]],
        "Matrix plan mismatch",
    )
    check(
        len(expected) == 37
        and expected[-1]
        == dict(
            kind="deploy",
            target="trap_012_mine",
            dir=1,
            at=6970 if control else 6880,
            row=4 if control else 1,
            col=3 if control else 2,
        ),
        "unexpected last mine request",
    )
    files.append(plan)
    files.append(folder / "samples.jsonl")
    with (folder / "samples.jsonl").open(encoding="utf-8") as stream:
        hp_caps = max_hp(
            (u for s in map(json.loads, stream) for u in s["units"]), start["slots"]
        )
    facts = dict(
        matched=len(actions),
        seed_source="natural" if fresh else "fixed",
        operator_hp_max=hp_caps,
        initial_cards={c["id"]: c["cost"] for c in initial["cards"]},
        dp_changes=[
            [a["at"], r["dp_before"], r["dp_after"]] for a, r in zip(actions, rows)
        ],
    )
    if fresh:
        frozen = folder / "frozen.json"
        report = folder.parent / "verified.json"
        files.extend((frozen, report))
        (record,) = [r for r in read(report)["rows"] if r["battle"] == state["battle"]]
        check(
            read(frozen)["plan_sha"] == record["binding"]["plan_sha"] == digest(plan)
            and record["seed"] == state["seed"]
            and record["end"] == result["endFrame"]
            and record["receipts"]["matched"] == len(actions),
            "bad natural prefix",
        )
        facts.update(
            leaks=record["actual"]["leaks"], unreached=len(expected) - len(actions)
        )
        # Keep the predeclared plan, including its unobserved suffix, for a true seed contrast.
        actions = expected
    else:
        report = base / (folder.name + "-report.json")
        files.extend((report, folder / "hp.jsonl"))
        r = read(report)
        check(
            r["valid_trial"]
            and r["battle"] == state["battle"]
            and r["seed"] == state["seed"]
            and result == r["terminal"]["result"]
            and r["actions"]["matched"] == len(actions),
            "unverified Matrix report",
        )
        targets = [dict(id=t["resource"], **t["actual"]) for t in r["targets"].values()]
        target = r["targets"]["w1-f2-a1-n2"]["actual"]
        hit = r["last_hit"]["actual"]
        with (folder / "hp.jsonl").open(encoding="utf-8") as stream:
            writes = [
                e
                for e in map(json.loads, stream)
                if e["kind"] == 3 and e["targetUid"] == target["uid"]
            ]
        check(writes, "missing Matrix HP writes")
        w = writes[-1]
        check(
            w["battle"] == state["battle"]
            and w["frame"] == hit["frame"]
            and w["sourceId"] == hit["source"]
            and int(w["hpAfterRaw"]) == hit["hp_raw"],
            "unverified Matrix hit",
        )
        facts.update(
            targets=targets,
            target_uid=target["uid"],
            last_hit=hit,
            last_hp_raw=hit["hp_raw"],
            last_hp=hit["hp_raw"] / SCALE,
        )
    return assemble(
        runs,
        "level_recalrune_01-01",
        start,
        state,
        actions,
        result,
        facts,
        [2090, 2631, 2689, 5993, 6980, 7257, 7455, 7458, 7661, 7729],
        files,
    )


def h11(runs, tick, *, repeat=False):
    folder = runs / "native-l3" / (f"mo{tick}" + ("-repeat" if repeat else ""))
    files = [folder / f for f in ("start.json", "plan.json", "capture.json.gz")]
    entry, plan, cap = map(read, files)
    start, state = cap["start"], cap["initial"]
    check(
        entry["initial"] == state
        and entry["start"] == start
        and state["seed"] == plan["seed"]
        and sorted(start["runes"]) == sorted(plan["runes"]),
        "H11 binding mismatch",
    )
    check(
        len(cap["actions"]) == 21 and cap["battle"] == state["battle"],
        "bad H11 action count or session",
    )
    first = cap["actions"][0][4]["seq"]
    actions = [confirmed(*r, first + i) for i, r in enumerate(cap["actions"])]
    check(
        actions == [dict(at=int(t), **a) for t, a in plan["actions"].items()],
        "H11 plan mismatch",
    )
    check(
        actions[17] == dict(at=tick, kind="skill", target="char_4152_morphs"),
        "wrong Morphs request",
    )
    obs = {o["frame"]: o["morphs"] for o in cap["observations"]}
    check(
        obs[tick]["sp"] == obs[tick]["spMax"] > 0
        and not obs[tick]["inSkill"]
        and obs[tick + 1]["inSkill"],
        "missing Morphs activation",
    )
    dog = "enemy_1270_nhstlk_2"
    exits = sorted(e for e in cap["deaths"] + cap["leaks"] if e[2] == dog)
    check(
        len(exits) >= 2 and exits[0][0] < cap["request"] <= exits[1][0],
        "cannot identify second hound",
    )
    target = exits[1]
    writes = [
        w for w in cap["hit_records"] if w[1] == 3 and w[4] == target[1] and w[5] == dog
    ]
    check(
        writes
        and all(a[7] == b[6] for a, b in zip(writes, writes[1:]))
        and int(writes[0][6]) == 40000 * SCALE,
        "H11 HP chain incomplete",
    )
    hp_raw = int(writes[-1][7])
    check(
        target[5] == round(hp_raw / SCALE) and (hp_raw == 0) == (target[6] == 2),
        "H11 final HP disagrees with exit",
    )
    facts = dict(
        matched=len(actions),
        seed_source="fixed",
        morphs_request=tick,
        morphs_active=tick + 1,
        operator_hp_max=max_hp(
            (o[k] for o in cap["observations"] for k in ("silver", "unit", "morphs")),
            start["slots"],
        ),
        target_uid=target[1],
        target_id=dog,
        target_exit=target[0],
        target_reason={1: "leak", 2: "death"}[target[6]],
        last_hp_raw=hp_raw,
        last_hp=hp_raw / SCALE,
        last_hit=dict(frame=writes[-1][0], source=writes[-1][3], hp_raw=hp_raw),
        leaks=[[e[0], e[2]] for e in cap["leaks"]],
    )
    return assemble(
        runs,
        "level_recalrune_02-04",
        start,
        state,
        actions,
        cap["result"],
        facts,
        [6437, 6438, 6439, 7166, 7290, 7607, 7608, 8761],
        files,
    )


def build(project_root, table):
    runs = project_root / "runs"
    cases = {
        "matrix-control": matrix(runs, control=True),
        "matrix-6880": matrix(runs),
        "matrix-fresh01": matrix(runs, fresh=True),
        "h11-6437": h11(runs, 6437),
        "h11-6438": h11(runs, 6438),
    }
    for a, b, diff in (
        ("matrix-control", "matrix-6880", [36]),
        ("h11-6437", "h11-6438", [17]),
    ):
        x, y = cases[a], cases[b]
        check(
            all(x[k] == y[k] for k in ("stage", "score", "runes", "seed", "raw_slots")),
            "uncontrolled pair",
        )
        check(
            [
                i
                for i, (u, v) in enumerate(zip(x["actions"], y["actions"], strict=True))
                if u != v
            ]
            == diff,
            "unexpected changes to action schedule",
        )
    repeat, primary = h11(runs, 6438, repeat=True), cases["h11-6438"]
    check(
        all(primary[k] == repeat[k] for k in ("runes", "seed", "raw_slots", "actions"))
        and all(
            primary["reference"][k] == repeat["reference"][k]
            for k in (
                "target_exit",
                "target_reason",
                "last_hp_raw",
                "end_frame",
                "leaks",
            )
        ),
        "H11 repeat mismatch",
    )
    primary["reference"]["repeat"] = repeat["reference"]
    natural = cases["matrix-fresh01"]
    check(
        all(
            natural[k] == cases["matrix-6880"][k]
            for k in ("runes", "raw_slots", "actions")
        ),
        "natural run has a different plan",
    )
    seasons = read(table)["recalRuneData"]["seasons"]
    for case in cases.values():
        validate_stage(case, seasons)
    return cases


def validate_stage(case, seasons):
    key = case["stage"]
    matches = [s["stages"][key] for s in seasons.values() if key in s["stages"]]
    check(
        len(matches) == 1
        and matches[0]["stageId"] == key
        and matches[0]["levelId"] == case["level"],
        f"wrong or ambiguous stage {key}",
    )
    stage = matches[0]
    # Share group, identity and ordering checks with the Player input compiler.
    _packages(stage, case["runes"])
    score = sum(stage["runes"][r]["score"] for r in case["runes"])
    check(score == case["score"], f"score mismatch for {key}: {score}")


def validate_profiles(cases, characters, modules):
    """Check field translations against tables. The assumed fields stay labelled."""
    for case in cases.values():
        for op, slot in zip(case["operators"], case["raw_slots"], strict=True):
            actor = op["id"]
            char = characters[actor]
            check(
                char["phases"][op["phase"]]["maxLevel"] == op["level"]
                and len(char["potentialRanks"]) + 1 == op["potential"]
                and char["skills"][op["skill_index"] - 1]["skillId"] == slot["skill_id"]
                and op["skill_level"] + op["mastery"] == slot["skill_level"],
                f"profile mismatch for {actor}",
            )
            if op["module"]:
                check(
                    modules[op["module"]["id"]]["charId"] == actor,
                    f"wrong module for {actor}",
                )


def publish(out, cases, *, verify):
    if not verify:
        out.mkdir(parents=True, exist_ok=True)
    for name, case in cases.items():
        path = out / (name + ".json")
        data = (json.dumps(case, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        if verify:
            check(path.read_bytes() == data, f"outdated {path}")
        else:
            with NamedTemporaryFile(dir=out, delete=False) as temp:
                temp.write(data)
            staged = Path(temp.name)
            try:
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
        ref = case["reference"]
        print(name, case["seed"], ref["matched"], ref["end_frame"], ref.get("last_hp"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project-root",
        type=Path,
        required=True,
        help="AKMW root containing runs/native-l3 and runs/native-l3-next",
    )
    parser.add_argument(
        "--table",
        type=Path,
        help="crisis_v2_table.json (defaults to sibling local game data)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Local directory for the five case JSON files",
    )
    parser.add_argument(
        "--check", action="store_true", help="Only compare existing output"
    )
    parser.add_argument(
        "--check-profiles",
        action="store_true",
        help="Also check character_table.json and uniequip_table.json beside --table",
    )
    args = parser.parse_args(argv)
    root = args.project_root.resolve()
    table = (
        args.table
        or root.parent / "本地游戏/Server/gamedata/excel/crisis_v2_table.json"
    )
    try:
        cases = build(root, table)
        if args.check_profiles:
            validate_profiles(
                cases,
                read(table.with_name("character_table.json")),
                read(table.with_name("uniequip_table.json"))["equipDict"],
            )
        publish(args.out, cases, verify=args.check)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        parser.error(f"Could not export RecalRune cases: {error}")


if __name__ == "__main__":
    main()
