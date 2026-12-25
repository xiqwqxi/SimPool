"""Choose a topic-specific stage grouping or use one group per stage."""

from .topics import ensure_builtin_topics

_LEGACY_EXPORTS = (
    "SOURCE",
    "REVISION",
    "COMBAT_LAYERS",
    "CATEGORIES",
    "BOSS_FAMILIES",
    "SPECIAL_STAGES",
    "INCIDENT_HUNTING_GROUPS",
    "build_stage_selection",
)
__all__ = (
    *_LEGACY_EXPORTS,
    "register_stage_selector",
    "unregister_stage_selector",
    "select_stages",
)
_selectors = {}


def __getattr__(name):
    if name in _LEGACY_EXPORTS:
        from .topics import rogue_6

        return getattr(rogue_6, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def register_stage_selector(topic_id, selector):
    ensure_builtin_topics()
    if topic_id in _selectors:
        raise ValueError(f"主题关卡分组已注册：{topic_id}")
    _selectors[topic_id] = selector


def unregister_stage_selector(topic_id):
    ensure_builtin_topics()
    del _selectors[topic_id]


def select_stages(topic_id, stages):
    ensure_builtin_topics()
    selector = _selectors.get(topic_id)
    if selector is not None:
        return selector(stages)
    entries = {
        key: {
            "stage_id": key,
            "name": row["name"],
            "group_id": key,
            "layers": ["cross_layer"],
            "category": "boss" if row.get("isBoss") else "combat",
            "difficulty": "emergency" if row.get("isElite") else "normal",
            "variant": "original",
        }
        for key, row in stages.items()
    }
    return {
        "layers": {"cross_layer": "未限定"},
        "categories": {"combat": "作战", "boss": "首领"},
        "groups": {
            key: {
                "id": key,
                "name": row["name"],
                "layers": row["layers"],
                "category": row["category"],
                "options": [row],
            }
            for key, row in entries.items()
        },
        "entries": entries,
    }
