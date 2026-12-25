"""Relic, squad, and Rune effect consumer resource selection."""

from __future__ import annotations

import json
import re

from arkrogue.assets.planning.mode_spec import battle_resource_mode
from arkrogue.assets.planning.rune_blackboard import (
    EXCLUDE_OTHER_RUNE,
    RUNE_BLACKBOARD_WRITERS,
    normalized_rune_key,
    project_rune_preprocessing,
    read_blackboard,
    read_blackboard_int,
    rune_matches_map,
)
from arkrogue.core.errors import DomainError
from arkrogue.assets.planning.index_reader import LEVEL_DIALOGUE_KEYS, TABLE_STEMS


def read_topic_for_resources(planner, mode_id):
    from arkrogue.materials.catalog.builder import read_topic

    topic, source = planner.table_fact(
        "topic_resources:" + mode_id,
        "gamedata/excel/roguelike_topic_table",
        lambda: read_topic(planner.table_reader, mode_id),
    )
    if mode_id not in topic["topics"] or mode_id not in topic["details"]:
        raise ValueError(f"固定原表缺少主题：{mode_id}")
    return topic, source


class EffectsPlanningMixin:
    def check_relic_targets(self, definitions, relics, choices):
        roster = {operator["id"] for operator in self.snapshot["operators"]}
        seen = set()
        for index, choice in enumerate(choices):
            path = f"/roguelike/entry/random_targets/{index}"

            def invalid(field, reason):
                raise DomainError(
                    reason,
                    code="content.relic_target_invalid",
                    phase="planning",
                    path=f"{path}/{field}",
                )

            relic_index = choice["relic_index"]
            if not 0 <= relic_index < len(relics):
                invalid("relic_index", "指定的藏品实例不在本场藏品列表中")
            relic_id = relics[relic_index]["id"]
            if choice.get("relic_id", relic_id) != relic_id:
                invalid("relic_id", f"该位置的原版藏品是 {relic_id}")

            features = definitions[relic_id]["buffs"]
            feature_index = choice["feature_index"]
            if not 0 <= feature_index < len(features):
                invalid("feature_index", f"原版藏品 {relic_id} 没有该位置的效果")
            feature_key = features[feature_index]["key"]
            if choice["feature_key"] != feature_key or feature_key not in {
                "char_random_target_attribute",
                "layer_char_random_target_attribute",
            }:
                invalid(
                    "feature_key", f"原版效果 {feature_key} 与可指定目标的效果不匹配"
                )
            identity = (relic_index, feature_index)
            if identity in seen:
                invalid("feature_index", "同一藏品实例的同一效果已指定目标")
            seen.add(identity)

            operators = choice["operators"]
            if len(operators) != 1:
                invalid("operators", "该效果需要指定一名本场干员")
            if operators[0] not in roster:
                invalid("operators/0", f"干员 {operators[0]} 不在本场编队中")

    def battle_features(self):
        from arkrogue.materials.catalog.builder import BAND, RELIC

        rogue = self.snapshot["roguelike"]
        topic_entry = rogue.get("topic_entry", {})
        relics = rogue["relics"]
        squad = rogue.get("squad")
        extra_buffs = topic_entry.get("extra_buffs", [])
        entry = rogue.get("entry", {})
        choices = entry.get("random_targets", [])
        selected = []
        if relics or squad or extra_buffs or choices:
            topic_id = battle_resource_mode(self.snapshot)
            topic, source = read_topic_for_resources(self, topic_id)
            self.table_sources.append(source)
            detail = topic["details"][topic_id]
            items, definitions = detail["items"], detail["relics"]

            def add_reference(row, path, item_type=None):
                key = row["id"]
                if key not in definitions:
                    reason = f"主题 {topic_id} 的原版表没有效果定义 {key}"
                elif (
                    item_type is not None
                    and items.get(key, {}).get("type") != item_type
                ):
                    expected = "藏品" if item_type == RELIC else "分队"
                    reason = f"主题 {topic_id} 的原版物品 {key} 类型不是{expected}"
                else:
                    selected.append({"id": key, "features": definitions[key]["buffs"]})
                    return
                raise DomainError(
                    reason,
                    code="content.topic_effect_reference_invalid",
                    phase="planning",
                    path=path + "/id",
                    recovery="从当前主题的原版定义中选择与该字段对应的效果编号。",
                )

            for index, relic in enumerate(relics):
                add_reference(relic, f"/roguelike/relics/{index}", RELIC)
            if choices:
                self.check_relic_targets(definitions, relics, choices)
            if squad:
                add_reference(squad, "/roguelike/squad", BAND)
                if "relic_id" in squad and squad["relic_id"] != squad["id"]:
                    raise DomainError(
                        f"分队 {squad['id']} 的原版效果编号与分队编号相同",
                        code="content.topic_effect_reference_invalid",
                        phase="planning",
                        path="/roguelike/squad/relic_id",
                        recovery="使用相同的分队与效果编号，或仅提供分队编号。",
                    )
            selected.extend(entry.get("char_buffs", []))
            for index, extra in enumerate(extra_buffs):
                add_reference(extra, f"/roguelike/topic_entry/extra_buffs/{index}")
        else:
            selected.extend(entry.get("char_buffs", []))
        if topic_entry.get("outer_buffs"):
            selected.append(
                {"id": rogue["topic_id"], "features": topic_entry["outer_buffs"]}
            )
        generated = rogue.get("generated_effects", {})
        if generated:
            selected.append(
                {"id": generated["rule_set"], "features": generated["outer_buffs"]}
            )
        return selected

    def features(self, selected):
        for item in selected:
            for ordinal, feature in enumerate(item.get("features") or []):
                reason = f"{item['id']}.features[{ordinal}]"
                self.collect_audio_identities(feature)
                key = feature.get("key")
                blackboard = read_blackboard(feature.get("blackboard") or ())
                ability = {
                    "char_ability_new",
                    "enemy_ability_new",
                    "char_ability_new_at_root",
                }
                global_buff = {
                    "global_buff_normal",
                    "global_buff_stack",
                    "global_buff_stack_base_one",
                    "global_buff_layer",
                    "global_buff_with_condition",
                }
                try:
                    # These exploration keys have no battle factory registration
                    # or separate resource preload branch.
                    if key in {
                        "immediate_reward",
                        "battle_extra_reward",
                        "battle_extra_drop",
                        "layer_after_perfect_battle",
                        "layer_pass_stage",
                        "relic_layer_reward",
                        "next_recruit_upgrade_char_buff",
                        "item_cover_set",
                        "zone_into_reward",
                        "unlock_node",
                        "immediate_reward_on_collection_complete",
                        "shop_refresh_cost_node",
                        "shop_recycle_reward",
                        "shop_recycle_discount",
                        "shop_ban_slot",
                        "node_into_reward",
                        "change_shop_slot_pool",
                        "immediate_recruit",
                        "immediate_reward_on_weather_clear",
                        "limited_direct_upgrade",
                        "random_node_clear_on_vehicle_move",
                        "recruit_cost",
                        "recruit_cost_sub_profession",
                        "upgrade_cost",
                        "upgrade_cost_sub_profession",
                        "up_reward",
                        "map_ban_clear",
                        "map_gen_delta",
                        "change_stage",
                        "layer_meet_node_types",
                        "battle_extra_gold_per_layer",
                        "immediate_zone_clear",
                        "immediate_cost",
                        "vehicle_move_no_ap_cost",
                        "layer_scrap_owned",
                        "ban_buff",
                        "battle_extra_recruit_ticket",
                        "battle_extra_relic",
                        "battle_fail_protect",
                        "battle_finish_char_buff",
                        "drop_extra_pool",
                        "immediate_reward_on_vehicle_broken",
                        "layer_after_battle_data",
                        "layer_node_in",
                        "layer_zone_end_battle",
                        "layer_zone_in_up_elite_down",
                        "player_level_rewards",
                        "push_message",
                        "rand_gain_char_buff",
                        "recruit_extra_prob",
                        "scrap_broken_on_use",
                        "scrap_discard_reward",
                        "scrap_fill_up",
                        "shop_discount_item",
                        "zone_clear_reward",
                        "zone_into_buff",
                        "zone_into_node_attach_buff",
                        "battle_reward_scrap_choice_extra",
                        "bp_reward_increase",
                        "expedition_extra_pool",
                        "force_add_choice_cond",
                        "force_blur_type_until_count",
                        "game_pass_bank_reward",
                        "inc_outerbuff_shop_slot_unlock",
                        "node_finish_reward",
                        "node_light_range",
                        "recruit_cost_char",
                        "recruit_reward",
                        "scrap_identify_reward",
                        "secret_into_reward",
                        "set_choice_dynamic_param",
                        "set_shop_recycle_cnt",
                        "unlock_system",
                        "upgrade_cost_char",
                        "upgrade_reward",
                        "weather_prob_up",
                        "zone_into_cost_ratio",
                        "change_node_content",
                        "force_add_choice",
                        "force_next_scene",
                        "immediate_node_attach_buff",
                        "init_gift",
                        "init_mode_relic",
                        "init_support_multi_chance",
                        "weather_prob_up_once",
                        "zone_into_cost_once",
                        "zone_into_force_weather",
                        "zone_into_reward_once",
                        "battle_event_cost",
                        "battle_event_drop_extra",
                        "battle_extra_exp_copper_draw",
                        "box_prob_up_cond_copper",
                        "change_reward",
                        "convert_a_to_b",
                        "copper_change_reward",
                        "copper_clear_count_down",
                        "copper_draw_reward_lucky_level",
                        "copper_exchange",
                        "copper_exchange_cond",
                        "copper_gain_count_down",
                        "copper_gain_reward",
                        "copper_layer_reward",
                        "copper_pop_out_prob",
                        "copper_pop_out_prob_base",
                        "copper_unlock_layer",
                        "count_a_extra_b",
                        "count_a_to_b",
                        "direct_upgrade",
                        "expedition_extra_pool_reward",
                        "extra_gain_on_gain_add",
                        "extra_gold_from_chest",
                        "game_pass_count_item_to_bank",
                        "gift_on_buy",
                        "gift_on_sacrifice",
                        "initial_recruit_reward",
                        "item_rand_multiply",
                        "layer_battle_get_candle",
                        "layer_copper_draw",
                        "layer_copper_owned",
                        "layer_item_cost",
                        "layer_pass_sky_battle",
                        "layer_select_choice",
                        "layer_teleport_in",
                        "level_limitation_up",
                        "map_gen_change_zone",
                        "must_vert_path_node_type",
                        "node_extra_exp",
                        "node_finish_all_reward",
                        "node_finish_cost",
                        "player_level_up",
                        "portal_teleport",
                        "secret_into_reward_once",
                        "set_force_reroll_type_copper",
                        "shop_discount_rarity",
                        "spzone_battle_temp_char",
                        "spzone_node_rand_unlock",
                        "wrath_pacify",
                        "zone_into_reward_stash_recruit",
                        "add_node_refresh_count",
                        "add_totem_drop",
                        "alchemy_extra_reward",
                        "battle_dice_up",
                        "battle_exp_only",
                        "battle_expedition",
                        "battle_extra_exp",
                        "battle_extra_recruit",
                        "battle_reward_off",
                        "battle_san_scale",
                        "battle_temp_char",
                        "battle_travel",
                        "boss_extra_3_in_1",
                        "change_fragment_type_weight",
                        "chaos_player_exp_up",
                        "condition_node_into_reward",
                        "cost_on_imperfect",
                        "deck_mutation_effect_2",
                        "default_boss_set",
                        "disaster_rate_up",
                        "dynamic_update",
                        "expedition_extra_random_reward",
                        "extend_disaster",
                        "extra_gain_on_cost",
                        "force_path_gen",
                        "fragment_memory",
                        "gain_on_dice_roll",
                        "gain_on_perfect",
                        "immediate_mutation",
                        "immediate_reward_node_cost",
                        "immediate_virtue",
                        "inspiration_extra_reward",
                        "layer_after_battle_node",
                        "layer_battle_cost_inspiration",
                        "layer_inspiration",
                        "layer_portal_change_layer",
                        "layer_relic_owned",
                        "layer_vision",
                        "memory_reward",
                        "move_reward",
                        "node_into_cost",
                        "portal_variation_prob",
                        "predict_totem_or_chaos",
                        "produce_scale",
                        "recruit_cost_once",
                        "recruit_cost_zone",
                        "recruit_extra_temp_prob",
                        "reroll_stage_id",
                        "resume_on_battle_fail",
                        "set_dice",
                        "set_dynamic_param",
                        "set_force_reroll_type",
                        "set_node_refresh_cost",
                        "set_node_refresh_weight",
                        "shop_discount",
                        "snapshot_chaos",
                        "totem_drop",
                        "totem_drop_boss",
                        "totem_effect_reward",
                        "upgrade_cost_zone",
                        "upgrade_dice",
                        "vision_limitation_up",
                        "zone_into_cost",
                        "zone_into_mutation",
                        "zone_node_refresh",
                    }:
                        self.feature_classifications.append(
                            {
                                "subject": reason,
                                "key": key,
                                "resource_consumption": "none_unregistered_battle_relic",
                                "original_consumer": "RoguelikeBattleManager._CreateInternal: class lookup miss returns before construction",
                            }
                        )
                        continue
                    if key == "deck_card_buff":
                        self.card_buff_resources(key, blackboard, reason)
                        continue
                    if key in {
                        "char_random_target_attribute",
                        "layer_char_random_target_attribute",
                        "char_specific_target_attribute_cost",
                    }:
                        # CRandomTargetAttribute.DoPreProcess87793 creates the
                        # original EmptyEffect ability for its selected character.
                        self.route("ability", "EmptyEffect", reason)
                        effect = blackboard.get("effect", {}).get("valueStr")
                        if effect:
                            self.route("effect", effect, reason)
                        continue
                    # Original numeric preprocessors transform card data or
                    # level options without requesting additional assets.
                    if key in {
                        "char_attribute_add",
                        "char_attribute_mul",
                        "char_attribute_final_scaler",
                        "char_skill_cost_mul",
                        "level_char_limit_add",
                        # LInitCostAdd87698 updates the original level options.
                        "level_init_cost_add",
                        # LLifePointModifyAddition87721 updates a numeric battle manager field.
                        "level_life_point_modify_add",
                        # Layer preprocessors87755/87758 use the supplied layer
                        # and the original attribute helpers87503/87504.
                        "layer_char_attribute_add",
                        "layer_char_attribute_mul",
                        # MShuffleDeckCost87872 shuffles existing card costs.
                        "misc_shuffle_deck_cost",
                        # EAttributeMul87818 -> BasicRelic87504 only updates
                        # the original attribute multipliers from Blackboard.
                        "enemy_attribute_mul",
                        # EAttributeAdd87821 -> BasicRelic87503 accumulates
                        # attribute additions without requesting resources.
                        "enemy_attribute_add",
                        # These consumers adjust attributes, costs or level
                        # options without creating a resource-bearing record.
                        "char_squad_attribute_mul",
                        "char_squad_attribute_add",
                        "char_squad_attribute_mul_ex",
                        "char_squad_attribute_add_ex",
                        "char_random_target_attribute_random_multi",
                        "layer_char_attribute_mul_by_prob",
                        "layer_char_attribute_final_scaler",
                        "char_cost_add",
                        "layer_level_char_limit_add",
                        "level_init_cost_add_by_layer",
                        "level_init_cost_add_by_squad",
                        "level_max_cost_set",
                        "level_max_cost_add",
                        "level_life_point_add",
                        "level_life_point_modify_scale",
                        "level_cost_increase_time_mul",
                        "misc_shuffle_deck_atk",
                        "enemy_skill_attributedata_assign",
                        "global_buff_override_blackboard",
                    }:
                        self.feature_classifications.append(
                            {
                                "subject": reason,
                                "key": key,
                                "resource_consumption": "none_original_data_preprocess",
                            }
                        )
                        continue
                    if key in {
                        "deck_mutation_effect",
                        "roguelike_character_in_candle",
                    }:
                        # 87866/87869 add deck modifiers with effect types 5/12
                        # and no animation; 66877 loads a plugin only for type 14.
                        self.feature_classifications.append(
                            {
                                "subject": reason,
                                "key": key,
                                "resource_consumption": "none_original_deck_modifier",
                                "original_consumer": "87866/87869 → 66876/66877",
                            }
                        )
                        continue
                    if key == "misc_rogue_message_list":
                        # 87886 only sets a flag on an existing RL3 UI plugin
                        # when a blackboard key matches the topic holder.
                        self.feature_classifications.append(
                            {
                                "subject": reason,
                                "key": key,
                                "resource_consumption": "none_existing_ui_state",
                                "original_consumer": "87886: UIRoguelikePluginRL3 flag",
                            }
                        )
                        continue
                    if key in {
                        "enemy_talent_blackboard_assign",
                        "enemy_skill_blackboard_assign",
                    }:
                        # 87827/87830 assign either a float or a string to an
                        # existing enemy blackboard. String consumers can load
                        # resources and require a separate target-specific map.
                        target_key = (
                            "talent_key"
                            if key == "enemy_talent_blackboard_assign"
                            else "skill_name"
                        )
                        if not all(
                            blackboard.get(name, {}).get("valueStr")
                            for name in (target_key, "key")
                        ):
                            # Both original consumers return before writing if
                            # either the target or blackboard key is empty.
                            self.feature_classifications.append(
                                {
                                    "subject": reason,
                                    "key": key,
                                    "resource_consumption": "none_original_missing_blackboard_key",
                                    "original_consumer": "87827/87830: empty target or key",
                                }
                            )
                            continue
                        value = blackboard.get("value_str", {}).get("valueStr")
                        if (
                            value
                            and key == "enemy_skill_blackboard_assign"
                            and blackboard["skill_name"]["valueStr"] == "Spawn"
                            and blackboard["key"]["valueStr"] == "enemy_key"
                        ):
                            # 原版召唤动作 100959 从技能黑板读取 enemy_key。
                            # 本场敌人引用在 level() 中已完成预载规划。
                            level = self.level_data or {}
                            level_ids = {
                                row["id"]
                                for row in level.get("enemy_db_references", ())
                            }
                            level_ids.update(
                                row["alias"] or row["key"]
                                for row in level.get("legacy_enemies", ())
                            )
                            level_ids.update(level.get("custom_enemy_ids", ()))
                            if value in level_ids:
                                self.feature_classifications.append(
                                    {
                                        "subject": reason,
                                        "key": key,
                                        "resource_consumption": "existing_level_enemy_reference",
                                        "target_enemy": value,
                                        "original_consumer": "87830/100959",
                                    }
                                )
                            else:
                                self.issue(
                                    reason,
                                    f"原版召唤目标不在本场敌人引用中：{value}",
                                )
                        elif value:
                            self.issue(
                                reason,
                                f"敌人黑板 {target_key}={blackboard[target_key]['valueStr']!r}、"
                                f"key={blackboard['key']['valueStr']!r} 的字符串 "
                                f"{value!r} 的资源消费尚未映射",
                            )
                        else:
                            self.feature_classifications.append(
                                {
                                    "subject": reason,
                                    "key": key,
                                    "resource_consumption": "none_original_data_preprocess",
                                }
                            )
                        continue
                    if key == "level_hidden_group_enable":
                        self.hidden_group(blackboard["key"]["valueStr"], reason)
                        continue
                    if key == "level_hidden_group_enable_layer":
                        # 87730 selects existing scheduler groups by layer;
                        # level() already plans all enemy and action references.
                        self.feature_classifications.append(
                            {
                                "subject": reason,
                                "key": key,
                                "resource_consumption": "existing_level_schedule",
                                "original_consumer": "87730: enabled hidden-group set",
                            }
                        )
                        continue
                    if key == "level_hidden_group_disable":
                        # LHiddenGroupDisable87733 adds a name to the manager's
                        # disabled set; no unit or resource is created.
                        group = blackboard["key"]["valueStr"]
                        if not isinstance(group, str) or not group:
                            raise ValueError("隐藏波次组必须有原版字符串key")
                        self.feature_classifications.append(
                            {
                                "subject": reason,
                                "key": key,
                                "resource_consumption": "none_original_schedule_filter",
                                "hidden_group": group,
                                "original_consumer": "87733: disabled hidden-group set",
                            }
                        )
                        continue
                    # Original mode consumers 84742/84744/84745 use these exact
                    # blackboard strings, not a search of all topic resources.
                    if key in ability | global_buff | {"misc_add_env_system"}:
                        value = blackboard["key"]["valueStr"]
                        if not isinstance(value, str) or not value:
                            raise ValueError("原版资源黑板key缺少valueStr")
                        # _TryGatherEnvSystemIds84743 reads the same key as
                        # MAddEvnSystem.Preprocess87890.
                        category = (
                            "environment"
                            if key == "misc_add_env_system"
                            else "ability"
                            if key in ability
                            else "globalbuff"
                        )
                        self.route(category, value, reason)
                        if key in global_buff:
                            # GlobalBuffData.overrideCameraEffect is created via
                            # BattleFactory.CreateCameraEffect72808/GetEffectPath.
                            effect = blackboard.get("effect", {}).get("valueStr")
                            if effect:
                                self.route("effect", effect, reason)
                    elif key in {"misc_insert_token_card", "level_insert_token_inst"}:
                        value = blackboard["token_key"]["valueStr"]
                        if not isinstance(value, str) or not value:
                            raise ValueError("原版token_key缺少valueStr")
                        self.token(
                            value,
                            reason,
                            skill_index=read_blackboard_int(blackboard, "skill", -1),
                            skill_level=read_blackboard_int(
                                blackboard, "skill_level", 1
                            ),
                        )
                    elif key == "misc_random_insert_token_card":
                        value = blackboard["token_key"]["valueStr"]
                        if not isinstance(value, str) or not value:
                            raise ValueError("原版token_key缺少valueStr")
                        # 87883 splits on GlobalDefaults.DEFAULT_SEPARATOR '|',
                        # shuffles candidates and creates a new token record.
                        candidates = [item for item in value.split("|") if item]
                        if not candidates:
                            raise ValueError("原版token_key没有有效的候选召唤物")
                        skill_index = read_blackboard_int(blackboard, "skill", -1)
                        for candidate in candidates:
                            self.token(candidate, reason, skill_index=skill_index)
                    elif key == "level_add_enemy_data":
                        value = blackboard["enemy_key"]["valueStr"]
                        if not isinstance(value, str) or not value:
                            raise ValueError("原版enemy_key缺少valueStr")
                        # LAddEnemyData87736 and resource gathering84747 read
                        # enemy_level with default zero, independently of level.
                        level = read_blackboard_int(blackboard, "enemy_level", 0)
                        self.enemy(
                            value, reason, level, input_path=f"{reason}.enemy_level"
                        )
                    else:
                        self.issue(reason, f"原版feature {key!r}的资源消费分支尚未映射")
                except (KeyError, TypeError, ValueError) as error:
                    self.issue(reason, error)

    def card_buff_resources(self, key, blackboard, reason):
        # CreateCardBuffWithBlackboard (65778) reads card_anim. _OnPlayCardAnim
        # (104870) uses the same key for the prefab and the optional sound bank.
        if animation := blackboard.get("card_anim", {}).get("valueStr"):
            self.route("card_animation", animation, reason)
            self.audio_identities.add(
                f"battle.ON_CUSTOM_TRIGGER.ON_BATTLE_UI_CARD_ANIM_{animation}"
            )
        else:
            self.feature_classifications.append(
                {
                    "subject": reason,
                    "key": key,
                    "resource_consumption": "none_original_card_data_preprocess",
                    "original_consumer": "65778/66884: card modifiers and optional card_anim",
                }
            )

    def rune_card_resources(self, blackboard, reason):
        token_id = blackboard["token_key"]["valueStr"]
        slot = read_blackboard_int(blackboard, "skill", -1)
        level = read_blackboard_int(blackboard, "skill_level", 1)
        self.token(token_id, reason, skill_index=slot, skill_level=level)
        self.token_art(token_id, 0, reason)

    def preload_rune_resources(self, rune, reason):
        # GatherInputAndLevelRunes (72863, 72877–72878) reads the original
        # prefab key, and creates the token data for packed card insertions.
        key = rune["key"]
        category = {
            "env_system_new": "environment",
            "env_gbuff_new": "globalbuff",
            "env_gbuff_new_with_verify": "globalbuff",
        }.get(key)
        board = read_blackboard(rune["blackboard"] or ())
        if category:
            if value := board.get("key", {}).get("valueStr"):
                self.route(category, value, reason)
        elif key == "insert_token_card" and not reason.startswith("LevelData.runes["):
            if board.get("token_key", {}).get("valueStr"):
                self.rune_card_resources(board, reason)

    def collect_original_rune_preload(self, reason, rune, classification=None):
        try:
            self.preload_rune_resources(rune, reason + " (GatherInputAndLevelRunes)")
        except (KeyError, TypeError, ValueError) as error:
            self.issue(reason, error)
        if classification:
            self.feature_classifications.append(
                {
                    "subject": reason,
                    "key": rune["key"],
                    "resource_consumption": classification,
                }
            )

    def runes(self, records=None):
        if records is None:
            generated = self.snapshot.get("roguelike", {}).get("generated_effects", {})
            difficulty = self.snapshot["stage"]["difficulty"]
            records = [
                (f"{generated['rule_set']}.runes[{i}]", rune)
                for i, rune in enumerate(generated.get("runes", []))
            ]
            records.extend(
                (f"rune_packages[{package_index}].runes[{rune_index}]", rune)
                for package_index, package in enumerate(
                    self.snapshot.get("rune_packages", [])
                )
                for rune_index, rune in enumerate(package["runes"])
            )
            # GatherInputAndLevelRunes sees every legacy Rune. _InitRunes (65764)
            # visits only matching difficulties, after the packed input.
            for index, rune in enumerate((self.level_data or {}).get("runes") or []):
                reason = f"LevelData.runes[{index}]"
                if ((rune.get("difficultyMask") or 0) & difficulty) == difficulty:
                    records.append((reason, rune))
                else:
                    self.collect_original_rune_preload(
                        reason, rune, "filtered_by_original_rune_difficulty"
                    )
        tags = set(((self.level_data or {}).get("mapData") or {}).get("tags") or ())
        active = []
        for reason, rune in records:
            if rune_matches_map(rune, tags):
                active.append((reason, rune))
            else:
                self.collect_original_rune_preload(
                    reason, rune, "filtered_by_original_rune_map_tag"
                )
        projected = project_rune_preprocessing(active, None)
        for (reason, rune), (_, changed) in zip(active, projected):
            if rune != changed:
                self.collect_original_rune_preload(
                    reason,
                    rune,
                    "excluded_by_original_rune_preprocess" if changed is None else None,
                )
        records = [(reason, rune) for reason, rune in projected if rune is not None]
        for reason, rune in records:
            key = normalized_rune_key(rune)
            blackboard = read_blackboard(rune["blackboard"] or ())
            if key in {
                "enemy_attribute_mul",
                "enemy_talent_blackb_add",
                "global_cost_recovery_mul",
                "level_global_blackboard_assign",
                "assign_global_blackboard",
                "level_hidden_group_enable",
                "level_hidden_group_disable",
                "global_forbid_location",
                "char_attribute_mul",
                "char_respawntime_mul",
                "enemy_attackradius_mul",
                "enemy_weight_add",
                "char_skill_cd_mul",
                "char_skill_blackb_mul",
                "char_cost_add",
                # 87070/87071, 87267, 87306 and 87341 only modify numeric data.
                "cbuff_max_cost",
                "char_skill_cd_add",
                "enemy_attribute_add",
                "enemy_skill_cd_mul",
                # Registered legacy aliases and numeric preprocessors use the
                # same attribute/blackboard helpers (86994/86995/87000).
                "cbuff_attribute",
                "ebuff_attribute",
                "char_attribute_add",
                "enemy_skill_blackb_add",
                "enemy_skill_blackb_mul",
                "enemy_talent_blackb_mul",
                "map_tile_blackb_add",
                "map_tile_blackb_mul",
                "enemy_skill_init_cd_mul",
                # Original LInitCostAdd, LMaxLifePointAdd and numeric unit preprocessors.
                "global_initial_cost_add",
                "global_lifepoint_add",
                "global_placable_char_num_add",
                "char_cost_mul",
                "char_blockcnt_add",
                "char_skill_blackb_add",
                "char_talent_blackb_assign",
                "level_shuffle_deck_cost",
                # LMaxLifePointSet87074 writes LevelOptions.maxLifePoint.
                "global_lifepoint",
                # Legacy aliases of level, character and enemy numeric consumers.
                "cbuff_initial_cost",
                "cbuff_cost_recovery",
                "gbuff_lifepoint",
                "gbuff_placable_char_num",
                "cbuff_char_cost",
                "cbuff_respawn_time",
                "cbuff_token_initial_cnt",
                "cbuff_skill_cd",
                "ebuff_attack_radius",
                "ebuff_weight",
                "ebuff_talent_blackb_mul",
                "ebuff_talent_blackb_add",
                "ebuff_skill_radius",
                "ebuff_skill_cd",
                "ebuff_skill_blackb_mul",
                "ebuff_skill_blackb_add",
                # LevelOptions, character data and deck data numeric modifiers.
                "global_deploy_cost_post_delta",
                "global_enemy_taunt_level_pow",
                "global_token_cnt_add",
                "global_deck_placeable_char_num_add",
                "char_attribute_additive_mul",
                "char_respawntime_add",
                "char_blockcnt_max",
                # Enemy attributes, skills and blackboards.
                "enemy_attribute_additive_mul",
                "enemy_abnormal_immune",
                "enemy_life_reduce_add",
                "enemy_skill_radius_mul",
                "enemy_skill_init_cd_add",
                "enemy_skill_sp_cost_add",
                "enemy_skill_sp_max_init_add",
                "enemy_talent_blackb_max",
            }:
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "none_original_rune_preprocess",
                    }
                )
            elif key == "default_key":
                # RuneManager87035/87038 has no registration for this table key.
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "none_unregistered_rune",
                    }
                )
            elif key in {"char_attack_range_assign", "char_skill_range_assign"}:
                # 87283/87285 write a RangeDB reference only with a nonempty char.
                character = blackboard.get("char", {}).get("valueStr")
                range_id = blackboard.get("range_id", {}).get("valueStr")
                if (
                    character
                    and range_id
                    and range_id
                    not in self.cryptic_table(
                        TABLE_STEMS["RangeDB"], json.loads, "JSON"
                    )
                ):
                    self.issue(
                        f"{reason}.blackboard.range_id",
                        f"固定版范围表没有 {range_id!r}",
                        code="content.rune_range_unknown",
                    )
                    continue
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "existing_range_table",
                    }
                )
            elif key in {"char_group_tag_add", "global_log_info"}:
                # 87279 adds a character tag. 87093 passes a string to BattleLogger.
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "none_original_rune_preprocess",
                    }
                )
            elif key in {"card_buff_by_profession", "card_buff_with_verify"}:
                self.card_buff_resources(key, blackboard, reason)
            elif key in {
                "level_predefines_cards_enable",
                "level_deck_cards_enable",
                "level_input_card_delete",
                "cbuff_excluded",
                "char_exclude",
            }:
                # 87173/87184/87196 and 87251 only remove or change visibility
                # of original BattleCharacterData entries already preloaded.
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "existing_battle_player_cards",
                    }
                )
            elif key in {
                "env_gbuff_add",
                "env_gbuff_add_with_higher_priority",
                "env_gbuff_mul",
            }:
                # 87138/87143/87148 adjust existing numeric blackboard values
                # in RuneLevelExtraOutput.globalBuffs. Their prefab keys stay fixed.
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "existing_level_global_buffs",
                    }
                )
            elif key in {
                "char_shared_blackboard_assign",
                "level_config_balckboard_add",
                "map_tile_blackb_assign",
            }:
                self.battle_blackboard_rune(key, blackboard, reason)
            elif key in {
                "enemy_mode_range_extendable",
                "enemy_reuse_existent_selector",
                "enemy_change_select_target_source",
            }:
                # These CC contracts edit existing enemy components. Do not
                # confuse component hierarchy names with bundle paths.
                strings = {
                    name: row["valueStr"]
                    for name, row in blackboard.items()
                    if row.get("valueStr")
                }
                level = self.level_data or {}
                enemies = {row["id"] for row in level.get("enemy_db_references", ())}
                enemies.update(
                    row["alias"] or row["key"]
                    for row in level.get("legacy_enemies", ())
                )
                enemies.update(level.get("custom_enemy_ids", ()))
                target = strings.pop("enemy", None)
                expected = {}
                if key != "enemy_mode_range_extendable":
                    expected["ability_hierarchy"] = "Modes/Default/Body/Attack"
                    if key == "enemy_reuse_existent_selector":
                        expected["selector_hierarchy"] = (
                            "Modes/Default/Body/Attack/Selector"
                        )
                if not target or target not in enemies or strings != expected:
                    self.issue(reason, f"Unknown enemy component reference for {key}")
                    continue
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "existing_enemy_components",
                    }
                )
            elif key == "enemy_skin_add":
                # 87334 adds a name to EnemyData.RuntimeData.skinData;
                # SpineAnimator._SetupInitSpineSkin (64792) uses the loaded skeleton.
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "existing_enemy_spine_skins",
                    }
                )
            elif key in {"global_squad_num_limit", "global_squad_num_modify"}:
                # ExternalRuneChecker (124499/124500) consumes these while editing
                # a squad. The frozen operators list is already selected.
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "resolved_squad",
                    }
                )
            elif key == "env_level_script_new":
                try:
                    script_id = blackboard.get("level_script_id", {}).get("valueStr")
                    # GatherLevelScriptDataByKey (79867) admits only keys in
                    # levelScriptDataMiscList; it does not search the stage dictionary.
                    matched = False
                    if script_id:
                        scripts = self.table(
                            TABLE_STEMS["LevelScriptDB"],
                            "Torappu.Battle.LevelScriptDataMap",
                        )
                        matched = script_id in (
                            scripts["levelScriptDataMiscList"] or ()
                        )
                    if matched:
                        self.add(f"gamedata/levelscripts/formal/{script_id}", reason)
                    self.feature_classifications.append(
                        {
                            "subject": reason,
                            "key": key,
                            "resource_consumption": (
                                "selected_level_script"
                                if matched
                                else "no_matching_level_script"
                            ),
                        }
                    )
                except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
                    self.issue(reason, error)
            elif key == "level_predefines_skill_replace":
                try:
                    self.predefined_skill_resources(blackboard, reason)
                except (ValueError, KeyError, TypeError) as error:
                    self.issue(reason, error)
            elif key in {
                "level_predefine_tokens_random_spawn_on_tile",
                "level_predefines_enable",
            }:
                if self.level_data is None:
                    self.issue(reason, "随机预置单位资源核对需要本场LevelData")
                    continue
                # 87161/87179 alter hidden flags or positions of existing units.
                # collect_level_resources retains every declared candidate.
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "existing_level_predefines",
                        "original_consumer": "87161/87179: existing predefined instances",
                    }
                )
            elif key == "level_enemy_replace":
                try:
                    source = blackboard["key"]["valueStr"]
                    target = blackboard["value"]["valueStr"]
                    if not all(
                        isinstance(value, str) and value for value in (source, target)
                    ):
                        raise ValueError("原版敌人替换必须有非空的来源与目标编号")
                    references = (self.level_data or {}).get(
                        "enemy_db_references"
                    ) or []
                    if not any(row["id"] == target for row in references):
                        raise ValueError(
                            f"原版敌人替换目标不在本场enemyDbRefs中：{target}"
                        )
                    # LEnemyKeyReplace rewrites scheduler keys. level() already
                    # plans every enemyDbRefs entry, including the replacement.
                    self.feature_classifications.append(
                        {
                            "subject": reason,
                            "key": key,
                            "resource_consumption": "existing_level_enemy_reference",
                            "source_enemy": source,
                            "target_enemy": target,
                        }
                    )
                except (KeyError, TypeError, ValueError) as error:
                    self.issue(reason, error)
            elif key in {
                "env_system_new",
                "env_gbuff_new",
                "char_dynamic_ability_new",
                "enemy_dynamic_ability_new",
                "env_gbuff_new_with_verify",
            }:
                try:
                    value = blackboard["key"]["valueStr"]
                    if not isinstance(value, str) or not value:
                        raise ValueError("原版Rune资源key必须为非空字符串")
                    category = {
                        "env_system_new": "environment",
                        "env_gbuff_new": "globalbuff",
                        "char_dynamic_ability_new": "ability",
                        "enemy_dynamic_ability_new": "ability",
                        "env_gbuff_new_with_verify": "globalbuff",
                    }[key]
                    self.route(category, value, reason)
                    if category == "environment":
                        # Rogue6Boss4BattleManager.Init (70905) requests full bank names.
                        banks = blackboard.get("extra_load_bgm", {}).get("valueStr")
                        if banks:
                            self.required_audio_banks.update(
                                filter(None, banks.split("|"))
                            )
                    if (
                        category == "environment"
                        and value == "env_008_lightning_ally_enemy"
                    ):
                        if effect := blackboard.get("lightning_effect", {}).get(
                            "valueStr"
                        ):
                            self.route("effect", effect, reason)
                    elif category == "environment" and value == "env_014_common_story":
                        if story := blackboard.get("story", {}).get("valueStr"):
                            self.battle_story(story.removesuffix(".txt"), reason)
                    elif category == "globalbuff":
                        if effect := blackboard.get("effect", {}).get("valueStr"):
                            self.route("effect", effect, reason)
                        if value == "create_buff_by_id":
                            self.buff(blackboard["buff_key"]["valueStr"], reason)
                except (KeyError, TypeError, ValueError) as error:
                    self.issue(reason, error)
            elif key == "insert_token_card":
                try:
                    self.rune_card_resources(blackboard, reason)
                except (KeyError, TypeError, ValueError) as error:
                    self.issue(reason, error)
            elif key in RUNE_BLACKBOARD_WRITERS or key == EXCLUDE_OTHER_RUNE:
                self.feature_classifications.append(
                    {
                        "subject": reason,
                        "key": key,
                        "resource_consumption": "projected_rune_preprocessing",
                    }
                )
            else:
                self.issue(reason, f"Rune {key!r}的资源消费分支尚未映射")

    def battle_blackboard_rune(self, key, blackboard, reason):
        selector_fields = {
            "char_shared_blackboard_assign": {"char"},
            "map_tile_blackb_assign": {"tile"},
            "level_config_balckboard_add": set(LEVEL_DIALOGUE_KEYS),
        }
        if key == "map_tile_blackb_assign":
            # Tile coordinates select map cells. All other strings still need
            # an explicit downstream mapping, including malformed locations.
            location = blackboard.get("location", {}).get("valueStr")
            if location and re.fullmatch(
                r"\([0-9]+,[0-9]+\)(?:\|\([0-9]+,[0-9]+\))*", location
            ):
                selector_fields[key].add("location")
                if blackboard.get("zi_tile_type", {}).get("valueStr") == "Camp":
                    selector_fields[key].add("zi_tile_type")
        if key == "level_config_balckboard_add":
            # 87168 returns when Options.configBlackBoard is null.
            if (self.level_data or {}).get("config_blackboard") is None:
                return
            self.prepare_dialogues(
                [
                    (f"{reason}.{field}", value)
                    for field in LEVEL_DIALOGUE_KEYS
                    if (value := blackboard.get(field, {}).get("valueStr"))
                ]
            )
        unresolved = {
            name
            for name, row in blackboard.items()
            if row.get("valueStr")
            and name not in selector_fields[key] | {"rune_alias", "filter_map_tag"}
        }
        if unresolved:
            self.issue(
                reason, f"原版黑板字符串的下游资源消费尚未映射：{sorted(unresolved)}"
            )
            return
        self.feature_classifications.append(
            {
                "subject": reason,
                "key": key,
                "resource_consumption": "original_battle_blackboard",
            }
        )
