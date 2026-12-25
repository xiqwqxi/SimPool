"""Public commands and configuration selection, without Player or game files."""

import json

import pytest

from akmw.backends.arkrogue import ArkRogueEvaluator
from akmw.cli.main import main, parser
from akmw.contracts.errors import AKMWError
from akmw.sim import CrisisCatalog, SimPool


@pytest.mark.parametrize(
    "command",
    [
        "sim start plan.json --out jobs/first",
        "sim resume jobs/first --workers 2 --confirm --confirm-limit 1",
        "sim status jobs/first",
        "sim stop jobs/first",
        "sim stats jobs/first",
        "sim results jobs/first --status won --output wins.jsonl",
        "sim verify jobs/first",
        "sim confirm jobs/first --audit-only",
        "sim export jobs/first --id sample --output replay.json",
        "sim fork plan.json --at 2 --through 10 --out trial",
        "arkrogue run plan.json --out run",
        "arkrogue save plan.json --out save --at 90",
        "arkrogue restore prefix.json suffix.json --out restored",
        "arkrogue scout --plan plan.json --out scout",
        "arkrogue review-scout scout --schedule",
        "arkrogue attribution case",
        "arkrogue compare case1 case2",
    ],
)
def test_public_commands(command):
    args = parser().parse_args(["--project-root", ".", *command.split()])
    if command.startswith("sim start"):
        assert args.record == "summary"
        assert not args.confirm


def test_local_config_priority_and_relative_paths(tmp_path):
    local = tmp_path / ".akmw.local"
    local.mkdir()
    settings = dict(client="client", table="tables/runes.json", player_sha256="a" * 64)
    (local / "arkrogue.json").write_text(json.dumps(settings))
    regular = ArkRogueEvaluator.from_project(tmp_path).installation
    assert regular.repo == tmp_path / "vendor/arkrogue"
    assert regular.client == tmp_path / "client"
    assert regular.table == tmp_path / "tables/runes.json"
    assert SimPool(tmp_path).install == regular
    fast = dict(settings, player_sha256="b" * 64)
    (local / "arkrogue-screen.json").write_text(json.dumps(fast))
    assert SimPool(tmp_path).install.player_sha256 == "b" * 64
    assert SimPool(tmp_path, config=".akmw.local/arkrogue.json").install == regular
    assert ArkRogueEvaluator.from_project(tmp_path).installation == regular


def test_local_crisis_index_is_optional(tmp_path):
    catalog = CrisisCatalog(tmp_path)
    with pytest.raises(AKMWError, match="crisis_levels.json"):
        _ = catalog.levels
    level = {"sample": {"life": 4}}
    (tmp_path / "crisis_levels.json").write_text(json.dumps(level))
    assert catalog.levels == level


def test_stage_lookup_without_runtime(tmp_path, capsys):
    flags = ["--project-root", str(tmp_path), "arkrogue", "stages", "TEST"]
    assert main(flags) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "CONFIG_MISSING"
    stage = dict(
        stageId="test_stage",
        code="TEST",
        stageType="MAIN",
        difficulty="NORMAL",
        diffGroup="NONE",
        levelId="sample/level",
    )
    (tmp_path / "table.json").write_text(json.dumps({"stages": {"test_stage": stage}}))
    assert main([*flags, "--table", "table.json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["id"] == "test_stage" and result["supported"]
