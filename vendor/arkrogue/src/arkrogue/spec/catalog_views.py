"""Build the common catalog views for external consumers."""

from arkrogue.spec.descriptions import plain
from arkrogue.spec.relic_inputs import relic_inputs


def operator_rows(data):
    projection = getattr(data, "operator_projection", None)
    if projection is not None:
        data = projection()

    def details(key, row):
        skills = {skill["skill_id"]: skill for skill in row.get("skill_limits", [])}
        return {
            "id": key,
            "name": row["name"],
            "max_levels": row["max_levels"],
            "max_potential": row["max_potential"],
            "skills": [
                {
                    **skills[skill_id],
                    "index": index,
                    "name": data["skills"][skill_id]["levels"][0]["name"],
                }
                for index, skill in enumerate(row["skills"], 1)
                if (skill_id := skill["skillId"]) in skills
            ],
            "modules": [
                {
                    field: data["modules"][module_id][field]
                    for field in (
                        "id",
                        "name",
                        "unlock_phase",
                        "unlock_level",
                        "max_level",
                        "selectable",
                    )
                }
                for module_id in row["module_ids"]
            ],
        }

    return [
        {
            **details(key, row),
            "templates": [
                details(template, data["templates"][template])
                for template in row["template_ids"]
                if template in data["templates"]
            ],
        }
        for key, row in data["operators"].items()
    ]


def catalog_rows(kind, catalog, *, rules=None, squad_description=None):
    data = catalog.data
    if kind == "operators":
        return operator_rows(data)
    if kind == "stages":
        return list(data["stage_selection"]["entries"].values())
    if kind == "relics":
        inputs = relic_inputs(catalog, rules=rules)
        return [
            {
                "id": key,
                "name": row["name"],
                "description": plain(row.get("usage")),
                "inputs": inputs[key],
            }
            for key, row in data["relics"].items()
        ]
    if kind == "squads":
        return [
            {
                "id": key,
                "name": row["name"],
                "description": (
                    squad_description(key, row.get("usage") or row.get("description"))
                    if squad_description
                    else plain(row.get("usage") or row.get("description"))
                ),
            }
            for key, row in data["squads"].items()
        ]
    raise ValueError(f"未知目录类别：{kind}")
