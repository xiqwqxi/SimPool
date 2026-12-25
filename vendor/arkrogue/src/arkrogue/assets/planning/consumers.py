"""Select resource names from confirmed original action and component consumers."""

ACTION_PREFIX = "Torappu.Battle.Action.Nodes+"
SPLIT_DAMAGE = ACTION_PREFIX + "SplitDamageByMultiAttack"
EMIT_PROJECTILE_FROM_PROJECTILE = ACTION_PREFIX + "EmitProjectileFromProjectile"
CREATE_BUFF_WITH_OVERRIDE_EFFECT = ACTION_PREFIX + "CreateBuffWithOverrideEffect"

FIXED_COMPONENT_RESOURCES: dict[str, tuple[tuple[str, str], ...]] = {
    # OnSkillStart calls GetEnvSystemManagerByKey with creation enabled.
    "Torappu.Battle.OxiFireRainSlotBehaviour": (
        ("environment", "env_051_oxi_fire_rain_slot"),
    ),
    # GatherHudPluginTypes appends the shared trap cost HUD plugin.
    "Torappu.Battle.CastSkillWithCost": (
        (
            "asset",
            "arts/ui/[uc]battlecommon/ui_battle_plugin/hudplugins/trap_panel_cost",
        ),
    ),
    "Torappu.Battle.CastSkillForTrapGarage": (
        (
            "asset",
            "arts/ui/[uc]battlecommon/ui_battle_plugin/hudplugins/trap_panel_cost",
        ),
    ),
}
FIXED_ACTION_RESOURCES: dict[str, tuple[tuple[str, str], ...]] = {}
FEVER_ENVIRONMENT_KEY = "env_033_fever"
ENVIRONMENT_COMPONENT_FIELDS = {
    # DoAttach reads the serialized key before calling GetEnvSystemByKey.
    "Torappu.Battle.Abilities.WangVisualStoneCtrlAbility": (
        "_envSystemId",
        "env_043_stone_trigger",
    ),
    # The manager accessors use the key stored on each component.
    "Torappu.Battle.FeverCommonBehaviour": ("_feverKey", FEVER_ENVIRONMENT_KEY),
    "Torappu.Battle.FeverValidator": ("_feverKey", FEVER_ENVIRONMENT_KEY),
}
ENVIRONMENT_COMPONENT_FIELD_NAMES = frozenset(
    field for field, _ in ENVIRONMENT_COMPONENT_FIELDS.values()
)
# These actions pass their _feverKey field to GetEnvSystemManagerByKey.
ENVIRONMENT_ACTIONS = frozenset(
    ACTION_PREFIX + name
    for name in (
        "AddFeverBySourceIfNotFull",
        "TryActiveFeverIfFull",
        "IsInFever",
        "IsFeverFull",
        "CalculateFeverSpShowBuffRemainingProgress",
        "EnsureFeverSystem",
    )
)

BLACKBOARD_RESOURCE_ACTIONS = {
    ACTION_PREFIX + "CreateEffect",
    ACTION_PREFIX + "EmitProjectile",
    EMIT_PROJECTILE_FROM_PROJECTILE,
    ACTION_PREFIX + "BlockDamage",
}
CONSUMED_ACTION_TYPES = frozenset(
    {
        *FIXED_ACTION_RESOURCES,
        *ENVIRONMENT_ACTIONS,
        SPLIT_DAMAGE,
        CREATE_BUFF_WITH_OVERRIDE_EFFECT,
        ACTION_PREFIX + "TrapGarageSummonEnemy",
        ACTION_PREFIX + "SpawnTokenOnRangeTileWithCondition",
        ACTION_PREFIX + "SpawnTokenOnTargetTile",
        ACTION_PREFIX + "SpawnTokenOnTargetTileWithCondition",
        ACTION_PREFIX + "AddOrRemoveRuntimeUIPlugin",
        ACTION_PREFIX + "TriggerEnvSystem",
    }
)
CARD_EFFECT_PLUGIN_COMPONENTS = {
    "Torappu.Battle.PeriodModifySharedDataBbTalent",
    "Torappu.Battle.Abilities.Angel2CharacterMenuRelativeAbility",
}
UBER_EFFECT_EMITTER = "Torappu.Battle.Abilities.UberEffectEmitter"
VIGIL_WOLF_EFFECT_EMITTER = "Torappu.Battle.Abilities.VigilWolfEffectEmitter"
SPINE_EFFECT_EMITTER = "Torappu.Battle.SpineEffectEmitter"
CHARACTER_SKIN_HOOKER = "Torappu.Battle.CharacterSkinHooker"
UBER_EFFECT_OPTION_FIELDS = (
    "_hitEffects",
    "_castEffects",
    "_attachEffects",
    "_inputTargetEffects",
    "_castTargetEffects",
)
VIGIL_WOLF_OPTION_FIELDS = UBER_EFFECT_OPTION_FIELDS + ("_vigilWolfCastEffects",)
SPINE_EFFECT_OPTION_FIELDS = ("_spineEffectPresets",)
EXPLICIT_EFFECT_OPTION_PATHS = {
    UBER_EFFECT_EMITTER: frozenset(
        f".{field.lower()}._effects" for field in UBER_EFFECT_OPTION_FIELDS
    ),
    VIGIL_WOLF_EFFECT_EMITTER: frozenset(
        f".{field.lower()}._effects" for field in VIGIL_WOLF_OPTION_FIELDS
    ),
    SPINE_EFFECT_EMITTER: frozenset({"._spineeffectpresets._effects"}),
}
UBER_EFFECT_OPTION_PATHS = EXPLICIT_EFFECT_OPTION_PATHS[UBER_EFFECT_EMITTER]
PROJECTILE_ARRAY_FIELDS = {
    "Torappu.Battle.Abilities.RangedAttack": ("_extraProjectileKeys",),
    "Torappu.Battle.Abilities.ExtraAbilityPreloads": ("_projectileKeys",),
    "Torappu.Battle.Abilities.Whitw2Skill3FunnelRangedAttack": (
        "_cruiseProjectileKeys",
        "_funnelProjectileKeys",
    ),
    "Torappu.Battle.Projectiles.GdglowHitBehaviour": ("_projectileKeys",),
    "Torappu.Battle.Abilities.BurstRangedAttack": (
        "_burstProjectiles",
        "_extraProjectileKeys",
    ),
    "Torappu.Battle.Abilities.DuoRangedAttack": ("_extraProjectileKeys",),
    "Torappu.Battle.Abilities.ExChargeRangedAttack": ("_extraProjectileKeys",),
    "Torappu.Battle.Abilities.Leizi2Talent1Ability": ("_projectileKeyList",),
    "Torappu.Battle.Abilities.MultiProjectileToTileAbility": (
        "_additionalProjectiles",
    ),
    "Torappu.Battle.Abilities.MultiRangedAttack": ("_extraProjectileKeys",),
    "Torappu.Battle.Abilities.ProjectileToTileWithExtraActionsAbility": (
        "_extraProjectileKeys",
    ),
}
PROJECTILE_SCALAR_FIELDS = {
    "Torappu.Battle.Abilities.AroundTargetRangedAttack": ("m_nextProjectileKey",),
    "Torappu.Battle.Abilities.ContinuouslyRangedHeal": ("_secondProjectileKey",),
    "Torappu.Battle.Abilities.DuoRangedAttack": ("_duoProjectileKey",),
    # CreateProjectile (92564) uses this key for extra charges.
    "Torappu.Battle.Abilities.ExChargeRangedAttack": ("_exProjectileKey",),
    "Torappu.Battle.Abilities.MultiRangedAttack": (
        "_additionalProjectile",
        "_hookTheLastProjectile",
    ),
}
PROJECTILE_ARRAY_FIELD_NAMES = frozenset().union(*PROJECTILE_ARRAY_FIELDS.values())
PROJECTILE_SCALAR_FIELD_NAMES = frozenset().union(*PROJECTILE_SCALAR_FIELDS.values())


def is_explicit_effect_option_path(component_class, field_path):
    """Return True when component_resources already filters this effect array path."""
    return field_path in EXPLICIT_EFFECT_OPTION_PATHS.get(component_class, ())


def _named_resource(kind, value):
    return [(kind, value)] if isinstance(value, str) and value else []


def _token_instance(value, consumer):
    if not isinstance(value, dict):
        return [("issue", f"{consumer}缺少_tokenToSpawn实例")]
    inst = value.get("inst")
    if not isinstance(inst, dict) or not isinstance(inst.get("characterKey"), str):
        return [("issue", f"{consumer}的_tokenToSpawn缺少characterKey")]
    # CharacterInst.isValid rejects an empty character key before conversion.
    return [("token_instance", value)] if inst["characterKey"] else []


def action_resources(node, blackboard=None) -> list[tuple[str, object]]:
    """Read one typed action; None means its blackboard is not available."""
    name = node.get("$type")
    if not isinstance(name, str):
        return []
    name = name.split(",", 1)[0]
    return [
        *FIXED_ACTION_RESOURCES.get(name, ()),
        *_action_field_resources(name, node, blackboard),
    ]


def _action_field_resources(name, node, blackboard=None) -> list[tuple[str, object]]:
    if name in ENVIRONMENT_ACTIONS:
        return _named_resource(
            "environment", node.get("_feverKey", FEVER_ENVIRONMENT_KEY)
        )
    if name == SPLIT_DAMAGE:
        damage = node.get("_damageConfig")
        if not isinstance(damage, dict):
            return []
        # GatherEffects 枚举命中特效名，TryCreateEffect 在开关关闭时直接返回。
        kind = (
            "effect_preload" if damage.get("createEffect") in (False, 0) else "effect"
        )
        return _named_resource(kind, damage.get("hitEffectKey"))
    if name == ACTION_PREFIX + "CreateEffect":
        # Execute98894 reads BB.effect only when the explicit key is empty.
        value = node.get("_effectKey")
        if isinstance(value, str) and value:
            return [("effect", value)]
        if blackboard is None:
            return [("issue", "CreateEffect的动态effect黑板来源尚未提供")]
        return _named_resource("effect", blackboard.get("effect"))
    if name == CREATE_BUFF_WITH_OVERRIDE_EFFECT:
        # GatherBuffs98403 collects the original row. Execute98402 writes the
        # explicit or blackboard effect before the new Buff consumes it.
        buff = node.get("_buff")
        preload = (
            []
            if not isinstance(buff, dict)
            or (buff.get("loadFromDB") and buff.get("buffKey"))
            else _named_resource("effect_preload", buff.get("overrideEffectKey"))
        )
        effect = node.get("_effectKey") or (blackboard or {}).get("effect")
        return preload + _named_resource("effect", effect)
    consumers = {
        ACTION_PREFIX + "EmitProjectile": (
            "projectile",
            "projectile",
            "_projectileKey",
        ),
        # Execute100347 uses BB.projectile when present, then the serialized key.
        EMIT_PROJECTILE_FROM_PROJECTILE: ("projectile", "projectile", "_projectileKey"),
        ACTION_PREFIX + "BlockDamage": ("effect", "effect", "_specifyBlockEffect"),
        ACTION_PREFIX + "TrapGarageSummonEnemy": ("enemy", "enemy_key", "_enemyKey"),
        ACTION_PREFIX + "SummonEnemiesFollowMyRouteWithBuff": (
            "enemy",
            "enemy_key",
            "_enemyKey",
        ),
    }
    if name in consumers:
        kind, key, field = consumers[name]
        default = node.get(field)
        if blackboard is None:
            if isinstance(default, str) and default:
                return [(kind, default)]
            return [("issue", f"{name.rsplit('+', 1)[-1]}的动态{key}黑板来源尚未提供")]
        # GetStringOrDefault preserves a supplied empty string over its default.
        return _named_resource(kind, blackboard.get(key, default))
    if name == ACTION_PREFIX + "SpawnTokenOnRangeTileWithCondition":
        # Execute (102920) requests the serialized TokenInst for each matching tile.
        return _token_instance(
            node.get("_tokenToSpawn"), "SpawnTokenOnRangeTileWithCondition"
        )
    if name == ACTION_PREFIX + "SpawnTokenOnTargetTileWithCondition":
        # Execute102904 creates the configured token and optional tile effect.
        token = _token_instance(
            node.get("_tokenToSpawn"), "SpawnTokenOnTargetTileWithCondition"
        )
        if not token or token[0][0] == "issue":
            return token
        return token + _named_resource("effect", node.get("_tileEffect"))
    if name == ACTION_PREFIX + "AddOrRemoveRuntimeUIPlugin":
        if node.get("_isRemove") in (True, 1):
            return []
        if node.get("_isRemove") not in (False, 0):
            return [("issue", "AddOrRemoveRuntimeUIPlugin缺少明确的添加或移除分支")]
        key = node.get("_name")
        if not isinstance(key, str) or not key:
            return [("issue", "AddOrRemoveRuntimeUIPlugin缺少插件名称")]
        # AddRuntimeUIPlugin105927 loads the named battle UI plugin on demand.
        return [("asset", "arts/ui/[uc]battlecommon/ui_battle_plugin/" + key)]
    if name == ACTION_PREFIX + "SpawnTokenOnTargetTile":
        if (
            node.get("_spawnTokenFromCards") in (True, 1)
            and node.get("_readDataFromBlackboard") in (False, 0)
            and node.get("_useTokenKeyDirectly") in (False, True)
        ):
            # 两个分支都消耗已有召唤物卡牌。直接编号分支先按角色编号筛卡。
            return []
        flags = (
            "_spawnTokenFromCards",
            "_readDataFromBlackboard",
            "_useTokenKeyDirectly",
        )
        if any(node.get(field) not in (False, 0) for field in flags):
            return [
                ("issue", "SpawnTokenOnTargetTile的卡牌、黑板或直接编号来源尚未映射")
            ]
        return _token_instance(node.get("_tokenToSpawn"), "SpawnTokenOnTargetTile")
    if name == ACTION_PREFIX + "TriggerEnvSystem":
        if node.get("_tryRuntimeLoad") in (True, 1):
            return _named_resource("environment", node.get("_envKey"))
        return []
    return []


def _effect_options_resources(data, fields):
    result = []
    for field in fields:
        for option in data.get(field) or []:
            effects = option.get("_effects") or []
            # EffectOptions 与 SpineEffectPreset 的非定向分支仅读取首项。
            if option.get("_directionType") == 0:
                effects = effects[:1]
            for effect in effects:
                result.extend(_named_resource("effect", effect))
    return result


def component_resources(class_name, data) -> list[tuple[str, object]]:
    """Read resources consumed by the exact resolved MonoScript class."""
    return [
        *FIXED_COMPONENT_RESOURCES.get(class_name, ()),
        *_component_field_resources(class_name, data),
    ]


def _component_field_resources(class_name, data):
    if class_name in ENVIRONMENT_COMPONENT_FIELDS:
        field, default = ENVIRONMENT_COMPONENT_FIELDS[class_name]
        return _named_resource("environment", data.get(field, default))
    array_fields = PROJECTILE_ARRAY_FIELDS.get(class_name, ())
    scalar_fields = PROJECTILE_SCALAR_FIELDS.get(class_name, ())
    if array_fields or scalar_fields:
        result = []
        for field in array_fields:
            for key in data.get(field) or []:
                result.extend(_named_resource("projectile", key))
        for field in scalar_fields:
            result.extend(_named_resource("projectile", data.get(field)))
        if class_name == "Torappu.Battle.Abilities.MultiRangedAttack" and data.get(
            "_useMultiAdditionalProjectiles"
        ):
            for key in data.get("_additionalProjectiles") or []:
                result.extend(_named_resource("projectile", key))
        return result
    if class_name in CARD_EFFECT_PLUGIN_COMPONENTS:
        return _named_resource("card_effect_plugin", data.get("_cardEffectPluginName"))
    if class_name == UBER_EFFECT_EMITTER:
        return _effect_options_resources(data, UBER_EFFECT_OPTION_FIELDS)
    if class_name == VIGIL_WOLF_EFFECT_EMITTER:
        return _effect_options_resources(data, VIGIL_WOLF_OPTION_FIELDS)
    if class_name == SPINE_EFFECT_EMITTER:
        return _effect_options_resources(data, SPINE_EFFECT_OPTION_FIELDS)
    if class_name == CHARACTER_SKIN_HOOKER:
        result = []
        # GatherProjectiles (67171) reads both replacement keys. The origin
        # key matches the incoming projectile in TryHookProjectile (67168).
        for config in data.get("_fakeProjectileConfigs") or []:
            result.extend(
                _named_resource("projectile", config.get("graphicProjectileKey"))
            )
            result.extend(
                _named_resource("projectile", config.get("logicProjecitleKey"))
            )
        return result
    if class_name == "Torappu.Battle.Abilities.BslimeTalent_1":
        result = []
        # GatherProjectiles95333 passes both lists to helper95334.
        for field in ("_buffs", "_projectileBuffs"):
            for buff in data.get(field) or []:
                # Helper95334 reads the supplied blackboard without DB replacement.
                for row in buff.get("blackboard") or []:
                    if row.get("key") == "projectile":
                        result.extend(
                            _named_resource("projectile", row.get("valueStr"))
                        )
        return result
    if class_name == "Torappu.Battle.Abilities.SpawnTokenOnTileAbility":
        spawn_self = data.get("_spawnSelf")
        if spawn_self in (True, 1):
            return []
        if spawn_self not in (False, 0):
            return [("issue", "SpawnTokenOnTileAbility缺少明确的_spawnSelf分支")]
        return _token_instance(data.get("_tokenToSpawn"), "SpawnTokenOnTileAbility")
    if class_name == "Torappu.Battle.EnvEffectToTile":
        settings = data.get("_effectSettings")
        if not isinstance(settings, dict):
            return [("issue", "EnvEffectToTile缺少_effectSettings")]
        # GatherEffects68537 consumes declared candidates; effectBBKey is a key.
        result = _named_resource("effect", settings.get("effectKey"))
        for key in settings.get("extraLoadKeys") or []:
            result.extend(_named_resource("effect", key))
        return result
    if class_name == "Torappu.Battle.Act44SideBattleManager":
        # _CreateDeployCardBuff binds _cardBuffEffectPluginKey; _ControlScreenEffect loads _screenEffectKey.
        return _named_resource(
            "card_effect_plugin", data.get("_cardBuffEffectPluginKey")
        ) + _named_resource("effect", data.get("_screenEffectKey"))
    if class_name == "Torappu.Battle.Act46SideBattleManager":
        # GatherEffects and _PlayAvalancheFx load _avalancheFxKeys, edge line, and SP effects.
        result = _named_resource(
            "effect", data.get("_edgeLineRendererEffectKey")
        ) + _named_resource("effect", data.get("_addSpEffectKey"))
        for key in data.get("_avalancheFxKeys") or []:
            result.extend(_named_resource("effect", key))
        return result
    return []


def action_nodes(value):
    """Yield typed dictionaries without interpreting serialized string values."""
    if isinstance(value, dict):
        if "$type" in value:
            yield value
        for child in value.values():
            yield from action_nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from action_nodes(child)
