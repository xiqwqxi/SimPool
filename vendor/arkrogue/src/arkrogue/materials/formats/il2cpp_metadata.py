"""Read declarations from IL2CPP v29 metadata and its matching PE64 binary."""

import hashlib
import struct
from functools import lru_cache
from pathlib import Path

from arkrogue.core.pe_identity import pe_image_sha256_bytes

SECTIONS = (
    "string_literals",
    "string_literal_data",
    "strings",
    "events",
    "properties",
    "methods",
    "parameter_defaults",
    "field_defaults",
    "default_data",
    "field_marshaled_sizes",
    "parameters",
    "fields",
    "generic_parameters",
    "generic_constraints",
    "generic_containers",
    "nested_types",
    "interfaces",
    "vtable_methods",
    "interface_offsets",
    "type_definitions",
    "images",
    "assemblies",
    "field_refs",
    "referenced_assemblies",
    "attribute_data",
    "attribute_ranges",
    "unresolved_call_types",
    "unresolved_call_ranges",
    "windows_runtime_type_names",
    "windows_runtime_strings",
    "exported_types",
)
PRIMITIVES = {
    1: "System.Void",
    2: "System.Boolean",
    3: "System.Char",
    4: "System.SByte",
    5: "System.Byte",
    6: "System.Int16",
    7: "System.UInt16",
    8: "System.Int32",
    9: "System.UInt32",
    10: "System.Int64",
    11: "System.UInt64",
    12: "System.Single",
    13: "System.Double",
    14: "System.String",
    22: "System.TypedReference",
    24: "System.IntPtr",
    25: "System.UIntPtr",
    28: "System.Object",
}
SCALAR_FORMATS = {
    "System.Boolean": "?",
    "System.Char": "H",
    "System.SByte": "b",
    "System.Byte": "B",
    "System.Int16": "h",
    "System.UInt16": "H",
    "System.Int32": "i",
    "System.UInt32": "I",
    "System.Int64": "q",
    "System.UInt64": "Q",
    "System.Single": "f",
    "System.Double": "d",
}

# Direct V1 table consumers and explicitly selected nested types.
TABLE_SCHEMA_ROOTS = (
    "Torappu.Audio.Middleware.Data.TorappuAudioData",
    "Torappu.Battle.LevelScriptDataMap",
    "Torappu.BattleEquipPack",
    "Torappu.BuffData",
    "Torappu.CharMetaTable",
    "Torappu.CharPatchData",
    "Torappu.CharWordTable",
    "Torappu.CharacterData",
    "Torappu.CharacterData+MasterDataBundle",
    "Torappu.EnemyDatabase",
    "Torappu.EnemyDatabase+EnemyData",
    "Torappu.EnemyHandBookDataGroup",
    "Torappu.FavorTable",
    "Torappu.LevelData",
    "Torappu.LevelData+EnemyData",
    "Torappu.LevelData+EnemyDataDbReference",
    "Torappu.RoguelikeTopicTable",
    "Torappu.SkillDataBundle",
    "Torappu.SkinTable",
    "Torappu.UniEquipTable",
)

_TABLE_TERMINALS = {
    None,
    "System.Object",
    "System.ValueType",
    "System.Enum",
    "System.String",
    "System.Int16[,]",
    *SCALAR_FORMATS,
}


def compressed_uint(data, offset, end):
    """Decode the metadata v29 compressed UInt32 representation."""
    if not 0 <= offset < end <= len(data):
        raise ValueError("压缩枚举常量超出默认值节")
    first = data[offset]
    if first < 0x80:
        return first
    if first < 0xC0:
        width, value = 2, first & 0x3F
    elif first < 0xE0:
        width, value = 4, first & 0x1F
    elif first == 0xF0:
        if offset + 5 > end:
            raise ValueError("压缩枚举常量被截断")
        return struct.unpack_from("<I", data, offset + 1)[0]
    elif first in (0xFE, 0xFF):
        return 0xFFFFFFFE if first == 0xFE else 0xFFFFFFFF
    else:
        raise ValueError("压缩枚举常量前缀无效")
    if offset + width > end:
        raise ValueError("压缩枚举常量被截断")
    for item in data[offset + 1 : offset + width]:
        value = (value << 8) | item
    return value


def generic_parts(name):
    if "<" not in name or not name.endswith(">"):
        return None
    definition, tail = name.split("<", 1)
    arguments, start, depth = [], 0, 0
    for index, char in enumerate(tail[:-1]):
        depth += (char == "<") - (char == ">")
        if char == "," and depth == 0:
            arguments.append(tail[start:index].strip())
            start = index + 1
    arguments.append(tail[start:-1].strip())
    return definition, arguments


class Il2CppMetadataReader:
    """Own version-matched file bytes and lazily resolved fields and native types."""

    def __init__(self, binary: bytes, metadata: bytes):
        # Caches belong to one source identity. Instance wrappers avoid retaining
        # previous clients and their file bytes in a process-wide method cache.
        for method in ("string", "native_type", "type_info", "fields", "enum_values"):
            setattr(self, method, lru_cache(maxsize=None)(getattr(self, method)))
        self.binary = binary
        self.metadata = metadata
        self._read_metadata()
        self._read_pe()
        self._read_registration()

    def _read_metadata(self):
        if len(self.metadata) < 256 or struct.unpack_from("<II", self.metadata) != (
            0xFAB11BAF,
            29,
        ):
            raise ValueError("本地游戏元数据不是受支持的 v29 格式")
        self.sections = {}
        for index, name in enumerate(SECTIONS):
            offset, size = struct.unpack_from("<II", self.metadata, 8 + index * 8)
            if offset > len(self.metadata) or size > len(self.metadata) - offset:
                raise ValueError("本地游戏元数据节超出文件范围：" + name)
            self.sections[name] = (offset, size)
        type_start, type_size = self.sections["type_definitions"]
        if type_size % 92:
            raise ValueError("本地游戏类型声明记录长度不匹配")
        self.types = []
        for index in range(type_size // 92):
            values = struct.unpack_from(
                "<17i8H2I", self.metadata, type_start + index * 92
            )
            if values[26] & 0xFF000000 != 0x02000000:
                raise ValueError("本地游戏类型标记无效")
            self.types.append(
                {
                    "id": index,
                    "name": self.string(values[0]),
                    "namespace": self.string(values[1]),
                    "byval_type_index": values[2],
                    "declaring_type_index": values[3],
                    "parent_type_index": values[4],
                    "flags": values[7],
                    "field_start": values[8],
                    "field_count": values[19],
                    "is_value_type": bool(values[25] & 1),
                    "is_enum": bool(values[25] & 2),
                    "bitfield": values[25],
                }
            )
        self.byval_owners = {row["byval_type_index"]: row["id"] for row in self.types}
        if len(self.byval_owners) != len(self.types):
            raise ValueError("本地游戏类型引用不唯一")
        for row in self.types:
            row["full_name"] = self._full_name(row["id"], ())
        self.types_by_name = {row["full_name"]: row for row in self.types}
        counts = {}
        for row in self.types:
            counts[row["full_name"]] = counts.get(row["full_name"], 0) + 1
        self.ambiguous_names = {name for name, count in counts.items() if count > 1}

    def string(self, index):
        start, size = self.sections["strings"]
        if not 0 <= index < size:
            raise ValueError("本地游戏字符串索引超出范围")
        end = self.metadata.find(b"\0", start + index, start + size)
        if end < 0:
            raise ValueError("本地游戏字符串缺少终止符")
        return self.metadata[start + index : end].decode("utf-8")

    def _full_name(self, index, ancestry):
        if index in ancestry:
            raise ValueError("本地游戏嵌套类型存在循环")
        row = self.types[index]
        if row["declaring_type_index"] < 0:
            return (row["namespace"] + "." if row["namespace"] else "") + row["name"]
        parent = self.byval_owners[row["declaring_type_index"]]
        return self._full_name(parent, ancestry + (index,)) + "+" + row["name"]

    def _read_pe(self):
        pe = struct.unpack_from("<I", self.binary, 0x3C)[0]
        if self.binary[pe : pe + 4] != b"PE\0\0":
            raise ValueError("本地游戏代码不是 PE 文件")
        machine, count = struct.unpack_from("<HH", self.binary, pe + 4)
        optional_size = struct.unpack_from("<H", self.binary, pe + 20)[0]
        optional = pe + 24
        if (
            machine != 0x8664
            or struct.unpack_from("<H", self.binary, optional)[0] != 0x20B
        ):
            raise ValueError("只读导入只支持 x64 客户端")
        self.image_base = struct.unpack_from("<Q", self.binary, optional + 24)[0]
        self.pe_sections = []
        for index in range(count):
            offset = optional + optional_size + index * 40
            virtual_size, rva, raw_size, raw_offset = struct.unpack_from(
                "<4I", self.binary, offset + 8
            )
            self.pe_sections.append((rva, virtual_size, raw_offset, raw_size))

    def file_offset(self, address, length=1):
        rva = address - self.image_base
        for start, _virtual, offset, size in self.pe_sections:
            delta = rva - start
            if (
                0 <= delta
                and delta + length <= size
                and offset + delta + length <= len(self.binary)
            ):
                return offset + delta
        raise ValueError(f"原版代码地址没有完整文件映射：0x{address:x}")

    def native_unpack(self, fmt, address):
        return struct.unpack_from(
            fmt, self.binary, self.file_offset(address, struct.calcsize(fmt))
        )

    def _read_registration(self):
        needle = struct.pack("<Q", len(self.types))
        position, candidates = 0, []
        while True:
            position = self.binary.find(needle, position)
            if position < 0:
                break
            candidate = position - 80
            if 0 <= candidate <= len(self.binary) - 128:
                words = struct.unpack_from("<16Q", self.binary, candidate)
                if words[12] == len(self.types) and words[6] >= len(self.types):
                    try:
                        self.file_offset(words[7], words[6] * 8)
                        self.file_offset(words[11], len(self.types) * 8)
                        self.file_offset(words[13], len(self.types) * 8)
                    except ValueError:
                        pass
                    else:
                        candidates.append(words)
            position += 1
        if len(candidates) != 1:
            raise ValueError("无法唯一定位匹配本地元数据的原生类型注册表")
        words = candidates[0]
        self.native_type_count, self.type_pointers = words[6:8]
        self.field_offsets = words[11]

    def native_type(self, index):
        if not 0 <= index < self.native_type_count:
            raise ValueError("原版类型引用超出注册表范围")
        pointer = self.native_unpack("<Q", self.type_pointers + index * 8)[0]
        payload, bits = self.native_unpack("<QI", pointer)
        return {
            "index": index,
            "address": pointer,
            "payload": payload,
            "bits": bits,
            "kind": (bits >> 16) & 255,
            "attributes": bits & 65535,
            "name": self._resolve_native(pointer, ()),
        }

    def _resolve_native(self, pointer, ancestry):
        if pointer in ancestry:
            raise ValueError("原版类型描述存在循环")
        payload, bits = self.native_unpack("<QI", pointer)
        kind, ancestry = (bits >> 16) & 255, ancestry + (pointer,)
        if kind in PRIMITIVES:
            name = PRIMITIVES[kind]
        elif kind in (0x11, 0x12):
            name = self.types[payload]["full_name"]
        elif kind in (0x13, 0x1E):
            name = ("!" if kind == 0x13 else "!!") + str(payload)
        elif kind in (0x0F, 0x10, 0x1D):
            name = (
                self._resolve_native(payload, ancestry)
                + {0x0F: "*", 0x10: "&", 0x1D: "[]"}[kind]
            )
        elif kind == 0x14:
            element, rank = self.native_unpack("<QB", payload)
            if rank < 1:
                raise ValueError("原版数组维度为零")
            name = (
                self._resolve_native(element, ancestry) + "[" + "," * (rank - 1) + "]"
            )
        elif kind == 0x15:
            definition, args, method_args = self.native_unpack("<3Q", payload)
            if method_args:
                raise ValueError("原版构造类型包含不适用的方法参数")
            count, values = self.native_unpack("<2Q", args)
            if count > 64:
                raise ValueError("原版泛型参数数量超出范围")
            names = [
                self._resolve_native(value, ancestry)
                for value in self.native_unpack("<" + "Q" * count, values)
            ]
            name = (
                self._resolve_native(definition, ancestry)
                + "<"
                + ", ".join(names)
                + ">"
            )
        else:
            raise ValueError(f"未支持的原版类型标记：0x{kind:x}")
        return name + ("&" if bits & (1 << 29) else "")

    def type_info(self, name):
        if name in self.ambiguous_names:
            raise ValueError("原版类型名称不能唯一解析：" + name)
        row = dict(self.types_by_name[name])
        row["parent"] = (
            self.native_type(row["parent_type_index"])["name"]
            if row["parent_type_index"] >= 0
            else None
        )
        return row

    def byval_type(self, name):
        return self.type_info(name)["byval_type_index"]

    def _field_records(self, row):
        start, size = self.sections["fields"]
        for index in range(row["field_start"], row["field_start"] + row["field_count"]):
            if not 0 <= index < size // 12:
                raise ValueError("原版字段范围超出元数据节")
            yield index, *struct.unpack_from("<iiI", self.metadata, start + index * 12)

    def table_fields(self, name):
        if name not in self.types_by_name or name in self.ambiguous_names:
            return None
        row = self.type_info(name)
        fields = []
        for _, string_index, type_index, _ in self._field_records(row):
            native = self.native_type(type_index)
            if not native["attributes"] & 0x90:
                fields.append(
                    (self.string(string_index), native["name"], native["attributes"])
                )
        return row["parent"], fields

    def fields(self, name, inherited=True):
        row = self.type_info(name)
        pointer = self.native_unpack("<Q", self.field_offsets + row["id"] * 8)[0]
        offsets = (
            self.native_unpack("<" + "i" * row["field_count"], pointer)
            if pointer and row["field_count"]
            else [None] * row["field_count"]
        )
        output = []
        for ordinal, (index, string_index, type_index, token) in enumerate(
            self._field_records(row)
        ):
            native = self.native_type(type_index)
            output.append(
                {
                    "id": index,
                    "name": self.string(string_index),
                    "type": native["name"],
                    "type_index": type_index,
                    "offset": offsets[ordinal],
                    "attributes": native["attributes"],
                    "kind": native["kind"],
                    "token": token,
                    "owner": name,
                }
            )
        parent = row["parent"]
        if (
            inherited
            and parent not in (None, "System.Object", "System.ValueType", "System.Enum")
            and generic_parts(parent) is None
        ):
            output.extend(self.fields(parent))
        return output

    def enum_values(self, name):
        info = self.type_info(name)
        if not info["is_enum"]:
            raise ValueError("所选原版类型不是枚举：" + name)
        fields = {field["id"]: field for field in self.fields(name, False)}
        underlying = next(
            field["type"] for field in fields.values() if field["name"] == "value__"
        )
        fmt = "<" + SCALAR_FORMATS[underlying]
        defaults, size = self.sections["field_defaults"]
        data_start, data_size = self.sections["default_data"]
        result = {}
        for offset in range(defaults, defaults + size, 12):
            field_id, _type_index, index = struct.unpack_from(
                "<3i", self.metadata, offset
            )
            if field_id not in fields or index < 0:
                continue
            if index >= data_size:
                raise ValueError("原版枚举常量超出默认值节")
            if underlying in ("System.Int32", "System.UInt32"):
                value = compressed_uint(
                    self.metadata, data_start + index, data_start + data_size
                )
                if underlying == "System.Int32":
                    value = -(value >> 1) - 1 if value & 1 else value >> 1
            else:
                if index + struct.calcsize(fmt) > data_size:
                    raise ValueError("原版枚举常量超出默认值节")
                value = struct.unpack_from(fmt, self.metadata, data_start + index)[0]
            result[fields[field_id]["name"]] = value
        return result


def table_declarations(roots, lookup):
    """Project declared instance fields and follow their parent and type references."""
    result = {}
    pending = list(roots)
    visited = set(_TABLE_TERMINALS)
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        if name.endswith("[]"):
            pending.append(name[:-2])
            continue
        generic = generic_parts(name)
        if generic is not None:
            pending.extend(generic[1])
            continue
        declaration = lookup(name)
        if declaration is None:
            # A projected or unsupported field may reference a type the reader never selects.
            if name in roots:
                raise ValueError(f"表读取入口类型不能唯一定位：{name}")
            continue
        parent, fields = declaration
        if parent == "System.Enum":
            underlying = next(kind for field, kind, _ in fields if field == "value__")
            if underlying not in SCALAR_FORMATS:
                raise ValueError(f"枚举的原版标量类型不受支持：{name}: {underlying}")
            result[name] = {"e": underlying}
        else:
            result[name] = {"f": fields, "p": parent}
            pending.append(parent)
            pending.extend(kind for _, kind, _ in fields)
    return result


def extract_table_declarations(
    binary_path: Path,
    metadata_path: Path,
    *,
    roots: tuple[str, ...] = TABLE_SCHEMA_ROOTS,
    expected_digests: tuple[str, str] | None = None,
) -> dict:
    binary = binary_path.read_bytes()
    metadata = metadata_path.read_bytes()
    if expected_digests is not None:
        actual = pe_image_sha256_bytes(binary), hashlib.sha256(metadata).hexdigest()
        for path, digest, expected in zip(
            (binary_path, metadata_path), actual, expected_digests, strict=True
        ):
            if digest != expected:
                raise ValueError(
                    f"提取表字段声明失败：本地客户端文件身份不匹配：{path}"
                )
    reader = Il2CppMetadataReader(binary, metadata)
    return table_declarations(roots, reader.table_fields)
