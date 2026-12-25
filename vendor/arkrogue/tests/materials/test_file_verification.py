"""Check that batches avoid SQLite lookups while changed files are rehashed."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from arkrogue.materials.verification import FileVerifier


class FileVerificationTests(unittest.TestCase):
    def test_batch_cache_reuses_only_unchanged_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "materials" / "first"
            second = first.with_name("second")
            first.parent.mkdir()
            for path in (first, second):
                path.write_bytes(b"original")
            expected = hashlib.sha256(b"original").hexdigest()
            with FileVerifier(root) as verifier:
                for path in (first, second):
                    verifier.verify(path, 8, expected)

            with FileVerifier(root) as verifier:
                queries = []
                verifier.connection.set_trace_callback(queries.append)
                for path in (first, second):
                    verifier.verify(path, 8, expected)
                self.assertEqual(
                    verifier.metrics(), {"checked_bytes": 0, "verification_hits": 2}
                )
                self.assertEqual(queries, [])
                replacement = second.with_name("replacement")
                replacement.write_bytes(b"replaced")
                replacement.replace(second)
                with self.assertRaisesRegex(ValueError, "身份不符"):
                    verifier.verify(second, 8, expected)
                self.assertEqual(verifier.checked_bytes, 8)
