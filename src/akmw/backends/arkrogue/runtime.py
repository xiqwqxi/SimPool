"""Run isolated, muted Player processes through ArkRogue's own interpreter."""

import json
import os
import re
import subprocess
from hashlib import file_digest
from pathlib import Path
from time import time

from pydantic import BaseModel, ConfigDict, Field

from akmw.contracts.errors import AKMWError

from .quiet import quiet_mode

RUNTIME_KEYS = ("player_sha256", "material", "table_sha256")


def runtime_identity(metadata, *, standard=False):
    """Only standard plans use StageDB, even when a worker served both modes."""
    result = {}
    keys = (*RUNTIME_KEYS, "stage_table_sha256") if standard else RUNTIME_KEYS
    for key in keys:
        value = metadata.get(key) if isinstance(metadata, dict) else None
        if not isinstance(value, str) or not value.strip():
            value = None
        elif key.endswith("_sha256") and not re.fullmatch("[0-9a-f]{64}", value):
            value = None
        result[key] = value
    # This process capability affects only standard battles. Legacy archives
    # and the isolated rewind lab use the original deterministic clock.
    if standard and isinstance(metadata, dict) and metadata.get("aligned_clock") is True:
        result["aligned_clock"] = True
    return result


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def write(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(obj, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


class Installation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    repo: Path = Path("vendor/arkrogue")
    client: Path
    table: Path
    crisis_dir: Path | None = None
    player_sha256: str = Field(pattern="^[0-9a-f]{64}$")

    def state(self, slot):
        root = self.repo / ".local"
        return root if slot == 1 else root / "workers" / f"slot-{slot}"

    @property
    def interpreter(self):
        home = self.repo / ".local/py"
        embedded = home / "python.exe"
        venv = home / "Scripts/python.exe"
        return venv if not embedded.is_file() and venv.is_file() else embedded

    def check(self, workers):
        if not all(path.is_absolute() for path in (self.repo, self.client, self.table)):
            raise AKMWError("CONFIG_MISSING", "ArkRogue installation paths must be absolute")
        binary = self.repo / ".local/installation/player/ArkRoguePlayer.exe"
        for path in (
            binary,
            self.interpreter,
            self.client / "GameAssembly.dll",
            self.table,
            self.repo / "src/arkrogue/experiments/checkpoint.py",
        ):
            if not path.is_file():
                raise AKMWError("CONFIG_MISSING", f"Missing ArkRogue dependency {path.name}")
        if sha256(binary) != self.player_sha256:
            raise AKMWError("VERSION_MISMATCH", "Unverified Player build, refusing audio risk")
        for slot in range(1, workers + 1):
            state = self.state(slot)
            if not state.is_dir() or state.resolve() != state:
                raise AKMWError("CONFIG_MISSING", f"Prepare isolated ArkRogue slot {slot} first")

    def launch(
        self,
        slot,
        plans,
        directory,
        horizon,
        batch,
        *,
        rewind_through=None,
        scout_at=None,
        scout_passive=False,
        tile_at=(),
    ):
        observing = scout_at is not None or scout_passive
        if (
            (observing and (rewind_through is not None or len(plans) != 1))
            or (
                scout_at is not None
                and (scout_passive or type(scout_at) is not int or not 0 <= scout_at < horizon - 1)
            )
            or (tile_at and not observing)
        ):
            raise ValueError("A scout requires one fresh plan and a valid observation interval")
        directory.mkdir()
        command = [
            str(self.interpreter),
            "-B",
            "-u",
            "-m",
            "arkrogue.experiments.replay",
            "--client",
            str(self.client),
            "--table",
            str(self.table),
            "--out",
            str(directory),
            "--horizon",
            str(horizon),
            "--batch",
            str(batch),
            *(["--rewind-through", str(rewind_through)] if rewind_through is not None else []),
            *(["--scout-at", str(scout_at)] if scout_at is not None else []),
            *(["--scout-passive"] if scout_passive else []),
            *(arg for t in tile_at for arg in ("--tile-at", str(t))),
            *map(str, plans),
        ]
        env = dict(
            os.environ,
            ARKROGUE_STATE_ROOT=str(self.state(slot)),
            ARKROGUE_QUIET="1",
            ARKROGUE_HEADLESS="1",
            ARKROGUE_EXPERIMENT="1",
            PYTHONUTF8="1",
        )
        # Ordinary replay, scouting and confirmation never inherit screening options.
        for name in (
            "ARKROGUE_SCREEN_FAST",
            "ARKROGUE_SCREEN_POSE",
            "ARKROGUE_SCREEN_CPU",
            "ARKROGUE_CLIENT_CLOCK",
        ):
            env.pop(name, None)
        started = time()
        with (directory / "worker.log").open("xb") as log:
            result = subprocess.run(
                command,
                cwd=self.repo,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        timing = {"started": started, "finished": time(), "return_code": result.returncode}
        write(directory / "worker.json", timing)
        if result.returncode:
            failed = (directory / "worker.log").read_bytes()
            code = "SNAPSHOT_INCOMPATIBLE" if b"checkpoint mismatch" in failed else "BACKEND_LOST"
            if rewind_through is not None and any(
                reason in failed
                for reason in (
                    b"left the saved generation",
                    b"outside a live paused boundary",
                    b"Managed checkpoint",
                    b"Managed clock",
                    b"Unconfirmed branch action",
                    b"before managed checkpoint",
                )
            ):
                code = "SNAPSHOT_INCOMPATIBLE"
            raise AKMWError(code, f"See {directory / 'worker.log'}")
        meta = json.loads((directory / "execution.json").read_bytes())
        startup = (directory / "startup.log").read_text(encoding="utf8", errors="replace")
        if (
            meta["player_sha256"] != self.player_sha256
            or meta.get("action_timing") != "held"
            or meta.get("aligned_clock") is not (rewind_through is None)
            or meta["aligned_clock"] != ("experiment_aligned_clock_v1" in startup.splitlines())
            or (
                "stage_table_sha256" in meta
                and meta["stage_table_sha256"] != sha256(self.table.with_name("stage_table.json"))
            )
            or meta["batch"] != batch
            or meta["plans"] != [p.stem for p in plans]
            or quiet_mode(startup, meta["pid"]) is None
        ):
            raise AKMWError("VERSION_MISMATCH", "Player identity or quiet session not verified")
        return dict(meta, slot=slot, muted=True, **timing)
