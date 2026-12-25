"""Read local IL2CPP v29 metadata to review battle replay and state APIs."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from struct import Struct

# Per-table offsets in the v29 header, and the corresponding on-disk layouts.
HEADER = Struct("<68I")
TYPE = Struct("<17i8HII")
METHOD = Struct("<6i4H")
FIELD = Struct("<3i")
PARAMETER = Struct("<3i")
SCOPES = ("Torappu.Battle.", "Torappu.AIRL.", "Torappu.CETest.", "Torappu.Lua.LuaAIRL")
CANDIDATES = (
    r"snapshot|replay|journal|rollback|rewind|seek|fork|clone|duplicate|deepcopy|"
    r"savegame|savebattle|savestate|loadstate|restorestate|restoregame|restartgame|"
    r"battleplayerdata|battlesavedata|manualframetick|airlbridge|airlsamplemgr"
)


def audit(data: bytes, pattern: str = CANDIDATES) -> dict:
    """Return declarations, never an automatic verdict on snapshot support."""
    if len(data) < HEADER.size:
        raise ValueError("Truncated metadata header")
    header = HEADER.unpack_from(data)
    if header[:3] != (0xFAB11BAF, 29, HEADER.size):
        raise ValueError("Expected IL2CPP metadata v29 with a 272-byte header")
    match = re.compile(pattern, re.IGNORECASE).search

    def table(index: int, size: int) -> memoryview:
        start, length = header[index : index + 2]
        if start < HEADER.size or start + length > len(data) or length % size:
            raise ValueError(f"Invalid metadata table at header index {index}")
        return memoryview(data)[start : start + length]

    strings = table(6, 1)
    methods = table(12, METHOD.size)
    parameters = table(22, PARAMETER.size)
    fields = table(24, FIELD.size)
    types = list(TYPE.iter_unpack(table(40, TYPE.size)))

    def string(index: int) -> str:
        if not 0 <= index < len(strings):
            raise ValueError("Invalid metadata string index")
        start = header[6] + index
        stop = data.find(b"\0", start, header[6] + len(strings))
        if stop < 0:
            raise ValueError("Unterminated metadata string")
        return data[start:stop].decode("utf-8")

    def records(source, layout, first, count):
        if not count:
            return
        if first < 0 or (first + count) * layout.size > len(source):
            raise ValueError("Invalid metadata member range")
        yield from layout.iter_unpack(
            source[first * layout.size : (first + count) * layout.size]
        )

    # The declaring type points to a by-value type index, not a row number.
    by_value = {row[2]: i for i, row in enumerate(types)}

    def qualified(index: int) -> str:
        path = []
        seen = set()
        while index not in seen:
            seen.add(index)
            row = types[index]
            path.append(string(row[0]))
            if row[3] == -1:
                namespace = string(row[1])
                return (namespace + "." if namespace else "") + "+".join(reversed(path))
            if row[3] not in by_value:
                raise ValueError("Unknown metadata declaring type")
            index = by_value[row[3]]
        raise ValueError("Recursive metadata declaring type")

    names = [qualified(i) for i in range(len(types))]

    def type_name(index: int) -> str:
        # Generic, array and by-ref descriptors may require a binary-specific lookup.
        return names[by_value[index]] if index in by_value else "?"

    hits = {}
    battle_types = battle_methods = 0
    for i, name in enumerate(names):
        if not name.startswith(SCOPES):
            continue
        row = types[i]
        if name.startswith(SCOPES[0]):
            battle_types += 1
            battle_methods += row[17]
        all_members = bool(match(name))
        selected = []
        for m in records(methods, METHOD, row[9], row[17]):
            if m[1] != i:
                raise ValueError("Method belongs to a different metadata type")
            member = string(m[0])
            if all_members or match(member):
                args = [
                    f"{string(p[0])}: {type_name(p[2])}"
                    for p in records(parameters, PARAMETER, m[3], m[9])
                ]
                selected.append(f"{member}({', '.join(args)}) -> {type_name(m[2])}")
        selected_fields = []
        for field in records(fields, FIELD, row[8], row[19]):
            key = string(field[0])
            if "__Hotfix" not in key and (all_members or match(key)):
                selected_fields.append(key)
        if all_members or selected or selected_fields:
            hits[name] = {"fields": selected_fields, "methods": selected}
    return {
        "metadata_sha256": hashlib.sha256(data).hexdigest(),
        "version": header[1],
        "type_count": len(types),
        "battle_type_count": battle_types,
        "battle_method_count": battle_methods,
        "pattern": pattern,
        "scopes": list(SCOPES),
        "declarations": hits,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "metadata", type=Path, help="Path to a local copy of global-metadata.dat"
    )
    parser.add_argument(
        "--match", default=CANDIDATES, help="Regex for type or member names"
    )
    args = parser.parse_args()
    try:
        result = audit(args.metadata.read_bytes(), args.match)
    except (OSError, ValueError, re.error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
