"""Resolve static MonoScript identities from their exact serialized references."""

from arkrogue.core.layout import os_path

from pathlib import Path


class ScriptResolver:
    """Keep script identities scoped to one fixed material and resource index."""

    def __init__(self, unity, index, materials, *, reader_factory=None):
        self.unity, self.index, self.materials = unity, index, materials
        self.reader_factory = reader_factory
        self.scripts = {}

    def read_bundle(self, bundle_id):
        name = self.index.bundles[bundle_id]["name"]
        source = self.materials.bundle(name)
        if bundle_id not in self.scripts:
            if self.unity is None and self.reader_factory is not None:
                self.unity = self.reader_factory()
            environment = self.unity.load(os_path(Path(source["path"])).read_bytes())
            self.scripts[bundle_id] = {
                (obj.assets_file.name, obj.path_id): {
                    "data": obj.read_typetree(),
                    "bundle_sha256": source["sha256"],
                    "bundle_name": name,
                }
                for obj in environment.objects
                if obj.type.name == "MonoScript"
            }
        return self.scripts[bundle_id]

    def resolve(self, owner, pointer, bundle_id):
        path_id = pointer["m_PathID"]
        file_id = pointer["m_FileID"]
        if not 0 <= file_id <= len(owner.externals):
            raise ValueError("MonoScript serialized file reference is out of bounds")
        file_name = (
            owner.name
            if file_id == 0
            else owner.externals[file_id - 1].path.rsplit("/", 1)[-1]
        )
        reference = {"file": file_name, "path_id": path_id}
        key = (file_name, path_id)
        for dependency in self.index.closure({bundle_id}):
            result = self.read_bundle(dependency).get(key)
            if result is not None:
                return {**reference, "resolved": result}
        return {**reference, "resolved": None}
