"""Operator, skill, token, module, and enemy resource selection."""

from __future__ import annotations

import struct

import json

from arkrogue.assets.planning.consumers import (
    ACTION_PREFIX,
    action_nodes,
    action_resources,
)
from arkrogue.assets.planning.rune_blackboard import read_blackboard
from arkrogue.core.errors import DomainError
from arkrogue.assets.planning.index_reader import ROUTES, walk_strings


class UnitsPlanningMixin:
    def custom_enemy_resources(self, definitions):
        original = self.table(
            "gamedata/levels/enemydata/enemy_database", "Torappu.EnemyDatabase"
        )
        original_ids = {row["key"] for row in original["enemies"]}
        level = self.level_data
        level_ids = {row["id"] for row in level["enemy_db_references"]}
        level_ids.update(row["alias"] or row["key"] for row in level["legacy_enemies"])
        level_ids.update(level["custom_enemy_ids"])

        def invalid(path, message):
            raise DomainError(
                message,
                code="content.enemy_definition_invalid",
                phase="planning",
                path=path,
            )

        for index, definition in enumerate(definitions):
            path = f"/map_overrides/enemy_definitions/{index}"
            key, prefab = definition["id"], definition["prefab_key"]
            if (
                key in original_ids
                or key == prefab
                or self.index.asset(ROUTES["enemy"] + key, allow_missing=True)
            ):
                invalid(path + "/id", f"敌人身份已用于原版内容：{key}")
            try:
                asset = self.index.asset(ROUTES["enemy"] + prefab)
                self.objects.locate(asset, expected_type="GameObject")
            except (ValueError, KeyError, FileNotFoundError) as error:
                invalid(path + "/prefab_key", f"敌人预制体不可用：{error}")

            if definition.get("skills"):
                try:
                    rows = list(self.objects.graph(asset))
                    names = {
                        pid: data["m_Name"]
                        for pid, kind, data in rows
                        if kind == "GameObject"
                    }
                    skills = {}
                    for _, kind, component in rows:
                        if (
                            kind != "MonoBehaviour"
                            or not {"_familyMask", "_ignoreSilence", "_trigger"}
                            <= component.keys()
                        ):
                            continue
                        ref = component["m_GameObject"]
                        if ref["m_FileID"] == 0 and ref["m_PathID"] in names:
                            identity = names[ref["m_PathID"]].lower()
                            skills.setdefault(identity, set()).add(ref["m_PathID"])
                except (ValueError, KeyError, FileNotFoundError) as error:
                    invalid(path + "/skills", f"无法核对原版预制体的技能组件：{error}")
                seen = set()
                for ordinal, skill in enumerate(definition["skills"]):
                    field = f"{path}/skills/{ordinal}/key"
                    identity = skill["key"].lower()
                    if identity not in skills:
                        invalid(field, f"指定敌人预制体没有技能组件：{skill['key']}")
                    if identity in seen:
                        invalid(field, f"重复声明原版技能组件：{skill['key']}")
                    seen.add(identity)
                    board = {
                        name: pair["valueStr"]
                        for name, pair in read_blackboard(skill["blackboard"]).items()
                        if "valueStr" in pair
                    }
                    board_path = f"{path}/skills/{ordinal}/blackboard"
                    for _, kind, component in rows:
                        if kind != "MonoBehaviour":
                            continue
                        ref = component["m_GameObject"]
                        if (
                            ref["m_FileID"] != 0
                            or ref["m_PathID"] not in skills[identity]
                        ):
                            continue
                        for field, value in walk_strings(component):
                            if not field.endswith(".SerializedState"):
                                continue
                            for node in action_nodes(json.loads(value)):
                                if node.get("$type", "").split(",", 1)[0] != (
                                    ACTION_PREFIX + "SummonEnemiesFollowMyRouteWithBuff"
                                ):
                                    continue
                                targets = action_resources(node, board)
                                if not targets:
                                    invalid(
                                        board_path, "原版召唤技能没有可解析的敌人引用"
                                    )
                                for _, enemy in targets:
                                    if enemy not in level_ids:
                                        invalid(
                                            board_path,
                                            f"原版召唤技能引用了本场不存在的敌人：{enemy}",
                                        )
            for ordinal, dependency in enumerate(definition.get("dependencies", ())):
                field = f"{path}/dependencies/{ordinal}"
                try:
                    self.index.asset(dependency)
                except ValueError as error:
                    invalid(field, str(error))
                self.add(dependency, field)
            self.enemy(key, path)

    def enemy(
        self,
        key,
        reason,
        level=0,
        resource_override=None,
        *,
        use_db=True,
        input_path=None,
    ):
        identity = (key, level, json.dumps(resource_override, sort_keys=True), use_db)
        if identity in self.enemy_ids:
            return
        self.enemy_ids.add(identity)
        try:
            applicable = []
            if use_db:
                versions = self.service_table_row(
                    "gamedata/levels/enemydata/enemy_database",
                    "Torappu.EnemyDatabase",
                    key,
                    section="enemies",
                )
                if not versions:
                    raise ValueError("数据库未包含指定敌人：" + key)
                # GetComputedEnemyData (31938) 对非负等级先查精确条目，
                # 之后按原表顺序合并。负等级直接使用首条定义。
                if level < 0:
                    applicable = [versions[0]["enemyData"]]
                else:
                    if not any((row["level"] or 0) == level for row in versions):
                        raise ValueError(f"敌人 {key} 没有等级 {level} 的原版定义")
                    for row in versions:
                        if (row["level"] or 0) > level:
                            break
                        applicable.append(row["enemyData"])
            # 复用关卡读取器已有的资源字段投影；数值原数据仍由游戏自行合并。
            if resource_override is not None:
                applicable.append(resource_override)
            value = {}
            for row in applicable:
                for field, item in row.items():
                    if isinstance(item, dict) and "m_defined" in item:
                        if item["m_defined"]:
                            value[field] = item["m_value"]
                    elif item is not None:
                        value[field] = item
        except (ValueError, KeyError, FileNotFoundError) as error:
            self.issue(input_path or key, f"原版EnemyDatabase读取失败：{error}")
            return
        prefab = value.get("prefabKey")
        if not prefab:
            self.issue(input_path or key, "EnemyDatabase.prefabKey未定义")
            return
        # LevelData.EnemyData.get_isBoss 32168 compares the resolved levelType to 2.
        self.has_boss |= value.get("levelType") == 2
        self.route("enemy", prefab, reason)
        # 原版通过 AssignName="key" 将 prefabKey 映射到关卡敌人的资源身份。
        self.add(f"gamedata/bakemuzzledata/enemy/{prefab}", reason, optional=True)
        self.hub("arts/enemies/ahub_enemy_icons", prefab, reason)
        self.consume(value, reason)

    def token(self, key, reason, phase=0, *, skill_index=None, skill_level=1):
        identity = (key, phase, skill_index, skill_level)
        if identity in self.token_ids:
            return
        try:
            # _ConvertToTokenData uses CharacterUtil.TryGetCharData: CharacterDB
            # wins; a token query reaches TokenDB only when that lookup misses.
            token_data = self.service_table_row(
                "gamedata/excel/token_table", "Torappu.CharacterData", key
            )
            character_data = self.service_table_row(
                "gamedata/excel/character_table", "Torappu.CharacterData", key
            )
            if character_data is not None:
                data = character_data
            elif token_data is not None:
                data = token_data
            else:
                raise ValueError(f"预置单位原始数据不存在：{key}")
            self.token_ids.add(identity)
            self.collect_audio_identities(data)
            prefab = data["phases"][phase]["characterPrefabKey"]
            self.route("token", prefab, reason)
            self.add(
                f"gamedata/bakemuzzledata/character/{prefab}_default",
                reason,
                optional=True,
            )
            skills = data.get("skills") or []
            if (
                skills
                and skill_index != -1
                and type(skill_level) is int
                and skill_level <= 0
            ):
                self.feature_classifications.append(
                    {
                        "subject": key,
                        "resource_consumption": "none_invalid_original_token_skill",
                        "original_consumer": "33532→31674→79236: nonpositive level produces SkillData.CreateInvalid",
                    }
                )
                return
            if skills and skill_index != -1:
                if skill_index is None:
                    raise ValueError("召唤物尚未取得实际技能选择：" + key)
                if type(skill_index) is not int or not 0 <= skill_index < len(skills):
                    raise ValueError("召唤物技能选择超出原版槽位：" + key)
                skill = skills[skill_index]
                self.skill(
                    skill["skillId"],
                    reason,
                    skill.get("overridePrefabKey"),
                    level=skill_level,
                )
        except (ValueError, KeyError, IndexError, FileNotFoundError) as error:
            self.issue(key, f"{error}；请求来源：{reason}")

    def predefined_token(self, row, reason, *, card=False, skill_index=None):
        try:
            character = row["inst"]
            phase = character["phase"]
            if isinstance(phase, str):
                phase = {"PHASE_0": 0, "PHASE_1": 1, "PHASE_2": 2}[phase]
            if type(phase) is not int or not 0 <= phase <= 2:
                raise ValueError("预置单位精英阶段不是本版原始枚举")
            self.token(
                character["characterKey"],
                reason,
                phase,
                skill_index=row.get("skillIndex")
                if skill_index is None
                else skill_index,
                skill_level=row.get("mainSkillLvl", 0),
            )
            if card:
                self.token_art(character["characterKey"], phase, reason)
        except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
            self.issue(reason, f"预置单位资源输入不完整：{error}")

    def predefined_skill_resources(self, blackboard, reason):
        if self.level_data is None:
            raise ValueError("预置技能替换资源核对需要本场LevelData")
        alias = blackboard.get("key", {}).get("valueStr")
        character = blackboard.get("char", {}).get("valueStr")
        # Both original helpers return before selecting units when no filter is set.
        if not alias and not character:
            return
        # Both original preprocessors call Blackboard.GetInt31472, which
        # reads a Single and truncates it toward zero.
        number = blackboard["skill"]["value"]
        skill = struct.unpack("<f", struct.pack("<f", number))[0]
        if not -(2**31) <= skill < 2**31:
            raise ValueError("预置技能替换的skill超出原版整数索引范围")
        skill_index = int(skill)
        for field in ("predefines", "hardPredefines"):
            data = self.level_data.get(field) or {}
            for kind in ("tokenInsts", "tokenCards"):
                for row in data.get(kind) or []:
                    key = row["inst"]["characterKey"]
                    target_alias = row.get("alias") or key
                    if kind == "tokenInsts":
                        # 87207 combines two nonempty filters with OR.
                        selected = (alias and alias == target_alias) or (
                            character and character == key
                        )
                    else:
                        # 87206 filters predefined cards by both supplied keys.
                        selected = (not alias or alias == target_alias) and (
                            not character or character == key
                        )
                    if selected:
                        self.predefined_token(
                            row,
                            reason,
                            card=kind == "tokenCards",
                            skill_index=skill_index,
                        )

    def token_art(self, key, phase, reason):
        stem = "gamedata/excel/skin_table"
        root_type = "Torappu.SkinTable"
        defaults = (
            self.service_table_row(stem, root_type, key, section="buildinEvolveMap")
            or {}
        )
        eligible = [
            (int(stage), skin)
            for stage, skin in defaults.items()
            if int(stage) <= phase
        ]
        if not eligible:
            return
        skin_id = max(eligible)[1]
        skin = self.service_table_row(stem, root_type, skin_id, section="charSkins")
        if skin is None:
            raise ValueError("原版外观表缺少召唤物外观：" + skin_id)
        avatar = skin.get("m_avatarId")
        if avatar:
            self.hub("arts/charavatars/avatar_hub", avatar, f"{reason} token avatar")
        if skin.get("m_illustId"):
            # ArtCollection._TryLoadIllust65082 tries the battle variant first,
            # then the normal illustration, and may return false. Missing token
            # illustrations do not make its model or avatar optional.
            for suffix in ("b", ""):
                self.add(
                    f"arts/characters/{skin['charId']}/{skin['m_illustId']}{suffix}",
                    f"{reason} ArtCollection optional illustration",
                    optional=True,
                )

    def skill(self, key, reason, override=None, *, level=1):
        # 召唤物技能槽允许为空；原版不为缺少技能身份的槽请求资源。
        if not key:
            return
        try:
            data = self.service_table_row(
                "gamedata/excel/skill_table",
                "Torappu.SkillDataBundle",
                key,
            )
            if data is None:
                raise KeyError(key)
            self.audio_identities.add(key)
            if type(level) is not int:
                raise ValueError("技能最终档位必须是原版整数：" + key)
            if level <= 0 or not data["levels"]:
                return
            # SkillDataBundle.TryGetSkill33532 clamps the data-row index while
            # preserving the requested level. Tokens can have one shared row.
            row = data["levels"][min(level, len(data["levels"])) - 1]
            self.collect_audio_identities(row)
            prefab = override or row["prefabId"]
            # GatherSkill71732 checks SkillData.isValid32859 before requesting
            # an asset; an empty effective prefab key is a normal no-load case.
            if prefab:
                self.route("skill", prefab, reason)
                # The character menu asks ArtCollection for the icon of a
                # displayable active skill. A hub miss uses its default sprite.
                if row.get("name") and row.get("skillType") in (1, 2):
                    hub = "arts/skills/hub_skillicon"
                    icon = f"skill_icon_{data.get('iconId') or key}"
                    self.add(hub, reason)
                    if hub in self.roots:
                        sprite = self.hub_entry(hub, icon, self.roots[hub])
                        if sprite:
                            self.add(sprite, f"{reason}; {hub}[{icon}]")
        except (ValueError, KeyError, FileNotFoundError) as error:
            self.issue(key, error)

    def operator(
        self,
        selected,
        index=0,
        *,
        predefined_skin=None,
        predefined_modules=(),
        temporary=False,
    ):
        key = selected["id"]
        template = selected.get("template_id")
        entry = (
            self.catalog_row("templates", template)
            if template
            else self.catalog_row("operators", key)
        )
        if entry is None:
            self.issue(key, "冻结配置中的干员不在材料目录")
            return
        data = entry.get("character", entry)
        skin_id = selected["skin_id"]
        selected_skin = None
        if temporary and predefined_skin is None:
            path = f"/roguelike/topic_entry/temporary_operators/{index}"
            if entry["base_id"] != selected["base_id"]:
                raise DomainError(
                    "临时角色的身份与所选角色或模板不一致",
                    code="content.temporary_operator_invalid",
                    phase="planning",
                    path=path + "/base_id",
                )
            selected_skin = self.service_table_row(
                "gamedata/excel/skin_table",
                "Torappu.SkinTable",
                skin_id,
                section="charSkins",
            )
            if (
                selected_skin is None
                or selected_skin["charId"] != selected["base_id"]
                or (selected_skin.get("tmplId") and selected_skin["tmplId"] != template)
            ):
                raise DomainError(
                    f"外观 {skin_id} 不属于所选干员或角色模板",
                    code="content.temporary_operator_invalid",
                    phase="planning",
                    path=path + "/skin_id",
                )
            slot = selected["skill_index"]
            skills = data["skills"]
            if (
                slot >= len(skills)
                or (slot >= 0 and skills[slot]["skillId"] != selected.get("skill_id"))
                or (slot < 0 and selected.get("skill_id") is not None)
            ):
                raise DomainError(
                    "所选技能与原版技能槽不符",
                    code="content.temporary_operator_invalid",
                    phase="planning",
                    path=path + "/skill_index",
                )
        self.collect_audio_identities(data)
        phase = selected["phase"]
        try:
            prefab = data["phases"][phase]["characterPrefabKey"]
            self.route("character", prefab, f"operator {key} phase{phase}")
            skin = (
                selected_skin
                if selected_skin is not None
                else (
                    predefined_skin
                    if predefined_skin is not None
                    else entry["skin_data"].get(skin_id)
                )
            )
            if skin is None:
                raise ValueError(f"所选外观不在目录：{skin_id}")
            self.voice_skins[skin_id] = skin
            battle = skin.get("m_battleSkin")
            if not battle:
                raise ValueError(f"所选外观缺少原battleSkin：{skin_id}")
            skin_key = battle["skinOrPrefabId"]
            if battle["overwritePrefab"]:
                self.issue(skin_id, "overwritePrefab外观的资源接入尚未闭合")
            else:
                self.add(
                    f"battle/prefabs/skins/character/{prefab}/{skin_key}",
                    f"SkinDB[{skin_id}].m_battleSkin",
                )
            self.add(
                f"gamedata/bakemuzzledata/character/{prefab}_{skin_key}",
                f"SkinDB[{skin_id}] BakeMuzzle",
                optional=True,
            )
            if skin.get("m_portraitId"):
                # CharacterUtil.LoadCharPortrait (34124) resolves the ID
                # through the original sprite hub, including subdirectories.
                self.hub(
                    "arts/charportraits/portraits_hub",
                    skin["m_portraitId"],
                    f"SkinDB[{skin_id}].m_portraitId",
                )
            avatar = (
                selected_skin["m_avatarId"]
                if selected_skin is not None
                else selected["avatar_id"]
            )
            self.hub("arts/charavatars/avatar_hub", avatar, f"operator {key}")
            sub_profession = (
                entry["subProfessionId"]
                if temporary and entry
                else selected["sub_profession_id"]
            )
            self.hub(
                "arts/ui/subprofessionicon/icon_hub",
                f"sub_{sub_profession}_icon",
                f"operator {key}",
            )
            skill_id = selected["skill_id"]
            if skill_id is not None:
                skill = self.catalog_row("skills", skill_id)
                if skill is None:
                    raise ValueError(f"所选技能数据不存在：{skill_id}")
                level = skill["levels"][
                    min(selected["skill_level"], len(skill["levels"])) - 1
                ]
                self.collect_audio_identities(level)
                character_skill = next(
                    row for row in data["skills"] if row["skillId"] == skill_id
                )
                prefab_key = (
                    character_skill.get("overridePrefabKey") or level["prefabId"]
                )
                if prefab_key:
                    self.route(
                        "skill", prefab_key, f"SkillDB[{skill_id}] selected level"
                    )
                icon = skill.get("iconId") or skill_id
                self.hub(
                    "arts/skills/hub_skillicon", f"skill_icon_{icon}", f"operator {key}"
                )
            for token_key, show_card in (data.get("displayTokenDict") or {}).items():
                if show_card:
                    self.token_art(
                        token_key, phase, f"CharacterData[{key}].displayTokenDict"
                    )
            modules = (
                (selected["module"],) if selected.get("module") else predefined_modules
            )
            for module in modules:
                self.module(module, key, operator=selected)
            if selected.get("battle_masters"):
                from arkrogue.materials.catalog.battle_masters import master_catalog

                masters = master_catalog(
                    self.snapshot["catalog_sha256"],
                    state=self.materials.root.parents[1],
                )
                for master in selected["battle_masters"]:
                    definition = masters[master["id"]]
                    self.add(definition["source"], "所选机械师战斗精通")
                    candidate = next(
                        c
                        for c in definition["candidates"]
                        if c["level"] == master["level"]
                    )
                    self.consume(
                        candidate["talentData"], master["id"], operator=selected
                    )
            token = self.operator_token(data, selected, modules=modules)
            if token:
                self.token(
                    token,
                    f"CharacterData[{key}] converted token",
                    phase,
                    skill_index=selected["skill_index"],
                    skill_level=selected["skill_level"],
                )
        except (ValueError, KeyError, IndexError, TypeError, StopIteration) as error:
            self.issue(key, error)

    def predefined_character(self, row, reason):
        # The original converter supplies the map's CharacterInst, its skill and
        # explicit skin. A missing skin is resolved by SkinDB (79236 -> 28443).
        inst = row["inst"]
        key, phase = inst["characterKey"], inst["phase"]
        template = row.get("tmplId")
        try:
            entry = (
                self.catalog_row("templates", template, required=True)
                if template
                else self.catalog_row("operators", key, required=True)
            )
            skin_id = row.get("skinId") or entry["default_template_skin"]
            if not skin_id:
                defaults = entry["default_skins"]
                default_phase = max(int(p) for p in defaults if int(p) <= phase)
                skin_id = defaults[str(default_phase)]
            skin = entry["skin_data"].get(skin_id)
            if skin is None:
                skin = self.service_table_row(
                    "gamedata/excel/skin_table",
                    "Torappu.SkinTable",
                    skin_id,
                    section="charSkins",
                )
                if skin is None:
                    raise KeyError(skin_id)
            character = entry.get("character", entry)
            slot = row["skillIndex"]
            level = row["mainSkillLvl"]
            skill = (
                character["skills"][slot]["skillId"]
                if slot >= 0 and level > 0
                else None
            )
            selected = {
                "id": key,
                "base_id": key,
                "template_id": template,
                "phase": phase,
                "level": inst["level"],
                "potential_rank": inst["potentialRank"],
                "skin_id": skin_id,
                "avatar_id": skin["m_avatarId"],
                "sub_profession_id": character["subProfessionId"],
                "skill_index": slot,
                "skill_id": skill or None,
                "skill_level": level,
            }
            modules = []
            for module in row.get("uniEquipIds") or ():
                module_id = module["key"]
                definition = self.catalog_row("modules", module_id)
                if (
                    definition
                    and definition["char_id"] == key
                    and definition["raw"]["type"] == 0
                    and definition["raw"]["typeName1"] == "ORIGINAL"
                    and definition["battle_data"] is None
                ):
                    # Signed presets can carry a default badge with no battle parts.
                    # Leave the LevelData intact for the original converter.
                    continue
                modules.append({"id": module_id, "level": module["level"]})
            self.operator(selected, predefined_skin=skin, predefined_modules=modules)
            if row.get("masterInfos"):
                self.issue(reason, "预置干员的战斗精通资源尚未映射")
            self.consume(row.get("overrideTalents"), reason, operator=selected)
            self.consume(row.get("overrideSkillBlackboard"), reason, operator=selected)
        except (KeyError, ValueError, IndexError, FileNotFoundError) as error:
            self.issue(reason, f"预置干员 {key} 的原版依赖无法解析：{error}")

    def talent_candidate(self, bundle, operator):
        candidates = []
        for candidate in bundle.get("candidates") or []:
            condition = candidate["unlockCondition"]
            if type(condition) is not dict:
                raise ValueError("天赋候选缺少原版解锁条件")
            phase, level = condition["phase"], condition["level"]
            potential = candidate["requiredPotentialRank"]
            if (
                operator["phase"] > phase
                or (operator["phase"] == phase and operator["level"] >= level)
            ) and operator["potential_rank"] >= potential:
                candidates.append(((phase, level, potential), candidate))
        return max(candidates, key=lambda row: row[0])[1] if candidates else None

    def operator_token(self, data, selected, *, modules=None):
        # Original _ConvertInternal79236 applies equipment talent overrides,
        # then the last nonempty talent tokenKey, then selected skill override.
        tokens = []
        for bundle in data.get("talents") or []:
            candidate = self.talent_candidate(bundle, selected)
            tokens.append(candidate.get("tokenKey") if candidate else None)
        if modules is None:
            modules = (selected["module"],) if selected.get("module") else ()
        for module in modules:
            phases = self.catalog_row("modules", module["id"], required=True)[
                "battle_data"
            ]["phases"]
            phase = next(
                (row for row in phases if row["equipLevel"] == module["level"]), None
            )
            for part in phase["parts"] if phase else []:
                if (
                    part.get("isToken")
                    or part.get("target") not in (3, 4)
                    or part.get("validInGameTag") not in (None, "", self.game_tag)
                ):
                    continue
                candidate = self.talent_candidate(
                    part.get("addOrOverrideTalentDataBundle") or {}, selected
                )
                if not candidate or not candidate.get("tokenKey"):
                    continue
                if candidate.get("validModeIndices"):
                    raise ValueError("召唤天赋的特殊模式限定尚未映射")
                index = candidate["talentIndex"]
                if index == -1 and part["target"] == 3:
                    tokens.append(candidate["tokenKey"])
                elif type(index) is int and 0 <= index < len(tokens):
                    tokens[index] = candidate["tokenKey"]
                else:
                    raise ValueError("模组召唤天赋的覆盖位置未映射")
        token = next((key for key in reversed(tokens) if key), None)
        for skill in data.get("skills") or []:
            if skill["skillId"] == selected.get("skill_id") and skill.get(
                "overrideTokenKey"
            ):
                token = skill["overrideTokenKey"]
        return token

    def module(self, selected, character, *, operator=None):
        key = selected["id"]
        try:
            data = self.catalog_row("modules", key, required=True)
            if not data["selectable"] or data["char_id"] != character:
                raise ValueError("模组没有当前干员可用的原版战斗配置")
            phases = [
                phase
                for phase in data["battle_data"]["phases"]
                if phase["equipLevel"] == selected["level"]
            ]
            if len(phases) != 1:
                raise ValueError("模组等级不能唯一定位原始配置")
            self.collect_audio_identities(phases[0])
            # TryGetEquipSetting71688按装备身份加载公共表现配置；part.resKey
            # 只覆盖各效果部件。原版允许装备没有独立的表现配置。
            self.add(
                ROUTES["equip"] + key, f"TryGetEquipSetting module {key}", optional=True
            )
            # GetEquipPath71807 consumes each selected phase part's resKey.
            # Tag-conditioned parts stay within this selected module/level;
            # original code decides which to instantiate at runtime.
            for part in phases[0]["parts"]:
                if part.get("resKey"):
                    self.route(
                        "equip",
                        part["resKey"],
                        f"module {key} level{selected['level']}",
                    )
                resources = {
                    name: value
                    for name, value in part.items()
                    if name != "addOrOverrideTalentDataBundle"
                }
                self.consume(
                    resources,
                    f"module {key} level{selected['level']}",
                    operator=operator,
                )
            # ArtCollection.TryGetEquipDirectionSprite64101 reads the original
            # UniEquipData.typeIcon field (+0x30), not uniEquipIcon (+0x20).
            icon = data["raw"].get("typeIcon")
            if icon and icon != "original":
                self.hub("arts/ui/uniequipdirection/pic_hub", icon, f"module {key}")
        except (ValueError, KeyError, TypeError) as error:
            self.issue(f"module {key}", error)
