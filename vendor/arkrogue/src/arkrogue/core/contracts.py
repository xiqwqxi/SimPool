"""Validate versioned local contracts without network schema resolution."""

from functools import lru_cache
import json

from dataclasses import dataclass

from arkrogue.core.errors import DomainError

from arkrogue.core.runtime_paths import PROGRAM

SCHEMAS = PROGRAM / "schemas"


@lru_cache(maxsize=1)
def definitions():
    from referencing import Registry, Resource

    documents = {}
    for path in sorted(SCHEMAS.rglob("*.schema.json")):
        relative = path.relative_to(SCHEMAS).as_posix()
        value = json.loads(path.read_bytes())
        value["$id"] = f"file:///arkrogue/schemas/{relative}"
        documents[relative] = value
    registry = Registry().with_resources(
        (value["$id"], Resource.from_contents(value)) for value in documents.values()
    )
    return documents, registry


@lru_cache(maxsize=None)
def validator(name):
    from jsonschema import Draft202012Validator

    documents, registry = definitions()
    return Draft202012Validator(documents[name], registry=registry)


def validate(name, value, *, code="contract.invalid"):
    error = next(validator(name).iter_errors(value), None)
    if error is not None:
        path = "/" + "/".join(str(part) for part in error.absolute_path)
        raise DomainError(
            f"{path}：{error.message}", code=code, path=path, phase="contract"
        )


BOX_TYPES = {
    "trap_321_shnbox": "普通恶笼草",
    "trap_322_shrbox": "珍稀恶笼草",
    "trap_323_shsbox": "伪装恶笼草",
    "trap_320_shtlbx": "丰饶树冢",
}


@dataclass(frozen=True)
class TopicResources:
    base_roots: tuple[str, ...]
    duel_roots: tuple[str, ...]

    def battle_roots(self, node_type):
        return self.base_roots + (self.duel_roots if node_type == 262144 else ())
