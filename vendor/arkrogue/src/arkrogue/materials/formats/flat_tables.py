"""Read the original FlatBuffer layouts used by catalog and resource planning."""

import struct
from functools import lru_cache

from arkrogue.materials.formats.table_schema import resolve_table_schema


SCALARS = {
    "System.Boolean": "?",
    "System.Byte": "B",
    "System.SByte": "b",
    "System.Int16": "h",
    "System.UInt16": "H",
    "System.Int32": "i",
    "System.UInt32": "I",
    "System.Int64": "q",
    "System.UInt64": "Q",
    "System.Single": "f",
    "System.Double": "d",
    "System.Char": "H",
}


@lru_cache(maxsize=1024)
def generic_parts(name):
    if "<" not in name or not name.endswith(">"):
        return None
    definition, rest = name.split("<", 1)
    arguments, start, depth = [], 0, 0
    for i, char in enumerate(rest[:-1]):
        depth += (char == "<") - (char == ">")
        if char == "," and depth == 0:
            arguments.append(rest[start:i].strip())
            start = i + 1
    arguments.append(rest[start:-1].strip())
    return definition, tuple(arguments)


@lru_cache(maxsize=None)
def _scalar(fmt):
    return struct.Struct("<" + fmt)


class FlatTableReader:
    def __init__(self, payload, schema_or_metadata_sha256):
        self.data = payload
        self.schema = resolve_table_schema(schema_or_metadata_sha256)
        self.metadata_sha256 = self.schema.metadata_sha256
        self.visited_types = set()
        self.objects = 0
        self.absent_fields = 0
        self.defaulted_scalars = 0
        self._fields = {}

    def unpack(self, fmt, position):
        reader = _scalar(fmt)
        size = reader.size
        if position < 0 or position + size > len(self.data):
            raise ValueError(f"Read exceeds FlatBuffer bounds: {position}+{size}")
        return reader.unpack_from(self.data, position)[0]

    def indirect(self, position):
        result = position + self.unpack("I", position)
        if result < 0 or result >= len(self.data):
            raise ValueError(f"Relative offset exceeds FlatBuffer bounds: {position}")
        return result

    def field(self, table, index):
        vtable = table - self.unpack("i", table)
        size, object_size = self.unpack("H", vtable), self.unpack("H", vtable + 2)
        if (
            size < 4
            or size % 2
            or vtable + size > len(self.data)
            or table + object_size > len(self.data)
        ):
            raise ValueError(f"Invalid FlatBuffer table at {table}")
        if 4 + index * 2 >= size:
            return None
        relative = self.unpack("H", vtable + 4 + index * 2)
        if not relative:
            return None
        if relative >= object_size:
            raise ValueError(f"Table field {index} exceeds object size at {table}")
        return table + relative

    def close(self):
        """Retain the existing reader lifecycle for callers."""

    def type_info(self, name):
        return self.schema.type_info(name)

    def fields(self, name):
        if name not in self._fields:
            parent = self.type_info(name)["parent"]
            fields = self.schema.fields(name)
            if parent not in (None, "System.Object", "System.ValueType", "System.Enum"):
                fields += tuple(self.fields(parent))
            self._fields[name] = fields
        return self._fields[name]

    def _key_vector(self, root_type, vector_field, key_field):
        root = self.indirect(0)
        if vector_field is None:
            position = self.field(root, 0)
            element = (
                "System.Collections.Generic.KeyValuePair`2<System.String, "
                + root_type
                + ">"
            )
        else:
            index, field = self._named_field(root_type, vector_field)
            position = self.field(root, index)
            vector_type = field["type"]
            if vector_type.endswith("[]"):
                element = vector_type[:-2]
            else:
                definition, arguments = generic_parts(vector_type)
                if definition in (
                    "System.Collections.Generic.Dictionary`2",
                    "Torappu.ListDict`2",
                ):
                    element = (
                        "System.Collections.Generic.KeyValuePair`2<"
                        + ", ".join(arguments)
                        + ">"
                    )
                else:
                    element = arguments[0]
        if element.startswith("System.Collections.Generic.KeyValuePair`2<"):
            key_type = generic_parts(element)[1][0]
            key_index = 0
            if key_field != "key":
                raise ValueError("Dictionary entries are indexed by their key")
        else:
            key_index, field = self._named_field(element, key_field)
            key_type = field["type"]
        if position is None:
            return 0, 0, element, key_index, key_type
        vector = self.indirect(position)
        count = self.unpack("I", vector)
        if vector + 4 + count * 4 > len(self.data):
            raise ValueError("Key vector exceeds FlatBuffer bounds")
        return vector, count, element, key_index, key_type

    def iter_key_offsets(self, root_type, vector_field, key_field):
        vector, count, _, key_index, key_type = self._key_vector(
            root_type, vector_field, key_field
        )
        for ordinal in range(count):
            offset = vector + 4 + ordinal * 4
            key = self.value(
                self.field(self.indirect(offset), key_index), key_type, key_field
            )
            yield key, offset

    def _named_field(self, type_name, name):
        for index, field in enumerate(self.fields(type_name)):
            if field["name"] == name:
                return index, field
        raise ValueError(f"FlatBuffer 类型 {type_name} 缺少字段 {name}")

    def key_offsets(self, root_type, vector_field, key_field):
        _, _, element, _, _ = self._key_vector(root_type, vector_field, key_field)
        offsets = {}
        for key, offset in self.iter_key_offsets(root_type, vector_field, key_field):
            if key is not None:
                offsets.setdefault(key, offset)
        return offsets, element

    def read_entry_by_key(
        self, root_type, vector_field, key_field, target_key, *, sorted_keys=False
    ):
        vector, count, element, key_index, key_type = self._key_vector(
            root_type, vector_field, key_field
        )
        if sorted_keys:
            left, right = 0, count
            while left < right:
                middle = (left + right) // 2
                offset = vector + 4 + middle * 4
                key = self.value(
                    self.field(self.indirect(offset), key_index), key_type, key_field
                )
                if key is None:
                    break
                if key == target_key:
                    return self.value(offset, element, str(target_key))
                if key < target_key:
                    left = middle + 1
                else:
                    right = middle
            else:
                return None
        for key, offset in self.iter_key_offsets(root_type, vector_field, key_field):
            if key is not None and key == target_key:
                return self.value(offset, element, str(target_key))
        return None

    def value(self, position, name, path):
        if name == "System.Int16[,]":
            if position is None:
                return None
            # FlatStoreUtil.Unpack2DShortArray (43602): rows, columns, short vector.
            table = self.indirect(position)
            rows = self.value(self.field(table, 0), "System.Int32", path + ".rows")
            columns = self.value(
                self.field(table, 1), "System.Int32", path + ".columns"
            )
            data = self.value(self.field(table, 2), "System.Int16[]", path + ".data")
            if not 0 < rows <= 512 or not 0 < columns <= 512:
                raise ValueError(f"地图尺寸无效：{path}")
            if data is None or len(data) != rows * columns:
                raise ValueError(f"地图格数与尺寸不符：{path}")
            return [data[i * columns : (i + 1) * columns] for i in range(rows)]
        scalar = SCALARS.get(name)
        if (
            scalar is None
            and generic_parts(name) is None
            and not name.endswith("[]")
            and name != "System.String"
        ):
            enum = self.type_info(name)["enum"]
            if enum is not None:
                self.visited_types.add(name)
                scalar = SCALARS[enum]
        if position is None:
            self.absent_fields += 1
            if scalar is not None:
                self.defaulted_scalars += 1
                return _scalar(scalar).unpack(bytes(_scalar(scalar).size))[0]
            return None
        if scalar is not None:
            return self.unpack(scalar, position)
        if name == "System.String":
            target = self.indirect(position)
            length = self.unpack("I", target)
            if (
                target + 4 + length >= len(self.data)
                or self.data[target + 4 + length] != 0
            ):
                raise ValueError(
                    f"String exceeds bounds or has no terminator at {path}"
                )
            return bytes(self.data[target + 4 : target + 4 + length]).decode("utf-8")
        if name.endswith("[]"):
            return self.vector(position, name[:-2], path)
        generic = generic_parts(name)
        if generic:
            definition, arguments = generic
            if definition in (
                "System.Collections.Generic.List`1",
                "System.Collections.Generic.HashSet`1",
            ):
                return self.vector(position, arguments[0], path)
            if definition in (
                "System.Collections.Generic.Dictionary`2",
                "Torappu.ListDict`2",
            ):
                return self.dictionary(position, arguments, path)
            if definition == "System.Nullable`1":
                return self.value(position, arguments[0], path)
            if definition == "System.Collections.Generic.KeyValuePair`2":
                table = self.indirect(position)
                return {
                    "key": self.value(
                        self.field(table, 0), arguments[0], path + ".key"
                    ),
                    "value": self.value(
                        self.field(table, 1), arguments[1], path + ".value"
                    ),
                }
            if definition == "Torappu.Undefinable`1":
                table = self.indirect(position)
                return {
                    "m_defined": self.value(
                        self.field(table, 0), "System.Boolean", path + ".m_defined"
                    ),
                    "m_value": self.value(
                        self.field(table, 1), arguments[0], path + ".m_value"
                    ),
                }
            raise ValueError(f"Unsupported constructed type at {path}: {name}")
        info = self.type_info(name)
        self.visited_types.add(name)
        if info["parent"] and generic_parts(info["parent"]):
            return self.value(position, info["parent"], path)
        return self.object(self.indirect(position), name, path)

    def object(self, table, name, path, include=None):
        self.visited_types.add(name)
        self.objects += 1
        result = {}
        for index, field in enumerate(self.fields(name)):
            if include is None or field["name"] in include:
                result[field["name"]] = self.value(
                    self.field(table, index), field["type"], path + "." + field["name"]
                )
        return result

    def vector(self, position, element, path):
        vector = self.indirect(position)
        count = self.unpack("I", vector)
        scalar = SCALARS.get(element)
        if (
            scalar is None
            and not element.endswith("[]")
            and generic_parts(element) is None
            and element != "System.String"
        ):
            enum = self.type_info(element)["enum"]
            if enum is not None:
                scalar = SCALARS[enum]
        width = _scalar(scalar).size if scalar else 4
        if vector + 4 + count * width > len(self.data):
            raise ValueError(f"Vector exceeds bounds at {path}")
        return [
            self.value(vector + 4 + i * width, element, f"{path}[{i}]")
            for i in range(count)
        ]

    def dictionary(self, position, arguments, path, selected=None):
        vector = self.indirect(position)
        count = self.unpack("I", vector)
        if vector + 4 + count * 4 > len(self.data):
            raise ValueError(f"Dictionary vector exceeds bounds at {path}")
        result = {}
        for i in range(count):
            table = self.indirect(vector + 4 + i * 4)
            key = self.value(self.field(table, 0), arguments[0], path + ".key")
            if selected is not None and key not in selected:
                continue
            if key in result:
                raise ValueError(f"Duplicate dictionary key at {path}: {key}")
            result[key] = self.value(
                self.field(table, 1), arguments[1], f"{path}[{key}]"
            )
        return result

    def selected_topic(self, topic):
        customize = "rl" + topic.removeprefix("rogue_").zfill(2)
        root = self.indirect(0)
        result = {}
        for index, field in enumerate(self.fields("Torappu.RoguelikeTopicTable")):
            position = self.field(root, index)
            if field["name"] in ("topics", "details", "modules"):
                result[field["name"]] = self.dictionary(
                    position, generic_parts(field["type"])[1], field["name"], {topic}
                )
            elif field["name"] == "customizeData":
                result[field["name"]] = self.object(
                    self.indirect(position), field["type"], "customizeData", {customize}
                )
            else:
                result[field["name"]] = self.value(
                    position, field["type"], field["name"]
                )
        return result


def read_level_inputs(
    data, schema_or_metadata_sha256, *, include_map_grid=False, include_schedule=False
):
    """Read the resource fields from an already verified signed LevelData."""
    reader = FlatTableReader(data[128:], schema_or_metadata_sha256)
    unresolved = []
    root = reader.indirect(0)
    fields = reader.fields("Torappu.LevelData")
    selected = {
        "levelId",
        "mapId",
        "bgmEvent",
        "environmentSe",
        "runes",
        "optionalRunes",
        "waves",
        "branches",
        "routes",
        "globalBuffs",
        "predefines",
        "hardPredefines",
        "operaConfig",
        "cameraPlugin",
    }
    if include_schedule:
        selected.add("extraRoutes")
    values = {}
    for index, field in enumerate(fields):
        if field["name"] not in selected:
            continue
        try:
            values[field["name"]] = reader.value(
                reader.field(root, index),
                field["type"],
                "level." + field["name"],
            )
        except ValueError as error:
            unresolved.append({"field": field["name"], "reason": str(error)})
    options_index = next(
        i for i, field in enumerate(fields) if field["name"] == "options"
    )
    position = reader.field(root, options_index)
    option_fields = {
        "isHardTrainingLevel",
        "isPredefinedCardsSelectable",
        "configBlackBoard",
    }
    options = {}
    if position is not None:
        try:
            options = reader.object(
                reader.indirect(position),
                "Torappu.LevelData+Options",
                "level.options",
                option_fields,
            )
        except ValueError as error:
            unresolved.append({"field": "options", "reason": str(error)})
    values["config_blackboard"] = options.pop("configBlackBoard", None)
    values["predefined_card_options"] = options
    map_index = next(i for i, field in enumerate(fields) if field["name"] == "mapData")
    map_table = reader.indirect(reader.field(root, map_index))
    map_fields = reader.fields("Torappu.MapData")
    map_fields_to_read = {"tags", "effects", "layerRects"}
    if include_map_grid:
        map_fields_to_read.add("map")
    values["mapData"] = reader.object(
        map_table,
        "Torappu.MapData",
        "level.mapData",
        map_fields_to_read,
    )
    tiles_index = next(
        i for i, field in enumerate(map_fields) if field["name"] == "tiles"
    )
    position = reader.field(map_table, tiles_index)
    tiles_vector = reader.indirect(position)
    tile_count = reader.unpack("I", tiles_vector)
    if tiles_vector + 4 + tile_count * 4 > len(reader.data):
        raise ValueError("Tile vector exceeds LevelData payload bounds")
    values["tiles"] = []
    for ordinal in range(tile_count):
        table = reader.indirect(tiles_vector + 4 + ordinal * 4)
        values["tiles"].append(
            reader.object(
                table,
                "Torappu.TileData",
                f"tiles[{ordinal}]",
                {"tileKey", "effects"},
            )
        )
    db_index = next(
        i for i, field in enumerate(fields) if field["name"] == "enemyDbRefs"
    )
    position = reader.field(root, db_index)
    values["enemy_db_references"] = []
    if position is not None:
        vector = reader.indirect(position)
        count = reader.unpack("I", vector)
        if vector + 4 + count * 4 > len(reader.data):
            raise ValueError("Enemy reference vector exceeds LevelData payload bounds")
        for ordinal in range(count):
            table = reader.indirect(vector + 4 + ordinal * 4)
            entry = reader.object(
                table,
                "Torappu.LevelData+EnemyDataDbReference",
                f"enemyDbRefs[{ordinal}]",
                {"id", "level", "useDb"},
            )
            overwritten = reader.field(table, 3)
            entry["overwritten_data_present"] = overwritten is not None
            if overwritten is not None:
                overwritten_table = reader.indirect(overwritten)
                entry["overwritten_resource_fields"] = reader.object(
                    overwritten_table,
                    "Torappu.EnemyDatabase+EnemyData",
                    f"enemyDbRefs[{ordinal}].overwrittenData",
                    {"prefabKey", "skills", "talentBlackboard", "levelType"},
                )
            values["enemy_db_references"].append(entry)
    if include_schedule:
        position = reader.field(
            root,
            next(i for i, field in enumerate(fields) if field["name"] == "enemies"),
        )
        values["legacy_enemies"] = []
        if position is not None:
            vector = reader.indirect(position)
            count = reader.unpack("I", vector)
            if vector + 4 + count * 4 > len(reader.data):
                raise ValueError("Legacy enemy vector exceeds LevelData payload bounds")
            for ordinal in range(count):
                values["legacy_enemies"].append(
                    reader.object(
                        reader.indirect(vector + 4 + ordinal * 4),
                        "Torappu.LevelData+EnemyData",
                        f"enemies[{ordinal}]",
                        {"key", "alias", "levelType", "talentBlackboard", "skills"},
                    )
                )
    return {
        "resource_references": values,
        "unparsed_selected_fields": unresolved,
    }
