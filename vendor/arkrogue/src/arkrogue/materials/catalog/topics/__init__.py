"""Load built-in material catalog rules when catalog generation needs them."""

from importlib import import_module


def ensure_builtin_topics():
    import_module(".rogue_6", __name__)


def registered_catalog_topic_ids():
    from ..stage_selection import _selectors
    from ..topic_extractors import _extractors

    ensure_builtin_topics()
    return tuple(sorted(_selectors.keys() | _extractors.keys()))
