"""Read the versioned field declarations used by the original table readers."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock
from types import MappingProxyType

from arkrogue.core.client_version import BINARY_PATH, METADATA_PATH, SUPPORTED_CLIENT
from arkrogue.materials.formats.il2cpp_metadata import (
    TABLE_SCHEMA_ROOTS,
    extract_table_declarations,
)
from arkrogue.core.layout import ResourceLayout, os_path
from arkrogue.core.runtime_paths import STATE


_CACHE_FORMAT = "arkrogue-table-schema-cache-v1"
_ROOTS_SHA256 = hashlib.sha256(json.dumps(TABLE_SCHEMA_ROOTS).encode()).hexdigest()
_client_schemas = {}
_cache_lock = Lock()


def canonical_schema(declarations):
    return json.dumps(declarations, sort_keys=True, separators=(",", ":")).encode()


class TableSchema:
    """Keep one immutable view of the fields and their original order."""

    def __init__(self, metadata_sha256, declarations):
        self.metadata_sha256 = metadata_sha256
        self.sha256 = hashlib.sha256(canonical_schema(declarations)).hexdigest()
        self._types = {}
        self._fields = {}
        for name, value in declarations.items():
            enum = value.get("e")
            self._types[name] = MappingProxyType(
                {
                    "parent": "System.Enum" if enum else value.get("p"),
                    "enum": enum,
                }
            )
            self._fields[name] = tuple(
                MappingProxyType({"name": field, "type": kind, "attributes": flags})
                for field, kind, flags in value.get("f", ())
            )

    def type_info(self, name):
        try:
            return self._types[name]
        except KeyError as error:
            raise ValueError(f"原版表字段类型未声明：{name}") from error

    def fields(self, name):
        return self._fields[name]


def _cache_identity(binary_pe_sha256, metadata_sha256):
    return {
        "schema": _CACHE_FORMAT,
        "binary_pe_sha256": binary_pe_sha256,
        "metadata_sha256": metadata_sha256,
        "roots_sha256": _ROOTS_SHA256,
    }


def _read_cached_schema(path, identity):
    try:
        document = json.loads(os_path(path).read_bytes())
        if any(document[key] != value for key, value in identity.items()):
            return None
        schema = TableSchema(identity["metadata_sha256"], document["declarations"])
        return schema if schema.sha256 == document["declarations_sha256"] else None
    except (FileNotFoundError, ValueError, AttributeError, KeyError, TypeError):
        return None


def load_table_schema_from_client(
    client_root: Path,
    *,
    binary_pe_sha256: str,
    metadata_sha256: str,
    state: Path | None = None,
    persist=True,
) -> TableSchema:
    """Reuse or derive declarations for the exact local client binary and metadata."""
    from arkrogue.core.files import atomic_json

    if any(
        re.fullmatch(r"[0-9a-f]{64}", digest) is None
        for digest in (binary_pe_sha256, metadata_sha256)
    ):
        raise ValueError("提取表字段声明需要完整的客户端文件 SHA-256")
    path = ResourceLayout(STATE if state is None else state).table_schema(
        binary_pe_sha256, metadata_sha256
    )
    key = (path, binary_pe_sha256, metadata_sha256)
    with _cache_lock:
        if key in _client_schemas:
            return _client_schemas[key]
        identity = _cache_identity(binary_pe_sha256, metadata_sha256)
        schema = _read_cached_schema(path, identity)
        if schema is None:
            declarations = extract_table_declarations(
                os_path(client_root / BINARY_PATH),
                os_path(client_root / METADATA_PATH),
                expected_digests=(binary_pe_sha256, metadata_sha256),
            )
            schema = TableSchema(metadata_sha256, declarations)
            if persist:
                atomic_json(
                    path,
                    {
                        **identity,
                        "declarations": declarations,
                        "declarations_sha256": schema.sha256,
                    },
                )
            else:
                return schema
        _client_schemas[key] = schema
        return schema


def load_table_schema(metadata_sha256: str) -> TableSchema:
    if metadata_sha256 == SUPPORTED_CLIENT["metadata_sha256"]:
        binary_pe_sha256 = SUPPORTED_CLIENT["binary_pe_sha256"]
        path = ResourceLayout(STATE).table_schema(binary_pe_sha256, metadata_sha256)
        key = (path, binary_pe_sha256, metadata_sha256)
        with _cache_lock:
            schema = _client_schemas.get(key) or _read_cached_schema(
                path, _cache_identity(binary_pe_sha256, metadata_sha256)
            )
            if schema is not None:
                _client_schemas[key] = schema
                return schema
    raise ValueError("缺少此客户端的表字段声明，请先执行 arkrogue setup")


def resolve_table_schema(source: TableSchema | str | Path) -> TableSchema:
    if isinstance(source, TableSchema):
        return source
    if isinstance(source, Path):
        # Only an explicitly supplied development index is read here.
        with closing(
            sqlite3.connect(source.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
        ) as connection:
            rows = connection.execute("SELECT sha256 FROM source").fetchall()
        if len(rows) != 1:
            raise ValueError(f"开发声明索引应当记录唯一的元数据身份：{source}")
        source = rows[0][0]
    return load_table_schema(source)
