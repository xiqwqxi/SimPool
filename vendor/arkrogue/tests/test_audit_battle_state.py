import struct
import unittest

from tools.audit_battle_state import audit


def fixture(*, owner=1, parent=41):
    strings = (
        b"\0Torappu.Battle\0Controller\0Replay\0System\0UInt32\0Tick\0time\0logs\0"
    )

    def word(name):
        return strings.index(name + b"\0")

    def entry(name, namespace, ref, outer=-1, members=0):
        return struct.pack(
            "<17i8HII",
            word(name),
            word(namespace),
            ref,
            outer,
            *([0] * 13),
            members,
            0,
            members,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
        )

    tables = {
        6: strings,
        12: struct.pack("<6i4H", word(b"Tick"), owner, 47, 0, -1, 0, 0, 0, 0, 1),
        22: struct.pack("<3i", word(b"time"), 0, 47),
        24: struct.pack("<3i", word(b"logs"), 47, 0),
        40: b"".join(
            (
                entry(b"Controller", b"Torappu.Battle", 41),
                entry(b"Replay", b"", 43, parent, 1),
                entry(b"UInt32", b"System", 47),
            )
        ),
    }
    header = [0xFAB11BAF, 29, 272] + [0] * 65
    body = b""
    for slot, payload in tables.items():
        header[slot : slot + 2] = [272 + len(body), len(payload)]
        body += payload
    return struct.pack("<68I", *header) + body


class BattleStateAuditTests(unittest.TestCase):
    def test_nested_name_signature_and_counts(self):
        result = audit(fixture())
        self.assertEqual(result["type_count"], 3)
        self.assertEqual(result["battle_type_count"], 2)
        self.assertEqual(result["battle_method_count"], 1)
        self.assertEqual(
            result["declarations"],
            {
                "Torappu.Battle.Controller+Replay": {
                    "fields": ["logs"],
                    "methods": ["Tick(time: System.UInt32) -> System.UInt32"],
                }
            },
        )

    def test_custom_pattern_selects_members(self):
        declaration = audit(fixture(), "^tick$")["declarations"][
            "Torappu.Battle.Controller+Replay"
        ]
        self.assertEqual(declaration["fields"], [])
        self.assertEqual(len(declaration["methods"]), 1)
        self.assertFalse(audit(fixture(), "seek")["declarations"])

    def test_invalid_metadata_is_rejected(self):
        unsupported = bytearray(fixture())
        unsupported[4] = 31
        for invalid in (
            b"",
            unsupported,
            fixture()[:-1],
            fixture(owner=0),
            fixture(parent=43),
        ):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                audit(invalid)
