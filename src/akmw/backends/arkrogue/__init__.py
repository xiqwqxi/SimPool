"""Process-wide ArkRogue slots exposed as an AKMW CandidateEvaluator."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from akmw.contracts.errors import AKMWError
from akmw.infra.paths import within

from .plans import check_stages, prepare
from .runtime import Installation, write
from .screen import ScreenJob, SimPool
from .trace import archive, inspect_case

__all__ = ["ArkRogueEvaluator", "ScreenJob", "SimPool", "inspect_case"]


@dataclass(frozen=True)
class ArkRogueEvaluator:
    root: Path
    installation: Installation

    @classmethod
    def from_project(cls, root, config=None):
        root = Path(root).resolve()
        path = root / (config or ".akmw.local/arkrogue.json")
        if not path.is_file():
            raise AKMWError("CONFIG_MISSING", "Configure .akmw.local/arkrogue.json first")
        installation = Installation.model_validate_json(path.read_bytes())
        # Match Catalog.from_project even when --config lives in a subdirectory.
        paths = {}
        for key in ("repo", "client", "table", "crisis_dir"):
            value = getattr(installation, key)
            if value is not None and not value.is_absolute():
                if value.anchor:
                    raise AKMWError("CONFIG_MISSING", f"Ambiguous ArkRogue path for {key}")
                paths[key] = (root / value).resolve()
        return cls(root, installation.model_copy(update=paths))

    def evaluate(self, candidate: dict, evaluation_spec: dict) -> dict:
        return self.evaluate_many([candidate], **evaluation_spec)["cases"][0]

    def evaluate_many(
        self,
        candidates,
        *,
        out,
        names=None,
        workers=1,
        horizon=11000,
        batch=64,
        save=False,
        save_at=None,
        checkpoint=None,
    ):
        if not candidates or (names is not None and len(names) != len(candidates)):
            raise ValueError("expected one name per candidate")
        if (
            type(workers) is not int
            or workers < 1
            or type(batch) is not int
            or not 1 <= batch <= 64
            or type(horizon) is not int
            or not 0 < horizon <= 2147483647
        ):
            raise ValueError("invalid slot count, step size or horizon")
        if save and checkpoint is not None:
            raise ValueError("use separate save and restore operations")
        plans = [prepare(c, checkpoint, horizon, save) for c in candidates]
        if save_at is not None:
            if (
                type(save_at) is not int
                or not 0 < save_at <= horizon
                or save
                or checkpoint is not None
            ):
                raise ValueError("save_at must be within a new run")
            for plan in plans:
                plan["save_at"] = save_at
        workers = min(workers, len(plans))
        advisories = check_stages(plans, self.installation, range(1, workers + 1))
        self.installation.check(workers)
        path = within(self.root, (self.root / out).relative_to(self.root).as_posix())
        path.mkdir(parents=True, exist_ok=False)
        paths = []
        for i, plan in enumerate(plans):
            target = path / f"plan-{i:03}.json"
            write(target, plan)
            paths.append(target)
        names = names or [p.stem for p in paths]
        write(
            path / "request.json", dict(names=names, workers=workers, batch=batch, horizon=horizon)
        )
        cases = [None] * len(plans)

        def run(slot):
            directory = path / f"slot-{slot}"
            indexes = list(range(slot - 1, len(plans), workers))
            worker = self.installation.launch(
                slot, [paths[i] for i in indexes], directory, horizon, batch
            )
            for pos, i in enumerate(indexes):
                case_dir = directory / f"{pos:02}-{paths[i].stem}"
                summary = archive(
                    case_dir, plans[i], worker, self.installation.state(slot), horizon
                )
                cases[i] = result_row(case_dir, self.root, names[i], summary)
            return worker

        started = monotonic()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            slots = list(pool.map(run, range(1, workers + 1)))
        if (
            len({w["pid"] for w in slots}) != workers
            or len({(w["player_sha256"], w["material"], w["table_sha256"]) for w in slots}) != 1
        ):
            raise AKMWError("VERSION_MISMATCH", "Workers do not have distinct, compatible Players")
        report = dict(
            schema="akmw-arkrogue-batch/1",
            advisories=advisories,
            seconds=round(monotonic() - started, 3),
            workers=slots,
            cases=cases,
        )
        write(path / "report.json", report)
        return report


def result_row(directory, root, name, summary):
    row = {k: v for k, v in summary.items() if k not in ("trace", "sha256")}
    row.update(
        name=name,
        directory=directory.relative_to(root).as_posix(),
        frames=summary["trace"]["counts"]["frame"],
        hp_changes=summary["trace"]["hp_changes"],
    )
    if "checkpoint.json" in summary["sha256"]:
        row["checkpoint"] = row["directory"] + "/checkpoint.json"
    return row
