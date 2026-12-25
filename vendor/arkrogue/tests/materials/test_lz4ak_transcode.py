"""Exercise the native UnityFS fast path without external game files."""

import ctypes
import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from arkrogue.materials.formats.unity_reader import (
    inspect_unityfs_camera,
    locate_native_lz4ak,
    transcode_unityfs_batch,
)


def literal_block(data, *, arknights=False):
    size = len(data)
    token = min(size, 15)
    header = bytes([token if arknights else token << 4])
    if size >= 15:
        repeats, tail = divmod(size - 15, 255)
        header += b"\xff" * repeats + bytes([tail])
    return header + data


def align(data):
    return data + bytes(-len(data) % 16)


def bundle(class_id=1, *, resource=b"uncompressed data", serialized_padding=0):
    metadata = (
        b"2021.3.39f1\0" + struct.pack("<i?ii", 19, False, 1, class_id) + bytes(19)
    )
    size = 48 + len(metadata) + serialized_padding
    serialized = (
        struct.pack(">IIII4xIQQQ", 0, 0, 22, 0, len(metadata), size, size, 0)
        + metadata
        + bytes(serialized_padding)
    )
    compressed = literal_block(serialized, arknights=True)
    info = (
        bytes(16)
        + struct.pack(
            ">IIIHIIHI",
            2,
            len(serialized),
            len(compressed),
            4,
            len(resource),
            len(resource),
            0,
            2,
        )
        + struct.pack(">QQI", 0, len(serialized), 4)
        + b"fixture.assets\0"
        + struct.pack(">QQI", len(serialized), len(resource), 0)
        + b"fixture.resource\0"
    )
    encoded_info = literal_block(info)
    leading = b"UnityFS\0" + struct.pack(">I", 8) + b"5.x.x\0" + b"2021.3.39f1\0"
    header = struct.pack(">QIII", 0, len(encoded_info), len(info), 0x243)
    body = align(align(leading + header) + encoded_info) + compressed + resource
    data = (
        body[: len(leading)] + struct.pack(">Q", len(body)) + body[len(leading) + 8 :]
    )
    return data, serialized, resource


class NativeTranscodeTests(unittest.TestCase):
    def setUp(self):
        path = locate_native_lz4ak()
        if path is None:
            self.skipTest("Rust UnityFS converter has not been built")
        self.lib = ctypes.CDLL(str(path))
        if not hasattr(self.lib, "unityfs_transcode_batch"):
            self.skipTest("Installed decoder predates the UnityFS fast path")
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.directory = Path(tmp)

    def test_old_export_translates_a_match_and_rejects_truncation(self):
        decode = self.lib.lz4ak_fix_inplace
        decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
        raw = bytes([0x01]) + b"x\0\1" + bytes([0x05]) + b"abcde"
        buffer = ctypes.create_string_buffer(raw)
        self.assertEqual(decode(buffer, len(raw), 10), 0)
        self.assertEqual(buffer.raw[:-1], b"\x10x\x01\0\x50abcde")
        self.assertLess(
            decode(ctypes.create_string_buffer(raw[:-1]), len(raw) - 1, 10), 0
        )

    def test_batch_translates_mixed_blocks_and_preserves_directory_alignment(self):
        data, serialized, resource = bundle()
        source, target = self.directory / "泽.ab", self.directory / "standard.ab"
        source.write_bytes(data)
        self.assertEqual(inspect_unityfs_camera(source), (False, True))
        (result,) = transcode_unityfs_batch(
            [
                (
                    source,
                    target,
                    len(data),
                    hashlib.md5(data, usedforsecurity=False).hexdigest(),
                )
            ]
        )
        expected_sha = hashlib.sha256(data).hexdigest()
        self.assertEqual(result["source_sha256"], expected_sha)
        result_data = target.read_bytes()
        self.assertEqual(result["output_bytes"], len(result_data))
        self.assertEqual(
            result["output_sha256"], hashlib.sha256(result_data).hexdigest()
        )
        leading = len(b"UnityFS\0") + 4 + len(b"5.x.x\0" + b"2021.3.39f1\0")
        size, compressed, expanded, flags = struct.unpack_from(
            ">QIII", result_data, leading
        )
        self.assertEqual((size, compressed, flags), (len(result_data), expanded, 0x240))
        start = (leading + 20 + 15) & ~15
        self.assertEqual(struct.unpack_from(">H", result_data, start + 28)[0], 2)
        blocks_start = (start + expanded + 15) & ~15
        self.assertEqual(
            result_data[blocks_start:], literal_block(serialized) + resource
        )
        second = self.directory / "stable.ab"
        (unchanged,) = transcode_unityfs_batch([(target, second, size, None)])
        self.assertEqual(unchanged["kind"], "unchanged")
        self.assertEqual(second.read_bytes(), result_data)

    def test_camera_falls_back_and_invalid_inputs_do_not_publish(self):
        data, _, _ = bundle(20)
        source, target = self.directory / "camera.ab", self.directory / "target.ab"
        source.write_bytes(data)
        self.assertEqual(inspect_unityfs_camera(source), (True, True))
        self.assertEqual(
            transcode_unityfs_batch([(source, target, len(data), None)]), [None]
        )
        for size, md5 in ((len(data) + 1, None), (len(data), "0" * 32)):
            with self.assertRaisesRegex(ValueError, "MD5"):
                transcode_unityfs_batch([(source, target, size, md5)])
        source.write_bytes(data[:-3])
        with self.assertRaises(ValueError):
            transcode_unityfs_batch([(source, target, len(data) - 3, None)])
        self.assertFalse(target.exists())

    def test_parallel_jobs_and_non_unityfs_header(self):
        data, _, _ = bundle()
        jobs = []
        for index in range(8):
            source = self.directory / f"{index}.ab"
            target = self.directory / f"{index}.converted"
            source.write_bytes(data if index % 2 else b"x" * 320)
            jobs.append((source, target, None, None))
        results = transcode_unityfs_batch(jobs)
        for index, (result, job) in enumerate(zip(results, jobs, strict=True)):
            if index % 2:
                self.assertEqual(
                    result["source_sha256"], hashlib.sha256(data).hexdigest()
                )
                self.assertTrue(job[1].is_file())
            else:
                self.assertIsNone(result)
                self.assertFalse(job[1].exists())
                self.assertEqual(inspect_unityfs_camera(job[0]), (False, False))
        source, target, _, _ = jobs[0]
        with self.assertRaisesRegex(ValueError, "MD5 格式"):
            transcode_unityfs_batch([(source, target, None, "é" * 32)])

    def test_large_serialized_block_retries_with_serial_working_space(self):
        data, _, _ = bundle(serialized_padding=1200 * 1024)
        source, target = self.directory / "large.ab", self.directory / "large.converted"
        source.write_bytes(data)
        (result,) = transcode_unityfs_batch([(source, target, len(data), None)])
        self.assertEqual(result["kind"], "unityfs")
        self.assertEqual(result["source_sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(
            result["output_sha256"], hashlib.sha256(target.read_bytes()).hexdigest()
        )
