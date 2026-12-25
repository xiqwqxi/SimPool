"""Generate versioned battle inputs from the documented PRTS reconstruction."""

from __future__ import annotations

import math

SCHEMA = "arkrogue-background-effects-v1"
RULE_SET = "prts-rl06-2026-11-02-v3"
TOPIC_SOURCE = "https://prts.wiki/w/沉沦者的黑流树海"
DOMAIN_SOURCE = TOPIC_SOURCE + "/黑流数据库"
REGION_RATES = (0, 0, 0, 0, 0, 1, 2, 3, 5, 6, 7, 8, 10, 12, 16, 20, 25)


def _record(effect_key, **values):
    return {
        "key": effect_key,
        "blackboard": [
            {
                "key": name,
                "value": 0.0 if isinstance(value, str) else float(value),
                "valueStr": value if isinstance(value, str) else None,
            }
            for name, value in values.items()
        ],
    }


def _enemy_rune(effect_key, enemy_id, **values):
    # Rune 使用关卡别名；由版本适配层在读取本场 LevelData 后解析。
    return {**_record(effect_key, **values), "enemy_db_id": enemy_id}


def _resource_display_name(selection, catalog):
    data = catalog["extensions"]["exploration"]
    if selection.get("difficulty_id"):
        row = data["difficulties"][selection["difficulty_id"]]["definition"]
        return f"难度效果：{row['name']} {row['grade']}"
    if selection.get("main_weather_id"):
        row = data["main_weathers"][selection["main_weather_id"]]
        area = "理想源" if selection["is_weather_source"] else "覆盖区域"
        return f"环境效果：{row['levelName']}{row['name']}（{area}）"
    row = data["variations"][selection["variations"][0]]
    return f"区域变异：{row['outerName']}"


def resource_candidates(catalog):
    """Expose finite resource consumers of this adapter, without freezing a battle."""
    base = {
        "difficulty_id": None,
        "normal_zone_visits": None,
        "main_weather_id": None,
        "sub_weather_id": None,
        "in_weather": False,
        "is_weather_source": False,
        "variations": [],
        "developments": [],
    }
    choices = []
    for key, row in catalog["extensions"]["exploration"]["difficulties"].items():
        definition = row["definition"]
        if definition and definition["modeDifficulty"] == 2:
            choices.append(
                ("difficulty/" + key, {"difficulty_id": key, "normal_zone_visits": 0})
            )
    for key in catalog["extensions"]["exploration"]["main_weathers"]:
        for source in (False, True):
            choices.append(
                (
                    f"weather/{key}/{source}",
                    {
                        "main_weather_id": key,
                        "in_weather": True,
                        "is_weather_source": source,
                    },
                )
            )
    choices.extend(
        ("variation/" + key, {"variations": [key]})
        for key in catalog["extensions"]["exploration"]["variations"]
    )
    result = {}
    for key, selection in choices:
        # These numeric representatives do not select assets. The returned records
        # are requirements only; they never become an entry state or battle input.
        effects, issues = compile_background(
            {**base, **selection}, catalog, {"gold": 0, "squad": None, "entry": {}}
        )
        for field, kind in (("outer_buffs", "buffs"), ("runes", "runes")):
            if effects[field] or issues:
                result[f"configuration/{RULE_SET}/{key}/{field}"] = {
                    "kind": kind,
                    "records": effects[field],
                    "issues": issues,
                    "source": RULE_SET,
                    "display_name": _resource_display_name(selection, catalog),
                }
    return result


def compile_background(
    exploration,
    catalog,
    rogue,
    *,
    triggered=(),
    scrap_shield=0,
    heart_grass=0,
    projection=None,
    resident_battle=False,
    allow_unknown_zone_visits=False,
):
    """Return generated original records and explicit unsupported selections.

    Entry HP, shield, gold and hope are settled values. This conversion does
    not replay their acquisition or apply exploration-only rewards again.
    """
    result = {
        "schema": SCHEMA,
        "rule_set": RULE_SET,
        "source_mode": "reconstructed",
        "outer_buffs": [],
        "runes": [],
        "provenance": [],
    }
    issues = []
    from arkrogue.spec.topics.rogue_6.triggered_scraps import (
        SCRAPS,
        RULE_SET as SCRAP_RULE_SET,
    )

    for row in triggered:
        recipe = SCRAPS[row["id"]]
        # Pass each triggered item through the original additive effect. Do not
        # change live attributes or precompute a final character stat panel.
        result["outer_buffs"].extend(
            _record("char_attribute_add", attack_speed=recipe["attack_speed"])
            for _ in range(row["count"])
        )
    if triggered or scrap_shield:
        result["provenance"].append(
            {
                "rule": SCRAP_RULE_SET,
                "origin": "original_table_description_reconstruction",
                "source": "RoguelikeTopicDB.modules.rogue_6.scrap.passiveScrapData",
                "parameters": {
                    "triggered": list(triggered),
                    "shield_added": scrap_shield,
                },
                "note": "按移动前库存、本场移动方式和节点计算。",
            }
        )
    if heart_grass:
        result["outer_buffs"].append(
            _record("level_life_point_modify_add", value=heart_grass)
        )
        result["provenance"].append(
            {
                "rule": SCRAP_RULE_SET,
                "origin": "original_table_description_reconstruction",
                "source": "RoguelikeTopicDB.modules.rogue_6.scrap.goodsScrapData.rogue_6_scrap_G_17",
                "parameters": {"count": heart_grass, "loss_added": heart_grass},
                "note": "固定版 PC 方法 87721、87465 消费扣减加量。按每件 +1 相加，适用于消费该效果的关卡。",
            }
        )
    _zone_into_effects(
        exploration,
        rogue.get("relics", []),
        result,
        issues,
        allow_unknown_visits=allow_unknown_zone_visits,
    )
    if exploration is None:
        return (result if result["provenance"] else None), issues

    def trace(rule, source, parameters, note=None):
        result["provenance"].append(
            {
                "rule": rule,
                "origin": "prts_reconstruction",
                "source": source,
                "source_revision": "442947"
                if source.startswith(DOMAIN_SOURCE)
                else "443798",
                "checked_on": "2026-11-01",
                "parameters": parameters,
                "note": note,
            }
        )

    grade = None
    difficulty_id = exploration["difficulty_id"]
    if difficulty_id is not None:
        definition = catalog["extensions"]["exploration"]["difficulties"][
            difficulty_id
        ]["definition"]
        if definition is None or definition["modeDifficulty"] != 2:
            issues.append("整体难度：重建规则当前只支持常规行动模式")
        else:
            grade = definition["grade"]
            buff_start, rune_start = len(result["outer_buffs"]), len(result["runes"])
            _difficulty(grade, exploration, result, issues)
            if projection is not None:
                import copy

                projection["difficulty_effects"] = copy.deepcopy(
                    {
                        "outer_buffs": result["outer_buffs"][buff_start:],
                        "runes": result["runes"][rune_start:],
                    }
                )
            trace(
                "difficulty-and-region",
                TOPIC_SOURCE + "#常规行动",
                {
                    "grade": grade,
                    "normal_zone_visits": exploration["normal_zone_visits"],
                },
                "区域倍率按PRTS逐次提高的文字解释为(1+r)^n，是独立重建假设；显示楼层不代替累计区域进入次数。入场资源不重复结算。",
            )
    elif exploration["normal_zone_visits"] is not None:
        issues.append("区域强化：需要选择整体难度")

    _weather(exploration, result, issues, resident_battle=resident_battle)
    wind = rogue.get("topic_entry", {}).get("wind_direction")
    if wind is not None:
        for rune in result["runes"]:
            if rune["key"] == "env_system_new" and any(
                pair["key"] == "key" and pair["valueStr"] == "env_047_rogue6_storm"
                for pair in rune["blackboard"]
            ):
                rune["blackboard"].extend(
                    _record("direction", direction=wind)["blackboard"]
                )
    if exploration["main_weather_id"] is not None:
        trace(
            "main-weather",
            DOMAIN_SOURCE,
            {
                name: exploration[name]
                for name in ("main_weather_id", "in_weather", "is_weather_source")
            },
            _weather_note(exploration["main_weather_id"], resident_battle),
        )
    if exploration["sub_weather_id"] is not None:
        trace(
            "sub-weather-entry-state",
            DOMAIN_SOURCE,
            {"id": exploration["sub_weather_id"]},
            "方针在经过节点时结算；hp/shield/gold/库存估值已经是入场值，不重复扣除。",
        )
    _variations(exploration["variations"], rogue, result, issues)
    if exploration["variations"]:
        trace(
            "variations",
            DOMAIN_SOURCE + "#乌托邦幸福论",
            {"ids": exploration["variations"], "entry_gold": rogue["gold"]},
            "变异5/6/8/9的探索收益、额外遭遇、可用编队及入场资金由所选关卡和已结算输入承接，不重演探索。变异4沿用原版模式攻击范围。",
        )
    _development(exploration["developments"], grade, catalog, rogue, result, issues)
    if exploration["developments"]:
        trace(
            "life-game",
            TOPIC_SOURCE + "#生命游戏",
            {"ids": exploration["developments"]},
            "同类基础属性加成按节点相加，再交原版；初始资源和已结算历史收益不重复生成。",
        )
    return result, issues


def _zone_into_effects(exploration, relics, result, issues, *, allow_unknown_visits):
    visits = (exploration or {}).get("zone_into_visits")
    for relic in relics:
        features = [
            feature
            for feature in relic["features"]
            if feature["key"] == "zone_into_buff"
        ]
        if not features:
            continue
        if visits is None:
            if not allow_unknown_visits:
                issues.append(
                    "roguelike.topic_options.exploration.zone_into_visits：请补充进入非黑潭区域次数，或同步已加载的战斗"
                )
            continue
        for feature in features:
            parameters = {pair["key"]: pair for pair in feature["blackboard"]}
            target = parameters.pop("buff", {}).get("valueStr")
            if (
                not target
                or not parameters
                or any(pair.get("valueStr") is not None for pair in parameters.values())
            ):
                issues.append(f"{relic['id']}：进区增益的目标效果或数值参数尚未适配")
                continue
            if visits:
                result["outer_buffs"].append(
                    _record(
                        target,
                        **{
                            key: round(pair["value"] * visits, 6)
                            for key, pair in parameters.items()
                        },
                    )
                )
        result["provenance"].append(
            {
                "origin": "local_default",
                "source": "zone_into_buff",
                "relic_id": relic["id"],
                "zone_into_visits": visits,
                "note": "第1层计1次，黑潭不计，普通及特殊区域按实例去重，增益线性加算。",
            }
        )


def _difficulty(grade, exploration, result, issues):
    if not 0 <= grade < len(REGION_RATES):
        issues.append("整体难度：PRTS重建规则尚未覆盖该等级")
        return
    atk, hp = (
        ((0.7, 0.6), (0.8, 0.8), (0.85, 0.85), (0.9, 0.9))[grade]
        if grade < 4
        else (1, 1)
    )
    if grade >= 5:
        hp *= 1.3
    rate = REGION_RATES[grade] / 100
    visits = exploration["normal_zone_visits"]
    if rate:
        if visits is None:
            issues.append(
                "区域强化：必须确认累计普通区域进入次数（normal_zone_visits），含首次进入，黑潭不计"
            )
            return
        try:
            factor = (1 + rate) ** visits
        except OverflowError:
            factor = math.inf
        atk *= factor
        hp *= factor
    if not all(math.isfinite(v) and v <= 3.4028234663852886e38 for v in (atk, hp)):
        issues.append("区域强化：累计倍率超过原版Single输入范围")
        return
    if atk != 1 or hp != 1:
        result["runes"].append(_record("enemy_attribute_mul", atk=atk, max_hp=hp))
    if grade >= 8:
        for level in ("ELITE", "BOSS"):
            result["runes"].append(
                _record("enemy_attribute_mul", atk=1.15, enemy_level_type=level)
            )
    if grade >= 10:
        result["outer_buffs"].append(_record("level_char_limit_add", value=-1))
    if grade >= 11:
        result["outer_buffs"].append(
            _record(
                "global_buff_normal",
                key="damage_scale[input]",
                damage_scale=0.8,
                **{"selector.side": "enemy", "selector.enemy_level_type": "BOSS"},
            )
        )
    if grade >= 13:
        result["runes"].append(
            _enemy_rune("enemy_attribute_mul", "enemy_2150_shchmr", **{"def": 1.5})
        )
        result["outer_buffs"].append(
            _record(
                "global_buff_normal",
                key="rogue_6_level_13",
                ep_damage_ratio=0.1,
                **{"selector.enemy": "enemy_2150_shchmr"},
            )
        )
    if grade >= 14:
        result["runes"].extend(
            [
                _enemy_rune("enemy_attribute_mul", "enemy_2148_shorbb", max_hp=2),
                _enemy_rune(
                    "enemy_talent_blackb_add",
                    "enemy_2148_shorbb",
                    **{"Aura.value_damage": 100},
                ),
            ]
        )
        result["outer_buffs"].append(
            _record(
                "global_buff_normal",
                key="rogue_6_level_11",
                **{"selector.enemy": "enemy_2137_shsdgo"},
            )
        )
    if grade >= 15:
        result["runes"].append(
            _enemy_rune("enemy_attribute_mul", "enemy_2137_shsdgo", max_hp=1.5)
        )
        result["outer_buffs"].append(
            _record(
                "global_buff_normal",
                key="rogue_6_level_15",
                hp_ratio=0.01,
                **{"selector.enemy": "enemy_2137_shsdgo"},
            )
        )


def _weather_note(weather_id, resident_battle):
    if weather_id.startswith("rogue_6_weather_1_"):
        if resident_battle:
            return "流窜居民地图没有地脉猎犬波次，保留地图原始出怪和现行敌方属性倍率。"
        return (
            "黑流地脉采用独立递增政策：早期开启shsdgo，中期再开启shsdgo2，"
            "晚期再开启shsdgo3，沿用各组的原版波次、数量和路线。"
            "该分档不是官方生成记录，猎犬数量和出现位置可能与原版同阶段不同；"
            "仅匹配本关已有的波次动作。"
        )
    if weather_id.startswith("rogue_6_weather_2_"):
        return "倾斜沙丘的三阶段使用原版两档沙尘画面：早期1、中晚期2；该画面分档是重建选择。"
    if weather_id.startswith("rogue_6_weather_10_"):
        return (
            "美丽新大地按PRTS补充说明显示为黑色模型，复用原版锁定黑色的能力，"
            "保留正常索敌与操作；该能力只处理Spine模型，"
            "同时带有common_disturb伴随表现，属于重建差异。"
        )
    return None


def _weather(value, result, issues, *, resident_battle):
    key = value["main_weather_id"]
    if key is None:
        if value["in_weather"] is True or value["is_weather_source"] is True:
            issues.append("实托邦：覆盖或理想源身份需要选择主Weather")
        return
    if value["in_weather"] is None:
        issues.append("实托邦：必须明确本场是否位于覆盖范围内")
        return
    if value["is_weather_source"] is True and not value["in_weather"]:
        issues.append("实托邦：理想源节点应位于自身影响范围内")
        return
    if not value["in_weather"]:
        return
    suffix = key.rsplit("_", 1)[1]
    phase = {"a": 0, "b": 1, "c": 2}[suffix]
    kind = int(key.split("_")[-2])
    if kind == 1:
        result["runes"].append(
            _record(
                "enemy_attribute_mul",
                atk=(1.1, 1.2, 1.3)[phase],
                max_hp=(1.1, 1.2, 1.3)[phase],
            )
        )
        if not resident_battle:
            result["outer_buffs"].extend(
                _record("level_hidden_group_enable", key=group)
                for group in ("shsdgo", "shsdgo2", "shsdgo3")[: phase + 1]
            )
    elif kind == 10:
        result["outer_buffs"].append(
            _record("char_ability_new", key="rogue_3_setspinecolorbalck")
        )
    elif kind == 7:
        result["runes"].append(
            _record("global_cost_recovery_mul", scale=1 / (0.8, 0.75, 0.6)[phase])
        )
    elif kind == 8:
        result["outer_buffs"].append(
            _record(
                "char_attribute_mul",
                atk=(0.1, 0.15, 0.2)[phase],
                max_hp=(0.1, 0.2, 0.3)[phase],
            )
        )
    elif kind == 4:
        result["outer_buffs"].append(
            _record(
                "global_buff_normal",
                key="damage_scale[in][phy]",
                damage_scale=(1.25, 1.4, 1.7)[phase],
            )
        )
    elif kind == 6:
        result["outer_buffs"].append(
            _record(
                "global_buff_normal",
                key="rogue_6_char_loss_hp[max]",
                hp_ratio=(0.3, 0.5, 0.7)[phase],
            )
        )
    elif kind == 3:
        result["outer_buffs"].extend(
            [
                _record(
                    "char_ability_new",
                    key="rogue_6_frozen[limited][once]",
                    freeze=(5, 10, 15)[phase],
                ),
                _record(
                    "global_buff_normal",
                    key="rogue_6_weather_3",
                    interval=(60, 45, 30)[phase],
                    cold_duration=15,
                ),
            ]
        )
    elif kind == 2:
        result["runes"].extend(
            [
                _record(
                    "env_system_new",
                    key="env_047_rogue6_storm",
                    atk=(-0.2, -0.35, -0.5)[phase],
                    level=min(phase + 1, 2),
                ),
                _record("enemy_attribute_mul", move_speed=0.85),
            ]
        )
    elif kind in (5, 9):
        # 商店、售出价格和地图信息属于探索过程，实际入场值已经给出。
        return
    else:
        issues.append(f"实托邦{key}：完整机制尚未接入，不只应用其中的属性部分")


def _variations(selected, rogue, result, issues):
    for key in selected:
        if key == "variation_1":
            result["outer_buffs"].extend(
                [
                    _record("char_attribute_mul", atk=0.5),
                    _record(
                        "char_ability_new",
                        key="rogue_6_wooden_weather_1",
                        damage_scale=0.2,
                        range_id="x-4",
                    ),
                ]
            )
        elif key == "variation_2":
            result["outer_buffs"].extend(
                [
                    _record("char_skill_cost_mul", scale=0.6),
                    _record(
                        "global_buff_normal", key="rogue_6_wooden_weather_2", cooldown=3
                    ),
                ]
            )
        elif key == "variation_3":
            result["outer_buffs"].append(
                _record(
                    "global_buff_normal",
                    key="rogue_6_wooden_weather_3",
                    ally_damage=0.03,
                    enemy_damage=0.005,
                )
            )
        elif key == "variation_7":
            gold = min(rogue["gold"], 100)
            result["runes"].append(
                _record(
                    "enemy_attribute_mul", atk=1 + 0.004 * gold, max_hp=1 + 0.01 * gold
                )
            )
        elif key == "variation_4":
            result["outer_buffs"].append(
                _record(
                    "char_ability_new",
                    key="rogue_6_wooden_weather_4",
                    **{
                        "rogue_6_wooden_weather_4[real].attack_speed": 30,
                        "rogue_6_wooden_weather_4[down].attack_speed": -50,
                    },
                )
            )
        elif key in ("variation_5", "variation_6", "variation_8", "variation_9"):
            # 当前关卡、入场源石锭及本场可用编队由用户明确给出。
            continue
        else:
            issues.append(f"乌托邦{key}：完整动态战斗机制尚未接入")


def _development(selected, grade, catalog, rogue, result, issues):
    data = catalog["extensions"]["exploration"]["common_development"]
    totals = {"atk": 0, "def": 0, "max_hp": 0}
    fields = {
        "display_bat_attack": "atk",
        "display_bat_def": "def",
        "display_bat_max_hp": "max_hp",
    }
    deploy = 0
    for key in selected:
        node = data["developments"][key]
        parents = node["frontNodeId"] or []
        # 固定版本 detailConst.needAllFrontNode=false，任一已解锁前置即可。
        if parents and not set(parents).intersection(selected):
            issues.append(f"生命游戏{key}：缺少已解锁的前置节点")
        gate = data["developmentsDifficultyNodeInfos"].get(key)
        if gate:
            if grade is None:
                issues.append(f"生命游戏{key}：需要选择整体难度以判断启用门槛")
            elif grade >= gate["enableGrade"]:
                base, upgraded = {
                    "rogue_6_difficulty_1": ("rogue_6_band_1", "rogue_6_band_2"),
                    "rogue_6_difficulty_2": ("rogue_6_band_4", "rogue_6_band_5"),
                    "rogue_6_difficulty_3": ("rogue_6_band_6", "rogue_6_band_7"),
                }[key]
                if rogue["squad"] and rogue["squad"]["id"] == base:
                    result["squad_upgrade"] = {"from": base, "to": upgraded}
            continue
        for display in node["buffDisplayInfo"] or []:
            kind, number = display["displayType"], display["displayNum"]
            if kind in fields:
                totals[fields[kind]] += number / 100
            elif kind == "display_bat_char_limit":
                deploy += number
    if any(totals.values()):
        result["outer_buffs"].append(_record("char_attribute_mul", **totals))
    if deploy:
        result["outer_buffs"].append(_record("level_char_limit_add", value=deploy))
