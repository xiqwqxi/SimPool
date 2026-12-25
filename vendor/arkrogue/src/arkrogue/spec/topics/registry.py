"""Registered topic rules used to compile and describe battles."""

from collections.abc import Callable
from typing import Protocol

from arkrogue.core.contracts import TopicResources
from arkrogue.core.errors import DomainError


LEGACY_TOPIC_ID = "rogue_6"


class TopicDefinition(Protocol):
    ID: str
    NAME: str
    resources: TopicResources
    describe: Callable
    summarize: Callable
    validate_compiled: Callable
    adapt_spec: Callable
    expand: Callable
    default_topic_options: Callable
    effect_warnings: Callable
    effect_hints: Callable
    stage_hints: Callable
    catalog_rows: Callable
    stage_summary: Callable


_topics: dict[str, TopicDefinition] = {}


def register_topic(topic: TopicDefinition):
    from jsonschema import Draft202012Validator

    if topic.ID in _topics:
        raise ValueError(f"主题已注册：{topic.ID}")
    Draft202012Validator.check_schema(topic.describe()["topic_schema"])
    _topics[topic.ID] = topic


def unregister_topic(topic_id):
    del _topics[topic_id]


def list_topics():
    if LEGACY_TOPIC_ID not in _topics:
        from .rogue_6 import topic

        _topics[topic.ID] = topic
    return tuple(_topics.values())


def get_topic(topic_id):
    topics = list_topics()
    if topic_id is None and len(topics) == 1:
        return topics[0]
    for topic in topics:
        if topic.ID == topic_id:
            return topic
    raise DomainError(
        f"不支持的主题：{topic_id}", code="configuration.topic_unsupported"
    )
