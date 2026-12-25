"""Resource operations supplied by the caller of the Player host."""

from pathlib import Path
from typing import Protocol


class PreparationUse(Protocol):
    def close(self) -> None: ...


class ResourceBridge(Protocol):
    def deploy(
        self,
        version,
        record: Path,
        *,
        deployed_files: dict,
        incremental: bool,
        scene_pairs_output: Path | None = None,
        verifier=None,
    ) -> tuple[dict, dict]: ...

    def retain_preparation(
        self,
        owner: str,
        record: Path,
        *,
        runtime: bool,
        records: bool,
    ) -> PreparationUse: ...

    def preparation_details(
        self, record: Path, context: tuple
    ) -> tuple[dict, dict, str]: ...

    def needs_scene_pairs(self, version) -> bool: ...

    def publish_scene_pairs(self, version, exported_path: Path) -> None: ...

    def mark_verified(self, root: Path) -> None: ...
