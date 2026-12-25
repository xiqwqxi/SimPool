"""Dispatch topic-specific extensions from original tables."""

from .topics import ensure_builtin_topics

_LEGACY_EXPORTS = ("scrap_catalog", "exploration_catalog")
__all__ = (
    *_LEGACY_EXPORTS,
    "register_extractor",
    "unregister_extractor",
    "extract_topic_extensions",
)

_extractors = {}


def __getattr__(name):
    if name in _LEGACY_EXPORTS:
        from .topics import rogue_6

        return getattr(rogue_6, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def register_extractor(topic_id, extract):
    ensure_builtin_topics()
    if topic_id in _extractors:
        raise ValueError(f"主题目录提取器已注册：{topic_id}")
    _extractors[topic_id] = extract


def unregister_extractor(topic_id):
    ensure_builtin_topics()
    del _extractors[topic_id]


def extract_topic_extensions(topic_id, raw_topic):
    ensure_builtin_topics()
    extract = _extractors.get(topic_id)
    return extract(raw_topic) if extract is not None else {}
