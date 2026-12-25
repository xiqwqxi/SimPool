"""Identify the official client independently of the installation layout."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from arkrogue.core.pe_identity import pe_image_sha256
from arkrogue.core.wire_ids import RUNTIME_PROFILE

VERSION = "26-11-27-15-08-30-14016618"
BINARY_PATH = "GameAssembly.dll"
METADATA_PATH = "Arknights_Data/il2cpp_data/Metadata/global-metadata.dat"
HOT_MANIFEST_PATH = "Arknights_Data/PersistentData/Bundles/hot_update_list.json"
SUPPORTED_CLIENT = {
    "version_id": VERSION,
    "binary_pe_sha256": RUNTIME_PROFILE["binary_pe_sha256"],
    "metadata_sha256": RUNTIME_PROFILE["metadata_sha256"],
}

ADAPTER_PROFILE = RUNTIME_PROFILE["profile_id"]
ADAPTATION_FIELDS = ("binary_pe_sha256", "metadata_sha256")
# Exact file used by archives and native audit records written before PE identity.
LEGACY_BINARY_SHA256 = (
    "814b3bc4344cc46df5d1e0b5817acb41510f46d22e611c509688e9829e660c81"
)


@dataclass(frozen=True)
class VersionContext:
    """One immutable material selection, shared by an application and its Player."""

    directory: str
    material_version: str
    binary_sha256: str
    metadata_sha256: str
    manifest_sha256: str
    catalog_sha256: str
    adapter_profile: str = ADAPTER_PROFILE
    binary_pe_sha256: str = ""

    def materials(self, state):
        return Path(state) / "materials" / self.directory

    def catalog(self, state):
        return Path(state) / "catalog" / self.directory

    @property
    def runtime_profile(self):
        return {
            "profile_id": self.adapter_profile,
            "binary_pe_sha256": self.binary_pe_sha256,
            "metadata_sha256": self.metadata_sha256,
        }


def supports_binary(identity):
    return all(identity.get(key) == SUPPORTED_CLIENT[key] for key in ADAPTATION_FIELDS)


def supports_release(identity, *, topic_id=None):
    """A released runtime profile can consume compatible local hot updates."""
    from arkrogue.core.runtime_paths import PROGRAM, RELEASE
    import json

    if not supports_binary(identity):
        return False
    if not RELEASE:
        return True
    release = json.loads((PROGRAM / "release.json").read_bytes())
    return any(
        all(row.get(key) == identity.get(key) for key in ADAPTATION_FIELDS)
        and row.get("adapter_profile") == ADAPTER_PROFILE
        and (
            bool(row.get("topics"))
            if topic_id is None
            else topic_id in (row.get("topics") or ())
        )
        for row in release.get("supported_adaptations", [])
    )


def manifest_client_version(manifest, *, materials_dir: Path | None = None):
    digests = {row["path"]: row["sha256"] for row in manifest["files"]}
    identity = {
        "version_id": manifest["hot_update_version"],
        "binary_sha256": digests[BINARY_PATH],
        "metadata_sha256": digests[METADATA_PATH],
    }
    if "binary_pe_sha256" in manifest:
        identity["binary_pe_sha256"] = manifest["binary_pe_sha256"]
    elif materials_dir is not None:
        client = manifest.get("client", "client")
        if (
            not isinstance(client, str)
            or client in {"", ".", ".."}
            or any(character in client for character in "\\/:")
        ):
            raise ValueError("材料客户端目录无效")
        identity["binary_pe_sha256"] = pe_image_sha256(
            materials_dir / client / BINARY_PATH
        )
    return identity


def material_version_key(identity):
    # Older manifests keep their original directory and converted resource keys.
    binary_digest = identity.get("binary_pe_sha256") or identity["binary_sha256"]
    binary = bytes.fromhex(binary_digest)
    metadata = bytes.fromhex(identity["metadata_sha256"])
    base_digest = hashlib.sha256(binary + metadata).hexdigest()[:24]
    return f"{identity['version_id']}--{base_digest}"
