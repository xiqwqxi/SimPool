"""Stage, dialogue, opera, and audio resource selection."""

from __future__ import annotations

import json
import re

from arkrogue.assets.planning.dialogue import dialogue_commands, dialogue_signal
from arkrogue.assets.planning.consumers import ACTION_PREFIX, action_resources
from arkrogue.assets.planning.rune_blackboard import read_blackboard
from arkrogue.core.errors import DomainError
from arkrogue.assets.planning.index_reader import (
    DIALOGUE_ACTION_HOLDER,
    LEVEL_DIALOGUE_KEYS,
    level_actions,
    normalized,
)


def scene_for_level(pairs, level_id):
    matches = [value for key, value in (pairs or {}).items() if key.lower() == level_id]
    if len(matches) > 1:
        raise ValueError("BattleMiscDB场景映射大小写归一后不唯一")
    if not matches:
        return level_id
    value = matches[0]
    return value if isinstance(value, str) else value["sceneId"]


class StagesPlanningMixin:
    def opera(self, key, reason):
        # OperaController.LoadOperaCommands79453 uses GetLevelOperaConfigPath72999.
        try:
            name = normalized("config/leveloperaconfig/" + key)
            self.add(name, reason)
            if name not in self.roots:
                return
            asset = self.roots[name]
            commands = self.asset_fact(
                "opera_commands", asset, lambda: self.read_opera_commands(asset)
            )
            for command in commands:
                nodes = json.loads(command["operaNodes"]["SerializedState"])
                if type(nodes) is not list:
                    raise ValueError("原版剧情节点必须为序列化列表")
                for node in nodes:
                    node_type = node.get("$type", "") if type(node) is dict else ""
                    subject = f"{name} command[{command['key']}]"
                    node_class = node_type.split(",", 1)[0]
                    if node_class == "Torappu.Battle.Opera.PlayEffect":
                        effect = node.get("_effectKey")
                        if not isinstance(effect, str) or not effect:
                            raise ValueError("剧情的 PlayEffect 缺少原版特效编号")
                        self.route("effect", effect, subject)
                    elif node_class in {
                        "Torappu.Battle.Opera.CreateBuffToCertainId",
                        "Torappu.Battle.Opera.CreateBuffInArea",
                    }:
                        if type(node.get("_buff")) is not dict:
                            raise ValueError(
                                "剧情的 CreateBuffToCertainId 缺少原版Buff记录"
                            )
                        # _id selects an existing actor; only BuffData adds resources.
                        self.consume(node["_buff"], subject)
                    elif node_class in {
                        "Torappu.Battle.Opera.MoveCamera",
                        "Torappu.Battle.Opera.RewriteTileOptionsInArea",
                    }:
                        # 80087/80134 alter the existing camera and tile options.
                        continue
                    else:
                        self.issue(
                            subject, f"剧情节点 {node_type!r} 的资源消费尚未映射"
                        )
        except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
            self.issue(name, error)

    def read_opera_commands(self, asset):
        configs = [
            data["_commands"]
            for _, kind, data in self.objects.graph(asset)
            if kind == "MonoBehaviour" and "_commands" in data
        ]
        if len(configs) != 1 or not isinstance(configs[0], list):
            raise ValueError("原版剧情配置的命令列表不能唯一定位")
        return configs[0]

    def read_level(self, asset, *, include_map_grid=False, include_schedule=False):
        from arkrogue.materials.formats.signed_assets import verify_signature
        from arkrogue.materials.formats.flat_tables import read_level_inputs

        raw = self.objects.text(asset)
        verify_signature(raw, self.public_key)
        return read_level_inputs(
            raw,
            self.table_reader.schema,
            include_map_grid=include_map_grid,
            include_schedule=include_schedule,
        )

    def level(self):
        rogue = self.snapshot.get("roguelike", {})
        mode_id = rogue.get("topic_id")
        self.collect_level_resources(
            self.snapshot["stage"]["level_id"],
            rogue.get("entry", {}).get("box_layout"),
            mode_id=mode_id,
        )

    def collect_level_resources(self, level_id, layout=None, *, mode_id=None):
        level_id = level_id.lower()
        name = "gamedata/levels/" + level_id
        try:
            self.add(name, "frozen stage.level_id")
            asset = self.index.asset(name)
            result = self.asset_fact(
                "level_v5",
                asset,
                lambda: self.read_level(asset),
                complete=lambda value: not value["unparsed_selected_fields"],
            )
            for error in result["unparsed_selected_fields"]:
                self.issue(name, error)
            data = result["resource_references"]
            self.level_data = data
            self.collect_audio_identities(data)
            scene = scene_for_level(self.level_scene_pairs(), level_id)
            self.scene_name = f"scenes/{scene}/{scene.rsplit('/', 1)[-1]}"
            self.add(self.scene_name, "LevelUtils.GetSceneName/ResourceRouter")
            for row in data["enemy_db_references"]:
                path = row.get("input_path")
                self.enemy(
                    row["id"],
                    path or f"LevelData.enemyDbRefs[{row['id']}]",
                    row["level"] or 0,
                    row.get("overwritten_resource_fields"),
                    use_db=row["useDb"],
                    input_path=path,
                )
            for index, row in enumerate(data.get("legacy_enemies", [])):
                # GatherEnemy (72893) routes the inline enemy's key, while
                # get_keyInLevel (32167) prefers its alias for action lookup.
                self.enemy(
                    row["alias"] or row["key"],
                    f"LevelData.enemies[{index}]",
                    resource_override={
                        "prefabKey": row["key"],
                        "levelType": row["levelType"],
                        "skills": row["skills"],
                        "talentBlackboard": row["talentBlackboard"],
                    },
                    use_db=False,
                )
            self.level_predefined_characters(data, mode_id)
            for field in ("predefines", "hardPredefines"):
                for kind in ("tokenInsts", "tokenCards"):
                    for row in (data.get(field) or {}).get(kind) or []:
                        self.predefined_token(
                            row,
                            row.get("input_path", f"LevelData.{field}.{kind}"),
                            card=kind == "tokenCards",
                        )
            assets_many = getattr(self.index, "assets_many", None)
            if assets_many is not None:
                from . import ROUTES

                assets_many(
                    [ROUTES["tile"] + row["tileKey"] for row in data["tiles"]]
                    + [
                        "gamedata/levels/" + box["source_level_id"].lower()
                        for box in (layout or {}).get("boxes", [])
                    ]
                )
            for row in data["tiles"]:
                self.route(
                    "tile",
                    row["tileKey"],
                    row.get("input_path", "LevelData.mapData.tiles"),
                )
            for box in (layout or {}).get("boxes", []):
                self.add(
                    "gamedata/levels/" + box["source_level_id"].lower(), "宝箱原版模板"
                )
                self.token(
                    box["type"],
                    "手动宝箱布局",
                    box["phase"],
                    skill_index=box["skill_index"],
                    skill_level=box["skill_level"],
                )
                for enemy in box["enemies"]:
                    self.enemy(
                        enemy["id"],
                        "宝箱原版分支",
                        enemy["level"],
                        enemy["override"],
                        use_db=enemy["use_db"],
                    )
            for index, buff in enumerate(data.get("globalBuffs") or []):
                if (
                    type(buff) is not dict
                    or type(buff.get("prefabKey")) is not str
                    or not buff["prefabKey"]
                ):
                    self.issue(name, f"关卡第 {index + 1} 项全局效果缺少有效的资源编号")
                    continue
                self.route(
                    "globalbuff",
                    buff["prefabKey"],
                    f"LevelData.globalBuffs[{index}].prefabKey",
                )
            if data.get("operaConfig"):
                self.opera(data["operaConfig"], "LevelData.operaConfig")
            self.level_stories(data)
            self.level_dialogues(data)
            if data.get("cameraPlugin"):
                if mode_id is None:
                    self.issue(name, "关卡相机插件资源核对缺少主题身份")
                else:
                    # RoguelikeBattleUtil.LoadCameraPlugin87486 formats this
                    # path from the input topic and LevelData.cameraPlugin.
                    plugin = normalized(data["cameraPlugin"])
                    self.add(
                        f"ui/rogueliketopic/topics/{mode_id}/cameraplugin/{plugin}",
                        "RoguelikeBattleUtil.LoadCameraPlugin87486",
                    )
        except DomainError:
            raise
        except (ValueError, KeyError, FileNotFoundError) as error:
            self.issue(name, error)

    def level_stories(self, data):
        # The STORY and TUTORIAL coroutines (73476, 73490) both pass key to AVG.
        for path, action in level_actions(data):
            if action.get("actionType") not in (2, 3, "STORY", "TUTORIAL"):
                continue
            key = action.get("key")
            if not key:
                self.issue(path, "原版剧情动作缺少剧情编号")
                continue
            self.battle_story(key, path)

    def battle_story(self, key, reason):
        self.add("gamedata/story/" + key, reason)
        self.add(
            "ui/[uc]common/cutin_controller", "AVGCharacterCutinPanel._InitCutinIfNot"
        )
        self.add(
            "premain/[pack]premainpanel/video_player",
            "AVGVideoPanel.OnReset → VideoManager.InstaniateMediaPlayer44102",
        )

    def level_dialogues(self, data):
        requested = [
            (path + ".key", action["key"])
            for path, action in level_actions(data)
            if action.get("actionType") == 11 and action.get("key")
        ]
        config = read_blackboard(data.get("config_blackboard") or ())
        requested.extend(
            (f"LevelData.options.configBlackBoard[{key}]", value)
            for key in LEVEL_DIALOGUE_KEYS
            if (value := config.get(key, {}).get("valueStr"))
        )
        self.prepare_dialogues(requested)

    def prepare_dialogues(self, requested):
        if not requested:
            return
        for resource in ("dialog_panel", "option_btn", "playback_text"):
            self.add(
                "battle/[pack]common/prefabs/ui/dialoguepanel/" + resource,
                "UIDialogueState.OnInit / DialogPanel.Init",
            )
        visited = set()
        for path, key in requested:
            try:
                signal = dialogue_signal(key)
            except ValueError as error:
                self.issue(path, error)
                continue
            self.dialogue(signal, path, visited)

    def dialogue(self, signal, path, visited):
        try:
            name = normalized("gamedata/story/" + signal).removesuffix(".txt")
            self.add(name, path)
            if name not in self.roots:
                raise ValueError(f"原版对话文本不存在：{name}")
            if name in visited:
                return
            visited.add(name)
            asset = self.roots[name]
            commands = self.asset_fact(
                "battle_dialogue_commands_v1",
                asset,
                lambda: list(dialogue_commands(self.objects.text(asset))),
            )
            for number, command, args in commands:
                reason = f"{name}:{number} [{command}]"
                if command in {"name", "isavatarright", "avatarid"}:
                    # DialogPanel._ExecuteDialog (85576) reads these as speaker
                    # attributes. Only avatarId can add a sprite reference.
                    avatar = args.get("avatarId")
                    if avatar:
                        self.hub("arts/charavatars/avatar_hub", avatar, reason)
                elif command == "summonenemy":
                    self.enemy(args["enemyId"], reason, level=0)
                elif command == "summontrap":
                    key = args["charId"]
                    slot = int(args.get("skillIndex", "-1"))
                    if args.get("isChar", "false").lower() == "true":
                        self.predefined_character(
                            {
                                "inst": {
                                    "characterKey": key,
                                    "phase": 0,
                                    "level": 1,
                                    "potentialRank": 0,
                                },
                                "skillIndex": slot,
                                "mainSkillLvl": 1,
                            },
                            reason,
                        )
                    else:
                        self.token(key, reason, 0, skill_index=slot, skill_level=1)
                elif command == "createeffect":
                    key = args["key"]
                    self.route("effect", key, reason)
                    self.audio_identities.add("null." + key)
                elif command == "executeactionarray":
                    self.dialogue_action(args["key"], reason)
                elif command == "changesignal" and args.get("signal"):
                    self.dialogue(args["signal"], path, visited)
                elif command in {
                    "header",
                    "end",
                    "dialog",
                    "decision",
                    "delay",
                    "condition",
                    "predicate",
                    "true",
                    "changesignal",
                    "finisheffect",
                    "withdraw",
                    "setposition",
                    "camerafocusto",
                    "camerascale",
                    "playanim",
                    "resetcamera",
                    "move",
                    "timescale",
                    "camerashake",
                }:
                    continue
                else:
                    self.issue(reason, "该原版对话命令的资源消费或玩法状态尚未核对")
        except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
            self.issue(path, error)

    def dialogue_action(self, key, reason):
        # DialogController 85410/85442 resolves the ID in the original holder.
        self.add(DIALOGUE_ACTION_HOLDER, reason)
        asset = self.roots.get(DIALOGUE_ACTION_HOLDER)
        if asset is None:
            return

        def read_commands():
            holders = [
                data["_actionCommands"]
                for _, kind, data in self.objects.graph(asset)
                if kind == "MonoBehaviour" and "_actionCommands" in data
            ]
            if len(holders) != 1:
                raise ValueError("原版对话动作表不能唯一定位")
            return holders[0]

        commands = self.asset_fact(
            "battle_dialogue_action_commands", asset, read_commands
        )
        matches = [command for command in commands if command["actionId"] == key]
        if len(matches) != 1:
            raise ValueError(f"原版对话动作编号不能唯一定位：{key}")
        command = matches[0]
        board = {
            name: row["valueStr"]
            for name, row in read_blackboard(command["blackboard"] or ()).items()
            if "valueStr" in row
        }
        nodes = json.loads(command["actionArray"]["SerializedState"])
        if not isinstance(nodes, list):
            raise ValueError(f"原版对话动作数组格式无效：{key}")
        for node in nodes:
            kind = node["$type"].split(",", 1)[0]
            if kind == ACTION_PREFIX + "CreateEffect":
                self.emit_consumers(
                    action_resources(node, board), reason, self.follow_reference
                )
            elif kind in {
                ACTION_PREFIX + "CreateNoSourceBuff",
                ACTION_PREFIX + "CreateBuffInRange",
            }:
                self.consume(node["_buff"], reason)
            elif kind not in {
                ACTION_PREFIX + "SwitchMode",
                ACTION_PREFIX + "FinishBuffsById",
            }:
                self.issue(reason, f"原版对话动作 {kind!r} 的资源消费尚未映射")

    def level_predefined_characters(self, data, mode_id=None):
        # GatherFromLevelData (72834) always touches the base character instances.
        # LoadComposeHardPredefine (34313) only replaces the character card array.
        sources = [("predefines", "characterInsts")]
        options = data.get("predefined_card_options") or {}
        difficulty = self.snapshot.get("stage", {}).get("difficulty")
        selectable = options.get("isPredefinedCardsSelectable")
        hard = options.get("isHardTrainingLevel") and data.get("hardPredefines")
        if not selectable:
            # GenPredefinedCardsToInject (34447) selects this array before
            # any card visibility Rune. Theme preparation can lack difficulty.
            if difficulty != 2 or not hard:
                sources.append(("predefines", "characterCards"))
            if hard and difficulty in (None, 2):
                sources.append(("hardPredefines", "characterCards"))
        for field, kind in sources:
            for ordinal, row in enumerate((data.get(field) or {}).get(kind) or ()):
                self.predefined_character(row, f"LevelData.{field}.{kind}[{ordinal}]")

    def hidden_group(self, group, reason):
        if not isinstance(group, str) or not group:
            raise ValueError("隐藏波次组必须有原版字符串key")
        if self.level_data is None:
            raise ValueError("隐藏波次校验需要本场LevelData")
        actions = [
            action
            for _, action in level_actions(self.level_data)
            if action.get("hiddenGroup") == group
        ]
        # LHiddenGroupEnable87727 adds a name; Scheduler.CheckActionEnabled73337
        # tests each existing action against that set. An unmatched name creates
        # no action. level() already plans the level's enemy/resource references.
        self.feature_classifications.append(
            {
                "subject": reason,
                "key": "level_hidden_group_enable",
                "resource_consumption": "existing_level_schedule",
                "hidden_group": group,
                "matching_actions": len(actions),
            }
        )

    def audio_tables(self):
        from arkrogue.materials.catalog.audio_data import (
            _extra_ui_signals,
            read_audio_data,
        )

        audio_db = self.table_fact(
            "audio",
            "gamedata/excel/audio_data",
            lambda: read_audio_data(self.table_reader),
        )
        relative = "Arknights_Data/level4"
        source = self.materials.verify(relative)
        ui = self.fact(
            "ui_audio",
            [relative, source["sha256"]],
            lambda: list(_extra_ui_signals(self.table_reader)),
        )
        return audio_db, ui

    def add_character_voice_roots(self, roots):
        assets_many = getattr(self.index, "assets_many", None)
        if assets_many is not None:
            assets_many(root["logical_name"] for root in roots)
        lookup_bundle = self.materials.bundle
        checked_bundles: dict[int, bool] = {}
        missing_packages: set[str] = set()
        for root in roots:
            name = root["logical_name"]
            asset = self.index.asset(name, allow_missing=True)
            root["indexed"] = asset is not None
            root["available"] = False
            if asset is None:
                continue

            available = True
            for bundle_id in self.index.closure({asset["bundle_id"]}):
                package = self.index.bundles[bundle_id]["name"]
                if bundle_id not in checked_bundles:
                    try:
                        lookup_bundle(package)
                    except FileNotFoundError:
                        missing_packages.add(package)
                        checked_bundles[bundle_id] = False
                    except ValueError as error:
                        self.issue(package, error)
                        checked_bundles[bundle_id] = False
                    else:
                        checked_bundles[bundle_id] = True
                if not checked_bundles[bundle_id]:
                    available = False
                if package in missing_packages:
                    root.setdefault("missing_bundle", package)

            root["available"] = available
            if available:
                self.add(name, root["reason"], optional=True)
        self.audio_plan["unavailable_character_voice_packages"] = sorted(
            missing_packages
        )

    def audio_bank_index(self, data, source):
        from arkrogue.materials.catalog.audio_data import index_audio_banks

        key = ("audio_bank_index", source["sha256"])
        if key not in self.table_cache:

            def build():
                common, cues, identities = index_audio_banks(data)
                return (
                    sorted(common),
                    {key: sorted(names) for key, names in cues.items()},
                    {key: sorted(names) for key, names in identities.items()},
                )

            common, cues, identities = self.cached_fact("audio_bank_index", key, build)
            self.table_cache[key] = (
                set(common),
                {key: set(names) for key, names in cues.items()},
                {key: set(names) for key, names in identities.items()},
            )
        return self.table_cache[key]

    def audio(self, resource_context=None, *, include_duel=False):
        from arkrogue.materials.catalog.audio_data import (
            character_voice_roots,
            originally_absent_clip,
            plan_battle_audio,
        )

        if self.level_data is None:
            self.issue("original_audio", "所选LevelData尚未成功解析，无法规划原版音频")
            return
        try:
            # 增益中的数据库敌人编号也可能只是筛选／治疗目标，不能据此
            # 准备本场并未出现的首领音频；实际敌人由关卡和生成引用登记。
            selected_enemies = {row[0] for row in self.enemy_ids}
            audio_identities = {
                value
                for value in self.audio_identities
                if not re.match(r"enemy_\d+_", value) or value in selected_enemies
            }
            parsed_tables = self.audio_tables() if self.references is not None else None
            bank_index = None
            if parsed_tables is not None:
                data, source = parsed_tables[0]
                bank_index = self.audio_bank_index(data, source)
            self.audio_plan = plan_battle_audio(
                self.table_reader,
                self.snapshot if resource_context is None else resource_context,
                self.level_data,
                audio_identities=audio_identities,
                required_banks=self.required_audio_banks,
                parsed_tables=parsed_tables,
                include_duel=include_duel,
                include_boss_entry=self.has_boss,
                bank_index=bank_index,
            )
            self.audio_plan.pop("query", None)
            assets_many = getattr(self.index, "assets_many", None)
            if assets_many is not None:
                assets_many(root["logical_name"] for root in self.audio_plan["roots"])
            for root in self.audio_plan["roots"]:
                if originally_absent_clip(root, self.index):
                    self.audio_plan.setdefault("unavailable_original_clips", []).append(
                        root
                    )
                else:
                    self.add(root["logical_name"], root["reason"])
            if self.voice_skins:
                stem = "gamedata/excel/charword_table"
                voices = self.table(stem, "Torappu.CharWordTable")
                skins = [
                    {
                        key: skin[key]
                        for key in ("charId", "tmplId", "voiceId", "voiceType")
                        if key in skin
                    }
                    for skin in self.voice_skins.values()
                ]
                voice_roots = character_voice_roots(voices, skins)
                self.audio_plan["character_voice_roots"] = voice_roots
                self.add_character_voice_roots(voice_roots)
            for issue in self.audio_plan["issues"]:
                self.issue(issue["subject"], issue["reason"])
        except DomainError:
            raise
        except (ValueError, KeyError, FileNotFoundError) as error:
            self.issue("original_audio", error)
