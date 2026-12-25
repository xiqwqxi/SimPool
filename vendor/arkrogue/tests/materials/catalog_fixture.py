"""Publish small common and topic catalogs for tests without official files."""

import hashlib

from arkrogue.core.files import atomic_json


def common_catalog(directory, version, manifest, **data):
    path = directory / "common-catalog.json"
    atomic_json(
        path,
        {
            "schema": "arkrogue-common-catalog-v1",
            "material_version": version,
            "sources": {"manifest": {"sha256": hashlib.sha256(manifest).hexdigest()}},
            "operators": {},
            "templates": {},
            "skills": {},
            "modules": {},
            **data,
        },
    )
    return path


def topic_catalog(directory, topic_id, version, manifest, **data):
    path = directory / "topics" / f"{topic_id}.json"
    atomic_json(
        path,
        {
            "schema": "arkrogue-topic-catalog-v1",
            "topic_id": topic_id,
            "material_version": version,
            "sources": {"manifest": {"sha256": hashlib.sha256(manifest).hexdigest()}},
            "theme": {"id": topic_id},
            "stages": {},
            "stage_selection": {},
            "relics": {},
            "squads": {},
            "extensions": {},
            **data,
        },
    )
    return path
