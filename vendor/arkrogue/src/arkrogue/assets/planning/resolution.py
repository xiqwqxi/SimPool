"""Validate a planned battle and bind the resource inputs before assembly."""

from dataclasses import dataclass
import json

from arkrogue.core.errors import diagnostic, DomainError


@dataclass(frozen=True)
class ResolvedBattle:
    payload: str

    def to_dict(self):
        return json.loads(self.payload)


@dataclass(frozen=True)
class ResolutionResult:
    status: str
    diagnostics: tuple = ()
    battle: ResolvedBattle | None = None


def _planning_diagnostic(error):
    return diagnostic(
        error,
        domain="content",
        phase="planning",
        impact="所需战斗资源尚未就绪，本次准备或开战无法继续。",
        recovery="核对原因中列出的材料、文件或剩余空间，处理后重新准备资源。",
    )


def resolve(snapshot, planning_session, *, rules_version="frozen-input", summary=None):
    from arkrogue.core.contracts import validate
    from arkrogue.core.battle_wire import encode_battle_input

    try:
        encode_battle_input(snapshot)
    except ValueError as error:
        return ResolutionResult(
            "failed", (diagnostic(error, domain="configuration", phase="contract"),)
        )
    try:
        plan = planning_session(snapshot)
        validate("assets/plan.schema.json", plan, code="content.plan_invalid")
    except (OSError, ValueError) as error:
        return ResolutionResult("failed", (_planning_diagnostic(error),))
    from arkrogue.assets.planning.request import complete_plan

    if not complete_plan(plan):
        problem = DomainError(
            "资源引用或匹配来源尚未完整：" + str(plan.get("issues", [])),
            code="content.plan_incomplete",
        )
        return ResolutionResult("blocked", (_planning_diagnostic(problem),))
    value = {
        "schema": "arkrogue-resolved-battle-v1",
        "rules_version": rules_version,
        "battle_input": snapshot,
        "resource_plan": plan,
        "provenance": snapshot.get("game_import_source"),
        "summary": summary
        or {"stage": snapshot["stage"], "operator_count": len(snapshot["operators"])},
    }
    from arkrogue.assets.planning.request import battle_identity, checksum

    value["resolution_id"] = checksum(value)
    from arkrogue.core.contracts import validate

    try:
        validate(
            "assets/resolved-battle.schema.json",
            value,
            code="configuration.resolution_output_invalid",
        )
        request = plan["request"]
        if (
            request["kind"] != "battle"
            or request["battle_sha256"] != battle_identity(snapshot)
            or request["catalog_sha256"] != snapshot["catalog_sha256"]
            or any(
                plan[key] != snapshot[key]
                for key in (
                    "material_version",
                    "catalog_sha256",
                    "source_manifest_sha256",
                )
            )
            or not plan["complete"]
            or plan["plan_id"]
            != checksum({key: item for key, item in plan.items() if key != "plan_id"})
        ):
            raise DomainError(
                "资源计划与解析输入或计划身份不一致",
                code="content.plan_identity_mismatch",
            )
    except ValueError as error:
        return ResolutionResult(
            "failed",
            (diagnostic(error, domain="configuration", phase="resolution_output"),),
        )
    return ResolutionResult(
        "ready",
        battle=ResolvedBattle(json.dumps(value, ensure_ascii=False, allow_nan=False)),
    )
