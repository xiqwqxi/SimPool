"""Hash PE image content independently of the embedded Authenticode signature."""

import hashlib
import io
import struct
from pathlib import Path
from typing import BinaryIO


def _excluded_ranges(stream: BinaryIO, size: int):
    def read_at(offset, length):
        stream.seek(offset)
        data = stream.read(length)
        if len(data) != length:
            raise ValueError("PE 文件头或节表被截断")
        return data

    dos = read_at(0, 64)
    pe_offset = struct.unpack_from("<i", dos, 60)[0]
    if dos[:2] != b"MZ" or not 64 <= pe_offset <= size - 24:
        raise ValueError("PE 文件的 DOS 头无效")
    header = read_at(pe_offset, 24)
    if header[:4] != b"PE\0\0":
        raise ValueError("PE 文件签名无效")
    sections = struct.unpack_from("<H", header, 6)[0]
    optional_size = struct.unpack_from("<H", header, 20)[0]
    optional_offset = pe_offset + 24
    optional = read_at(optional_offset, optional_size)
    magic = struct.unpack_from("<H", optional)[0] if optional_size >= 2 else 0
    count_offset = {0x10B: 92, 0x20B: 108}.get(magic)
    if count_offset is None or optional_size < count_offset + 4:
        raise ValueError("PE 文件的可选头无效")
    directories = struct.unpack_from("<I", optional, count_offset)[0]
    directory_start = count_offset + 4
    if directories > (optional_size - directory_start) // 8:
        raise ValueError("PE 文件的数据目录越界")

    section_offset = optional_offset + optional_size
    header_size = struct.unpack_from("<I", optional, 60)[0]
    if not section_offset + sections * 40 <= header_size <= size:
        raise ValueError("PE 文件的节表越界")
    image_end = header_size
    section_table = read_at(section_offset, sections * 40)
    for offset in range(0, len(section_table), 40):
        length, start = struct.unpack_from("<II", section_table, offset + 16)
        if length:
            if start < header_size or start + length > size:
                raise ValueError("PE 文件的节数据越界")
            image_end = max(image_end, start + length)

    yield optional_offset + 64, 4
    if directories > 4:
        certificate_directory = directory_start + 4 * 8
        start, length = struct.unpack_from("<II", optional, certificate_directory)
        yield optional_offset + certificate_directory, 8
        if start or length:
            # A certificate must be outside every byte mapped as image data.
            if start < image_end or start % 8 or not 8 <= length <= size - start:
                raise ValueError("PE 文件的证书表越界")
            yield start, length


def _image_sha256(stream: BinaryIO, size: int) -> str:
    digest = hashlib.sha256()
    position = 0
    for start, length in (*_excluded_ranges(stream, size), (size, 0)):
        stream.seek(position)
        remaining = start - position
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValueError("计算 PE 镜像摘要时文件被截断")
            digest.update(block)
            remaining -= len(block)
        position = start + length
    return digest.hexdigest()


def pe_image_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return _image_sha256(stream, stream.seek(0, io.SEEK_END))


def pe_image_sha256_bytes(data: bytes) -> str:
    return _image_sha256(io.BytesIO(data), len(data))
