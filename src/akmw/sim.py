"""Public simulation API. Battle execution is provided by ArkRogue's SimPool."""

from .application.confirmation import confirm_wins
from .backends.arkrogue.crisis import CrisisCatalog
from .backends.arkrogue.rewind import rewind_window, rewind_windows, skill_times, verify_fork
from .backends.arkrogue.screen import ScreenJob, SimPool, at_frame, first_leak, hp_below, unit_left

__all__ = [
    "CrisisCatalog",
    "ScreenJob",
    "SimPool",
    "at_frame",
    "confirm_wins",
    "first_leak",
    "hp_below",
    "unit_left",
    "rewind_window",
    "rewind_windows",
    "skill_times",
    "verify_fork",
]
