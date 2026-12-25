"""Run the local RecalRune controls or verify an existing run without a Player."""

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PLANS = ("matrix-fresh01", "h11-6437", "h11-6438", "matrix-control", "matrix-6880")


def decision_input(reports):
    """Expose only the H11 timing pair: the 7-18 edit also changes the tile."""
    rows = {r["case"][3:]: r for r in reports}
    pair = [rows["h11-6437"], rows["h11-6438"]]
    if (
        not all(r["passed"] and r["observed_actions"] == 21 for r in pair)
        or pair[0]["seed"] != pair[1]["seed"]
    ):
        raise ValueError("H11-1 observations are incomplete or not comparable")
    cond = "arkrogue-seed-" + str(pair[0]["seed"])
    actions = [{"id": "morphs-" + str(t), "tick": t} for t in (6437, 6438)]
    return {
        "question": "全息 H11-1 固定三人轴下，莫菲丝哪一帧开技能让第二只逐腐兽在 7607 帧生命归零？",
        "conditions": [cond],
        "actions": actions,
        "observations": [
            {
                "action": a["id"],
                "condition": cond,
                "applied": True,
                "success": row["target"]["local_goal"],
                "evidence": row["case"]
                + "/events.jsonl sha256:"
                + row["events_sha256"],
            }
            for a, row in zip(actions, pair)
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=ROOT.parents[1])
    parser.add_argument(
        "--verify", type=Path, metavar="RUN", help="only use existing logs"
    )
    parser.add_argument(
        "--batch", type=int, choices=range(1, 65), metavar="1..64", default=64
    )
    args = parser.parse_args()
    akmw = args.project_root.resolve()
    game = akmw.parent / "本地游戏"
    python = ROOT / ".local/py/python.exe"
    if not python.exists():
        python = ROOT / ".local/py/Scripts/python.exe"
    if not python.exists():
        python = Path(sys.executable)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(ROOT / "src")}

    def run(*args, capture=False):
        return subprocess.run(
            [str(python), *args],
            check=True,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE if capture else None,
        ).stdout

    if args.verify:
        folder = args.verify.resolve(strict=True)
    else:
        folder = ROOT / ".local/trials" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    cases = folder / "cases"
    run(
        "tools/export_recalrune_cases.py",
        "--project-root",
        akmw,
        "--out",
        cases,
        "--check-profiles",
        *(["--check"] if cases.exists() else []),
    )
    if not args.verify:
        client = json.loads((game / "config.json").read_bytes())["game_path"]
        run(
            "-m",
            "arkrogue.experiments.replay",
            "--out",
            folder,
            "--batch",
            str(args.batch),
            "--client",
            client,
            "--table",
            game / "Server/gamedata/excel/crisis_v2_table.json",
            *(cases / (name + ".json") for name in PLANS),
        )
    reports = json.loads(
        run(
            "-m",
            "arkrogue.experiments.evidence",
            folder,
            "--cases",
            cases,
            capture=True,
        )
    )
    if sorted(r["case"][3:] for r in reports) != sorted(PLANS):
        raise ValueError("Expected all five cases exactly once")

    def write(name, data):
        (folder / name).write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    write("summary.json", reports)
    payload = decision_input(reports)
    write("decision-input.json", payload)
    for r in reports:
        print(
            r["case"],
            r["observed_actions"],
            r["end"],
            r["target"].get("hp"),
            r["drive_seconds"],
        )
    print(folder, flush=True)
    ak_python = akmw / ".venv/Scripts/python.exe"
    if ak_python.exists():
        program = (
            "import json,sys;from akmw.research.decision import assess_decision;"
            "print(json.dumps(assess_decision(json.load(sys.stdin)),ensure_ascii=False))"
        )
        result = json.loads(
            subprocess.run(
                [str(ak_python), "-c", program],
                cwd=akmw,
                check=True,
                input=json.dumps(payload).encode(),
                stdout=subprocess.PIPE,
                env={**env, "PYTHONPATH": str(akmw / "src")},
            ).stdout
        )
        write("decision.json", result)
        print("L3", result["recommendation"])


if __name__ == "__main__":
    main()
