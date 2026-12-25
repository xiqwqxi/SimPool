"""Use logical test paths and let TemporaryDirectory remove deep descendants."""

from contextlib import contextmanager
from pathlib import Path
import tempfile

from arkrogue.core.layout import logical_path, os_path


@contextmanager
def deep_directory():
    # Keep the state lock and SQLite journal independent of checkout depth.
    # Pad short CI temp roots so the 206-character catalog suffix alone
    # exceeds MAX_PATH with the separator and eight random characters.
    staging = Path(tempfile.gettempdir())
    prefix = "arkrogue-".ljust(48 - len(str(staging)), "x")
    with tempfile.TemporaryDirectory(
        prefix=prefix, dir=os_path(staging, tree=True)
    ) as root:
        yield logical_path(root)
