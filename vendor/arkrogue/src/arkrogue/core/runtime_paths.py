"""Resolve installed program files and independently writable user data."""

from dataclasses import dataclass
from pathlib import Path
import json
import os
import sysconfig


CHECKOUT = Path(__file__).resolve().parents[3]
INSTALLED = (
    not (CHECKOUT / "schemas").is_dir() and not (CHECKOUT / "release.json").is_file()
)
PROGRAM = Path(sysconfig.get_path("data")) / "share/arkrogue" if INSTALLED else CHECKOUT
RELEASE = (PROGRAM / "release.json").is_file()


def settings_path():
    return (
        Path(os.environ["ARKROGUE_SETTINGS_PATH"])
        if "ARKROGUE_SETTINGS_PATH" in os.environ
        else (
            Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            / "ArkRogue/settings.json"
            if RELEASE or INSTALLED
            else PROGRAM / ".local/settings.json"
        )
    )


def state_root():
    if os.environ.get("ARKROGUE_STATE_ROOT"):
        return Path(os.environ["ARKROGUE_STATE_ROOT"]).resolve()
    path = settings_path()
    if path.is_file():
        configured = json.loads(path.read_text("utf-8")).get("state_root")
        if configured:
            return Path(configured).resolve()
    if not (RELEASE or INSTALLED):
        return PROGRAM / ".local"
    root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ArkRogue"
    return root


@dataclass(frozen=True)
class RuntimePaths:
    state: Path
    dependencies: Path
    unity_runtime: Path | None


def resolve_runtime_paths(*, state=None, dependencies=None, unity_runtime=None):
    return RuntimePaths(
        Path(state).resolve() if state is not None else state_root(),
        Path(dependencies).resolve() if dependencies is not None else DEPENDENCIES,
        Path(unity_runtime).resolve() if unity_runtime is not None else None,
    )


STATE = state_root()
DEPENDENCIES = (
    Path(os.environ["ARKROGUE_DEPENDENCIES"]).resolve()
    if "ARKROGUE_DEPENDENCIES" in os.environ
    else (
        PROGRAM / "dependencies"
        if RELEASE or INSTALLED
        else PROGRAM / ".local/installation"
    )
)
PYTHON_TOOLS = DEPENDENCIES / "python-tools"
CODEC_SOURCE = DEPENDENCIES / "ark-unpacker-lz4ak/src"
