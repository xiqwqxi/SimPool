from pathlib import Path, PurePosixPath

from akmw.contracts.errors import AKMWError

RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _without_windows_namespace(value: str) -> str:
    """Windows realpath can return a namespace prefix during concurrent mkdir.

    Normalize the equivalent DOS/UNC spellings before doing containment checks.
    Do not strip arbitrary device namespaces such as GLOBALROOT.
    """
    if value.startswith("\\\\?\\UNC\\"):
        return "\\\\" + value[8:]
    if (
        value.startswith("\\\\?\\")
        and len(value) > 6
        and value[4].isalpha()
        and value[5:7] == ":\\"
    ):
        return value[4:]
    return value


def _resolved(path: Path) -> Path:
    return Path(_without_windows_namespace(str(path.resolve())))


def relative_name(name: str) -> str:
    """Portable artifact names: no traversal, ADS, UNC, drive or Windows aliases."""
    path = PurePosixPath(name)
    if not name or "\\" in name or path.is_absolute():
        raise AKMWError("PATH_UNSAFE", "artifact name must be a relative POSIX path")
    parts = name.split("/")
    if any(
        p in {"", ".", ".."}
        or p.endswith((".", " "))
        or any(c in p for c in ':*?"<>|')
        or any(ord(c) < 32 for c in p)
        or p.split(".")[0].upper() in RESERVED
        for p in parts
    ):
        raise AKMWError("PATH_UNSAFE", "unsafe artifact path component")
    return name


def within(root: Path, name: str) -> Path:
    relative_name(name)
    root = _resolved(root)
    candidate = root / name
    if not _resolved(candidate).is_relative_to(root):
        raise AKMWError("PATH_UNSAFE", "artifact path escapes configured root")
    # Reject links/junctions even when they point back inside the root.
    for item in (candidate, *candidate.parents):
        if item == root:
            break
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise AKMWError("PATH_UNSAFE", "artifact paths cannot traverse links")
    return candidate
