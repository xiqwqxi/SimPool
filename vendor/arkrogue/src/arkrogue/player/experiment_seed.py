"""A single seed variant of an already connected experiment preparation."""

import hashlib
import json
from pathlib import Path

from arkrogue.core.files import atomic_json, atomic_output
from arkrogue.core.battle_wire import check_input_file_size, encode_battle_input
from arkrogue.core.json_identity import encoded, identity


def bind_seed(directory, preparation, raw):
    """Only the numeric seed may vary. Never change a published preparation."""
    base = Path(preparation["snapshot"])
    if not base.is_absolute() or not preparation["ready"]:
        raise ValueError("Seed variants require an absolute, prepared snapshot")
    original = base.read_bytes()
    check_input_file_size(len(original))
    check_input_file_size(len(raw))
    if hashlib.sha256(original).hexdigest() != preparation["snapshot_sha256"]:
        raise ValueError("Connected snapshot changed")
    old, new = json.loads(original), json.loads(raw)
    old_id, new_id = old.pop("config_sha256"), new.pop("config_sha256")
    if old_id != preparation["config_sha256"] or identity(old) != old_id:
        raise ValueError("Original configuration identity mismatch")
    seed = new["roguelike"]["seed"]
    if type(seed) is not int or not 0 <= seed <= 2147483646:
        raise ValueError("Invalid screening seed")
    old["roguelike"]["seed"] = seed
    if identity(old) != new_id or identity(new) != new_id:
        raise ValueError("Only the seed may differ from a connected input")

    # The normal preparation passes through a sorted ResolvedBattle. Match its
    # exact wire bytes, including line endings and the compact size fallback.
    new["config_sha256"] = new_id
    raw = encode_battle_input(json.loads(encoded(new)))

    # Only valid within this Player generation. The native loader still checks
    # the running store, selected files, catalog, input digest and configuration.
    snapshot = directory / "screen-input.json"
    target = directory / "screen-prepared.json"
    with atomic_output(snapshot, binary=True) as stream:
        stream.write(raw)
    data = {
        key: preparation[key]
        for key in (
            "schema",
            "status",
            "ready",
            "store_id",
            "material_version",
            "catalog_sha256",
            "source_manifest_sha256",
            "selected_paths",
        )
    }
    data.update(
        snapshot=str(snapshot),
        snapshot_sha256=hashlib.sha256(raw).hexdigest(),
        config_sha256=new_id,
    )
    atomic_json(target, data)
    return target, data
