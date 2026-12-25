"""Compare the Player adapter with verified original PC declarations and method addresses."""

import argparse
from contextlib import ExitStack, closing
from hashlib import file_digest
import json
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from arkrogue.core.client_version import LEGACY_BINARY_SHA256
from arkrogue.core.pe_identity import pe_image_sha256

ROOT = Path(__file__).resolve().parents[1]
BINDINGS = ROOT / "src/arkrogue/player/native/native_bindings.inl"
PROFILE = ROOT / "schemas/player/protocol.json"
ROW = re.compile(r"ARK_(METHOD|HOOK|VALUE)\((.*)\)")
METHOD_ROWS = """
    SELECT m.id, m.token, m.flags, m.parameter_start, m.parameter_count, n.name
    FROM methods m JOIN types t ON t.id = m.owner
    JOIN native_types n ON n.id = m.return_type_index
    WHERE t.image = ? AND t.full_name = ? AND m.name = ?
      AND m.generic_container_index = -1
"""
FIELD_ROWS = """
    SELECT f.name, n.name, o.offset
    FROM fields f JOIN types t ON t.id = f.owner
    JOIN native_types n ON n.id = f.type_index
    JOIN native_field_offsets o ON o.field_id = f.id
    WHERE t.image = ? AND t.full_name = ? AND (n.attributes & 16) = 0
    ORDER BY f.id
"""


def readonly(path):
    return sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)


def definitions():
    for number, line in enumerate(BINDINGS.read_text(encoding="utf-8").splitlines(), 1):
        if not line or line.startswith(("//", "#if", "#endif")):
            continue
        match = ROW.fullmatch(line)
        if not match:
            raise ValueError(f"{BINDINGS.name}:{number}: malformed declaration")
        kind, content = match.groups()
        if kind in ("METHOD", "HOOK"):
            label, content = content.split(", ", 1)
        else:
            label = f"value layout line {number}"
        yield kind, label, json.loads("[" + content + "]")


def resolve_owner(connection, image, owner):
    if not owner.endswith("*"):
        return owner
    prefix = owner[:-1]
    if "+" not in prefix or "*" in prefix:
        raise ValueError(f"invalid nested type prefix {owner}")
    matches = [
        name
        for (name,) in connection.execute(
            "SELECT full_name FROM types WHERE image = ? AND substr(full_name, 1, ?) = ?",
            (image + ".dll", len(prefix), prefix),
        )
        if "+" not in name[len(prefix) :]
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{image}:{owner} has {len(matches)} matching owners: {matches}"
        )
    return matches[0]


def check_method(connection, row):
    image, owner, name, is_static, result, parameters = row
    owner = resolve_owner(connection, image, owner)
    matches = []
    for method_id, token, flags, first, count, actual_result in connection.execute(
        METHOD_ROWS, (image + ".dll", owner, name)
    ):
        actual_parameters = ",".join(
            value
            for (value,) in connection.execute(
                """SELECT n.name FROM parameters p JOIN native_types n ON n.id = p.type_index
                   WHERE p.id >= ? AND p.id < ? ORDER BY p.id""",
                (first, first + count),
            )
        )
        if (bool(flags & 16), actual_result, actual_parameters) == (
            is_static,
            result,
            parameters,
        ):
            matches.append((method_id, token))
    if len(matches) != 1:
        raise ValueError(
            f"{image}:{owner}.{name} has {len(matches)} matching signatures"
        )
    return owner, *matches[0]


def check_layout(connection, row):
    image, owner, _size, _alignment, fields = row
    actual = ",".join(
        f"{name}:{type_name}:{offset}"
        for name, type_name, offset in connection.execute(
            FIELD_ROWS, (image + ".dll", owner)
        )
    )
    if actual != fields:
        raise ValueError(f"{owner}: expected fields {fields}, found {actual}")


def check(declarations, methods=None, *, binary=None):
    profile = json.loads(PROFILE.read_bytes())["runtime_profile"]
    metadata_digest = profile["metadata_sha256"]
    binary_digest = LEGACY_BINARY_SHA256
    if binary is not None:
        if pe_image_sha256(binary) != profile["binary_pe_sha256"]:
            raise ValueError(
                f"GameAssembly PE image SHA-256 differs from {profile['profile_id']}"
            )
        with binary.open("rb") as source:
            binary_digest = file_digest(source, "sha256").hexdigest()
    counts = {"METHOD": 0, "HOOK": 0, "VALUE": 0}
    audit = []
    with ExitStack() as stack:
        metadata = stack.enter_context(closing(readonly(declarations)))
        native = stack.enter_context(closing(readonly(methods))) if methods else None
        if metadata.execute("SELECT sha256 FROM source").fetchall() != [
            (metadata_digest,)
        ]:
            raise ValueError(
                f"declarations.sqlite identity differs from {profile['profile_id']}"
            )
        if native and native.execute(
            "SELECT binary_sha256,metadata_sha256 FROM source"
        ).fetchall() != [(binary_digest, metadata_digest)]:
            raise ValueError(
                f"methods.sqlite identity differs from {profile['profile_id']}"
            )
        for kind, label, row in definitions():
            try:
                if kind == "VALUE":
                    check_layout(metadata, row)
                else:
                    owner, method_id, token = check_method(metadata, row)
                    if native and kind == "HOOK":
                        matches = native.execute(
                            "SELECT module, token, type_name, name, address, section "
                            "FROM methods WHERE id = ?",
                            (method_id,),
                        ).fetchall()
                        if len(matches) != 1:
                            raise ValueError(
                                f"native method id {method_id} has {len(matches)} rows"
                            )
                        (
                            module,
                            native_token,
                            native_owner,
                            native_name,
                            address,
                            section,
                        ) = matches[0]
                        if (module, native_token, native_owner, native_name) != (
                            row[0] + ".dll",
                            token,
                            owner,
                            row[2],
                        ) or not address:
                            raise ValueError(
                                f"native method id {method_id} differs: {matches[0]}"
                            )
                        audit.append(
                            f"{label}: token={token:#010x} address={address:#x} section={section}"
                        )
            except ValueError as error:
                raise ValueError(f"{label}: {error}") from error
            counts[kind] += 1
    return counts, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--declarations", required=True, type=Path)
    parser.add_argument(
        "--binary", type=Path, help="verify the supplied GameAssembly PE image SHA-256"
    )
    parser.add_argument(
        "--methods",
        type=Path,
        help="audit resolved hook addresses using methods.sqlite",
    )
    args = parser.parse_args()
    try:
        counts, audit = check(args.declarations, args.methods, binary=args.binary)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Player native bindings: {error}\n")
    for line in audit:
        print(line)
    print(
        f"Player native bindings: {counts['METHOD']} methods, {counts['HOOK']} hooks, "
        f"{counts['VALUE']} value layouts match the fixed declarations"
    )


if __name__ == "__main__":
    main()
