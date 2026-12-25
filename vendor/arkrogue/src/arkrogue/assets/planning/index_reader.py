"""Battle resource selection paths and stock tables."""

from arkrogue.materials.formats.index_reader import (
    Materials as Materials,
    ObjectReader as MaterialObjectReader,
    ResourceIndex as ResourceIndex,
    normalized as normalized,
    pointers as pointers,
    sha256 as sha256,
    level_actions as level_actions,
)

from .consumers import CREATE_BUFF_WITH_OVERRIDE_EFFECT, SPLIT_DAMAGE
from .script_references import ScriptResolver


ROUTES = {
    "character": "battle/prefabs/characters/",
    "enemy": "battle/prefabs/enemies/",
    "token": "battle/prefabs/[uc]tokens/",
    "skill": "battle/prefabs/[uc]skills/",
    "projectile": "battle/prefabs/[uc]projectiles/",
    "effect": "battle/prefabs/effects/",
    "card_effect_plugin": "arts/ui/[uc]battlecommon/ui_battle_plugin/cardeffect/",
    "card_animation": "arts/ui/[uc]battlecommon/ui_battle_plugin/cardeffect/cardanim/",
    "tile": "battle/prefabs/[uc]tiles/",
    "ability": "battle/prefabs/[uc]dynamicabilities/",
    "globalbuff": "battle/prefabs/[uc]globalbuffs/",
    "environment": "battle/prefabs/[uc]envsystems/",
    "equip": "battle/prefabs/[uc]equips/",
}
DIALOGUE_ACTION_HOLDER = "config/dialogue_command_holder"
LEVEL_DIALOGUE_KEYS = ("dialog_before_battle", "dialog_after_battle")
# ResourceCollector.GatherExtraEffects71673 / DefaultEffects62953, then the
# original EPBreak table's common presentation. These are mode-independent.
COMMON_EFFECTS = (
    "common_empty",
    "common_char_birth_01",
    "common_char_die_01",
    "common_call_start_01",
    "common_enemy_die_01",
    "common_buff_parry_01",
    "tile_forbidden",
    "common_buff_parry_02",
    "map_duoren_door_sign_01",
    "map_duoren_sign_buff_01",
    "map_duoren_sign_buff_02",
    "common_refresh_bullet_01",
    "buff_stun",
    "common_darkdamage_hit",
    "common_firedamage_debuff",
    "common_firedamage_hit",
    "common_nerve_injury_01_hit",
    "common_waterelementexplosion",
    "common_waterdamage_debuff",
    "common_waterdamage_hit",
    "buff_defdown",
)
# Direct original loads reached by public initialization. Keep the consumer
# alongside its path so these roots are independent of selected units/relics.
PUBLIC_SERVICE_ROOTS = {
    "DynamicConfig.Load43270": "config/config",
    "LocalizationPreference.ReloadConfig37670": "i18n/local_pref",
    "StringMap.LoadStringMap37705": "i18n/string_map",
    "PunctuationRuleProvider._LoadRules222157": "config/hgpunctuationlinebreakingrules",
    "AbFontResourceRegistry._EnsureInited": "premain/abfontconfig",
    "LuaManager._DoLoadEntryScript36434": "gamedata/[uc]lua/entry.lua",
    "TorappuPCInputHelper._InitWithEventSystem": "mouse/pc_mouse_mgr",
}
COMMON_ROOTS = (
    *PUBLIC_SERVICE_ROOTS.values(),
    "battle/[pack]common/prefabs/ui",
    "ui/[uc]pc/setting/pc_key_card",  # PCKeyCardUIButtonDisplay._InitIfNot127295
    "avg/timeline/prefab/playabledirector",
    "arts/charavatars/avatar_hub",
    "arts/enemies/ahub_enemy_icons",
    "arts/skills/hub_skillicon",
    "arts/ui/subprofessionicon/icon_hub",
    "arts/ui/uniequipdirection/pic_hub",
    "config/buff_template_holder",
    "config/tnode_buff_template_holder",
    "gamedata/[uc]lua/globalconfig.lua",
)
# TableConfig paths are fixed-version facts. The final suffix is obtained from
# the complete index, never computed from a guessed C# type name.
TABLE_STEMS = {
    "CharacterDB": "gamedata/excel/character_table",
    "CharMetaDB": "gamedata/excel/char_meta_table",
    "CharMasterDB": "gamedata/excel/char_master_table",
    "CharPatchDB": "gamedata/excel/char_patch_table",
    "FavorDB": "gamedata/excel/favor_table",
    "BattleUniEquipDB": "gamedata/excel/battle_equip_table",
    "SkillDB": "gamedata/excel/skill_table",
    "RangeDB": "gamedata/excel/range_table",
    "SkinDB": "gamedata/excel/skin_table",
    "EnemyDB": "gamedata/levels/enemydata/enemy_database",
    "EnemyHandBookDB": "gamedata/excel/enemy_handbook_table",
    "TokenDB": "gamedata/excel/token_table",
    "RoguelikeTopicDB": "gamedata/excel/roguelike_topic_table",
    "BuffDB": "gamedata/buff_table",
    "BuffTemplateDB": "gamedata/battle/buff_template_data",
    "EPBreakBuffDB": "gamedata/battle/ep_breakbuff_table",
    "InitTextDB": "gamedata/excel/init_text",
    "MainTextDB": "gamedata/excel/main_text",
    "DisplayMetaDB": "gamedata/excel/display_meta_table",
    "GameDataConstsDB": "gamedata/excel/gamedata_const",
    "UniEquipDB": "gamedata/excel/uniequip_table",
    "BattleMiscDB": "gamedata/battle/battle_misc_table",
    "LevelScriptDB": "gamedata/battle/level_script_table",
    "StageDB": "gamedata/excel/stage_table",
    "CampaignDB": "gamedata/excel/campaign_table",
    "CharWordDB": "gamedata/excel/charword_table",
    "HandbookInfoDB": "gamedata/excel/handbook_info_table",
    "TorappuAudioDB": "gamedata/excel/audio_data",
}
SERVICE_TABLE_STEMS = ("gamedata/story/story_variables",)


def walk_strings(value, path="", *, skip_db_buffs=False):
    if isinstance(value, str) and value:
        yield path, value
    elif isinstance(value, dict):
        if skip_db_buffs and value.get("loadFromDB") and value.get("buffKey"):
            return
        override_buff_effect = skip_db_buffs and value.get("$type") in (
            CREATE_BUFF_WITH_OVERRIDE_EFFECT,
            f"{CREATE_BUFF_WITH_OVERRIDE_EFFECT}, Assembly-CSharp",
        )
        for key, item in value.items():
            if override_buff_effect:
                if key == "_effectKey":
                    continue
                if key == "_buff" and isinstance(item, dict):
                    item = {
                        field: child
                        for field, child in item.items()
                        if field != "overrideEffectKey"
                    }
            if (
                key == "_originEffect"
                and value.get("$type")
                == "Torappu.Battle.Action.Nodes+AssignEffectKeyBySkinId, Assembly-CSharp"
            ):
                # Execute98991 以该字段为键读取黑板字符串，再按外观替换。
                continue
            if (
                key == "_damageConfig"
                and isinstance(item, dict)
                and value.get("$type")
                in (SPLIT_DAMAGE, f"{SPLIT_DAMAGE}, Assembly-CSharp")
                and "hitEffectKey" in item
            ):
                # 命中特效由动作消费者根据 createEffect 选择。
                item = {
                    field: child
                    for field, child in item.items()
                    if field != "hitEffectKey"
                }
            yield from walk_strings(item, f"{path}.{key}", skip_db_buffs=skip_db_buffs)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from walk_strings(
                item, f"{path}[{index}]", skip_db_buffs=skip_db_buffs
            )


class ObjectReader(MaterialObjectReader):
    def __init__(self, reader, index, materials, cache=None, **options):
        super().__init__(
            reader,
            index,
            materials,
            cache,
            scripts=ScriptResolver(
                reader, index, materials, reader_factory=options.get("reader_factory")
            ),
            **options,
        )
