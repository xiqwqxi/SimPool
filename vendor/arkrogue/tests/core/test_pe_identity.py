"""Exercise the PE checksum, certificate and image boundaries."""

import hashlib
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from arkrogue.core.pe_identity import pe_image_sha256, pe_image_sha256_bytes


PE_OFFSET = 64
OPTIONAL_OFFSET = PE_OFFSET + 24
CHECKSUM = OPTIONAL_OFFSET + 64
SECTION = 512
CERTIFICATE = 528


def pe_fixture(*, pe64=True, certificate=b"test-certificate", tail=b""):
    count = 108 if pe64 else 92
    optional_size = count + 4 + 16 * 8
    table = OPTIONAL_OFFSET + optional_size
    security = OPTIONAL_OFFSET + count + 4 + 4 * 8
    img = bytearray(CERTIFICATE)
    img[:2] = b"MZ"
    struct.pack_into("<I", img, 60, PE_OFFSET)
    img[PE_OFFSET : PE_OFFSET + 4] = b"PE\0\0"
    struct.pack_into("<HH", img, PE_OFFSET + 4, 0x8664 if pe64 else 0x14C, 1)
    struct.pack_into("<H", img, PE_OFFSET + 20, optional_size)
    struct.pack_into("<H", img, OPTIONAL_OFFSET, 0x20B if pe64 else 0x10B)
    struct.pack_into("<I", img, OPTIONAL_OFFSET + 60, SECTION)
    struct.pack_into("<I", img, OPTIONAL_OFFSET + count, 16)
    img[table : table + 8] = b".text\0\0\0"
    struct.pack_into("<II", img, table + 16, CERTIFICATE - SECTION, SECTION)
    img[SECTION:CERTIFICATE] = b"image bytes here"
    if certificate:
        struct.pack_into("<II", img, security, CERTIFICATE, len(certificate))
    return img + certificate + tail, security


class PeIdentityTests(TestCase):
    def test_signature_and_checksum_changes_keep_the_same_image_digest(self):
        for pe64 in (False, True):
            with self.subTest(pe64=pe64):
                data, security = pe_fixture(pe64=pe64, tail=b"overlay")
                expected = hashlib.sha256(
                    data[:CHECKSUM]
                    + data[CHECKSUM + 4 : security]
                    + data[security + 8 : CERTIFICATE]
                    + b"overlay"
                ).hexdigest()
                for certificate in (b"new-cert", b"longer replacement cert!", b""):
                    changed, _ = pe_fixture(
                        pe64=pe64, certificate=certificate, tail=b"overlay"
                    )
                    struct.pack_into("<I", changed, CHECKSUM, 0x12345678)
                    self.assertEqual(pe_image_sha256_bytes(bytes(changed)), expected)
                with TemporaryDirectory() as temporary:
                    path = Path(temporary) / "fixture.dll"
                    path.write_bytes(data)
                    self.assertEqual(pe_image_sha256(path), expected)

    def test_code_header_and_trailing_bytes_are_hashed(self):
        data, _ = pe_fixture(tail=b"overlay")
        original = pe_image_sha256_bytes(bytes(data))
        for offset in (SECTION, PE_OFFSET + 8, len(data) - 1):
            with self.subTest(offset=offset):
                changed = bytearray(data)
                changed[offset] ^= 1
                self.assertNotEqual(pe_image_sha256_bytes(bytes(changed)), original)

    def test_absent_security_directory_keeps_hashing_after_checksum(self):
        data, _ = pe_fixture(certificate=b"")
        struct.pack_into("<I", data, OPTIONAL_OFFSET + 108, 4)
        expected = hashlib.sha256(data[:CHECKSUM] + data[CHECKSUM + 4 :])
        self.assertEqual(pe_image_sha256_bytes(bytes(data)), expected.hexdigest())

    def test_rejects_truncation_invalid_headers_and_certificate_overlaps(self):
        data, security = pe_fixture()
        broken_offset = bytearray(data)
        struct.pack_into("<I", broken_offset, 60, len(data) + 1)
        for invalid in (data[:40], data[:-1], b"ZZ" + data[2:], broken_offset):
            with self.assertRaises(ValueError):
                pe_image_sha256_bytes(bytes(invalid))
        for start, length in (
            (CERTIFICATE, len(data)),
            (SECTION, 8),
            (CERTIFICATE + 1, 8),
            (CERTIFICATE, 0),
        ):
            with self.subTest(start=start, length=length):
                invalid = bytearray(data)
                struct.pack_into("<II", invalid, security, start, length)
                with self.assertRaisesRegex(ValueError, "证书表"):
                    pe_image_sha256_bytes(bytes(invalid))
