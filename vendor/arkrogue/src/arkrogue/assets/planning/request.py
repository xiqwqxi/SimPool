"""Resource scope contracts shared by battle and environment preparation."""

from dataclasses import dataclass
import copy
import hashlib
import json

from arkrogue.core.errors import DomainError

PLAN_SCHEMA = "arkrogue-resource-plan-v1"


def battle_identity(snapshot):
    return hashlib.sha256(
        (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode()
    ).hexdigest()


def checksum(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class ResourceRequest:
    kind: str
    catalog_sha256: str
    mode_id: str | None = None
    battle_sha256: str | None = None

    def to_dict(self):
        if self.kind not in ("public", "battle"):
            raise DomainError("资源请求范围无效", code="content.scope_invalid")
        if self.kind != "public" and not self.mode_id:
            raise DomainError("资源请求缺少主题身份", code="content.mode_required")
        if self.kind == "battle" and not self.battle_sha256:
            raise DomainError(
                "单场资源请求缺少战斗输入身份", code="content.battle_required"
            )
        value = {
            "schema": "arkrogue-resource-request-v1",
            "kind": self.kind,
            "catalog_sha256": self.catalog_sha256,
            "mode_id": self.mode_id,
            "battle_sha256": self.battle_sha256,
        }
        value["request_id"] = checksum(value)
        from arkrogue.core.contracts import validate

        validate("assets/request.schema.json", value, code="content.request_invalid")
        return value


def complete_plan(plan):
    packages = {row["name"]: row for row in plan.get("packages", [])}
    return (
        plan.get("schema") == PLAN_SCHEMA
        and all(
            row.get("source") is not None
            and row.get("status") in ("verified_fixed_source", "available_not_fixed")
            for row in packages.values()
        )
        and all(
            row.get("code") == "content.source_not_fixed"
            and row["subject"] in packages
            and packages[row["subject"]].get("status") == "available_not_fixed"
            and packages[row["subject"]].get("source") is not None
            for row in plan.get("issues", [])
        )
    )


def bind_plan(plan, request):
    result = copy.deepcopy(plan)
    result.update(schema=PLAN_SCHEMA, request=request.to_dict())
    result["complete"] = complete_plan(result)
    seal_plan(result)
    from arkrogue.core.contracts import validate

    validate("assets/plan.schema.json", result, code="content.plan_invalid")
    return result


def seal_plan(plan):
    plan["plan_id"] = checksum(
        {key: value for key, value in plan.items() if key != "plan_id"}
    )
    return plan
