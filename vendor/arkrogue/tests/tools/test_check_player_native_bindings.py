"""Focused checks for native binding owner resolution."""

import sqlite3
import unittest

from tools.check_player_native_bindings import resolve_owner


class OwnerResolutionTests(unittest.TestCase):
    def setUp(self):
        self.database = sqlite3.connect(":memory:")
        self.addCleanup(self.database.close)
        self.database.execute("CREATE TABLE types (image TEXT, full_name TEXT)")

    def test_prefix_requires_unique_owner_before_method_matching(self):
        self.database.executemany(
            "INSERT INTO types VALUES (?, ?)",
            [("Game.dll", "Outer+<Run>d__1"), ("Game.dll", "Outer+<Run>d__6")],
        )
        with self.assertRaisesRegex(ValueError, "2 matching owners"):
            resolve_owner(self.database, "Game", "Outer+<Run>d__*")

    def test_prefix_matches_only_direct_nested_owner(self):
        self.database.executemany(
            "INSERT INTO types VALUES (?, ?)",
            [("Game.dll", "Outer+<Run>d__1"), ("Game.dll", "Outer+<Run>d__1+Inner")],
        )
        self.assertEqual(
            resolve_owner(self.database, "Game", "Outer+<Run>d__*"), "Outer+<Run>d__1"
        )


if __name__ == "__main__":
    unittest.main()
