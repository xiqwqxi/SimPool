"""Read and index the verified original resource manifest."""

import hashlib
import sqlite3
import struct


class ResourceIndex:
    def __init__(self, path):
        self.path = path.resolve(strict=True)
        self.data = self.path.read_bytes()
        self.payload_start = 128
        if len(self.data) < self.payload_start + 4:
            raise ValueError(
                "Resource index is shorter than its prefix and root offset"
            )
        self.root = self.indirect(self.payload_start)

    def require(self, offset, size):
        if offset < self.payload_start or size < 0 or offset > len(self.data) - size:
            raise ValueError(
                f"Index field exceeds payload bounds at {offset:#x}, size {size}"
            )

    def scalar(self, offset, format_code):
        size = struct.calcsize(format_code)
        self.require(offset, size)
        return struct.unpack_from(format_code, self.data, offset)[0]

    def indirect(self, offset):
        target = offset + self.scalar(offset, "<I")
        self.require(target, 4)
        return target

    def field(self, table, index):
        vtable = table - self.scalar(table, "<i")
        size = self.scalar(vtable, "<H")
        object_size = self.scalar(vtable + 2, "<H")
        if size < 4 or size % 2 or object_size < 4:
            raise ValueError(f"Invalid FlatBuffers table header at {table:#x}")
        self.require(vtable, size)
        self.require(table, object_size)
        slot = 4 + index * 2
        relative = self.scalar(vtable + slot, "<H") if slot < size else 0
        if relative == 0:
            return None
        if relative < 4 or relative > object_size - 4:
            raise ValueError(f"Invalid table field offset at {table:#x}, slot {index}")
        return table + relative

    def integer(self, table, index):
        location = self.field(table, index)
        return self.scalar(location, "<i") if location is not None else 0

    def string(self, table, index):
        location = self.field(table, index)
        if location is None:
            return None
        target = self.indirect(location)
        count = self.scalar(target, "<I")
        self.require(target + 4, count + 1)
        if self.data[target + 4 + count] != 0:
            raise ValueError(f"FlatBuffers string lacks its terminator at {target:#x}")
        return self.data[target + 4 : target + 4 + count].decode("utf-8")

    def vector(self, table, index):
        location = self.field(table, index)
        if location is None:
            return 0, 0
        target = self.indirect(location)
        count = self.scalar(target, "<I")
        self.require(target + 4, count * 4)
        return target + 4, count

    def table_vector(self, table, index):
        start, count = self.vector(table, index)
        for ordinal in range(count):
            yield ordinal, self.indirect(start + ordinal * 4)


def build_resource_index_db(index_path, output):
    index = ResourceIndex(index_path)
    if output.exists():
        raise FileExistsError(f"Refusing to replace resource index evidence: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(output)
    try:
        connection.executescript(
            """
            PRAGMA foreign_keys=ON;
            CREATE TABLE source(path TEXT,sha256 TEXT,bytes INTEGER,payload_offset INTEGER,
                                prefix_sha256 TEXT,signature_verified INTEGER);
            CREATE TABLE bundles(id INTEGER PRIMARY KEY,name TEXT NOT NULL UNIQUE,
                                 props INTEGER,scc_index INTEGER);
            CREATE TABLE dependencies(bundle_id INTEGER REFERENCES bundles(id),ordinal INTEGER,
                                      dependency_id INTEGER REFERENCES bundles(id));
            CREATE TABLE assets(id INTEGER PRIMARY KEY,logical_name TEXT NOT NULL,
                                bundle_id INTEGER REFERENCES bundles(id),object_name TEXT,
                                original_path TEXT);
        """
        )
        connection.execute(
            "INSERT INTO source VALUES(?,?,?,?,?,?)",
            (
                str(index.path),
                hashlib.sha256(index.data).hexdigest(),
                len(index.data),
                index.payload_start,
                hashlib.sha256(index.data[: index.payload_start]).hexdigest(),
                0,
            ),
        )
        tables = list(index.table_vector(index.root, 1))
        for ordinal, table in tables:
            name = index.string(table, 0)
            if not name:
                raise ValueError(f"Bundle {ordinal} has no name")
            connection.execute(
                "INSERT INTO bundles VALUES(?,?,?,?)",
                (
                    ordinal,
                    name,
                    index.integer(table, 1),
                    index.integer(table, 2),
                ),
            )
        for ordinal, table in tables:
            vector, count = index.vector(table, 3)
            connection.executemany(
                "INSERT INTO dependencies VALUES(?,?,?)",
                (
                    (ordinal, n, index.scalar(vector + n * 4, "<i"))
                    for n in range(count)
                ),
            )
        asset_count = 0
        for ordinal, table in index.table_vector(index.root, 2):
            logical_name = index.string(table, 0)
            if not logical_name:
                raise ValueError(f"Asset {ordinal} has no logical name")
            connection.execute(
                "INSERT INTO assets VALUES(?,?,?,?,?)",
                (
                    ordinal,
                    logical_name,
                    index.integer(table, 1),
                    index.string(table, 2),
                    index.string(table, 3),
                ),
            )
            asset_count += 1
        connection.executescript(
            """
            CREATE INDEX assets_logical_name ON assets(logical_name);
            CREATE INDEX assets_bundle ON assets(bundle_id);
            CREATE INDEX dependencies_bundle ON dependencies(bundle_id);
        """
        )
        connection.commit()
    except BaseException:
        connection.close()
        output.unlink(missing_ok=True)
        raise
    finally:
        connection.close()
