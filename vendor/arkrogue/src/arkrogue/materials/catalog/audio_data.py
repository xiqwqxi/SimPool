"""Select original audio bank references for the frozen battle's object graph."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import struct

from arkrogue.materials.catalog.store import TableReader
from arkrogue.materials.formats.index_reader import level_actions, normalized
from arkrogue.materials.formats.signed_assets import verify_signature


_AUDIO_TYPE = "Torappu.Audio.Middleware.Data.TorappuAudioData"
_BANK_FIELDS = ("bgmBanks", "soundFXBanks", "soundFXCtrlBanks", "snapshotBanks")
# These exact references are known to be absent in the original resources.
# Check each mapping in the current index; unrelated AudioDB rows do not change
# this behavior. A newly indexed clip must be prepared normally.
# AudioClipManager.LoadSound (58983) returns AudioAsset.EMPTY for a null clip.
_ABSENT_TILE_CLIPS = {
    (
        "audio/sound_beta_2/ambience/a_bat/a_bat_fltgrdp",
        "AudioDB battle.ON_ENVSYS_TRIGGER_TILE.env_038_act47side.tile_float.sounds.asset",
    ),
    (
        "audio/sound_beta_2/ambience/a_bat/a_bat_fltgrdwn",
        "AudioDB battle.ON_ENVSYS_TRIGGER_TILE.env_038_act47side.tile_drop.sounds.asset",
    ),
}
# AudioSignals..cctor 64339, consumed by BattleAudioLoader.PreloadOthers 71579.
_COMMON_SIGNALS = {
    "ON_GAME_START",
    "ON_MODIFIER_HEAL",
    "ON_MODIFIER_COST",
    "ON_ENEMY_REACHED_EXIT",
    "ON_DAMAGE_BLOCK",
    "ON_MODIFIER_CHAR_LIMIT",
    "ON_MODIFIER_LIFE_POINT",
    "ON_ENEMY_ALERT",
    "ON_PIN_MARK",
    "ON_MODIFIER_MAX_COST",
    "ON_GAME_RESTART",
}
_CATEGORY_SIGNALS = {
    "ON_UNIT_BORN",
    "ON_UNIT_DEAD",
    "ON_CHARACTER_WITHDRAW",
    "ON_CHARACTER_LOCATE",
}
# Original EP-break and AbilityEventCounter preload these shared signals.
_PUBLIC_AUDIO_IDENTITIES = {
    "ep_break_sanity_audio",
    "ep_break_water_audio",
    "ep_break_fire_audio",
    "ep_break_dark_audio",
    "ep_break_anger_audio",
    "SPARE_SHOT",
}

# BattleAudioLoader..cctor 72784 initializes BATTLE_CHARWORD_TYPES with these
# eight CharWordShowType values. ResourceUrls 26807–26811 supply the prefixes.
_BATTLE_VOICE_TYPES = frozenset(range(13, 21))
_VOICE_GROUP_PATHS = {
    1: "voice_cn",
    2: "voice",
    3: "voice_en",
    4: "voice_kr",
    5: "voice_custom",
}


BOOTSTRAP_AUDIO_SCRIPT_ID = 17532


def character_voice_roots(table, skins):
    """Prepare cues for the signed table default and its per-character fallback."""
    words = {}
    for row in table["charWords"].values():
        if row["placeType"] in _BATTLE_VOICE_TYPES and row["voiceAsset"]:
            words.setdefault(row["wordKey"], []).append(row)
    languages = {
        key: entry
        for entry in table["voiceLangDict"].values()
        for key in entry["wordkeys"]
    }
    roots = {}
    for skin in skins:
        key = skin.get("tmplId") or skin["charId"]
        keys = [key]
        # VoiceQuery.GetBaseWordKey 45340 selects an ALL override. ILLUST
        # depends on the cue; prepare both candidates and let the game choose.
        if skin.get("voiceId") and skin.get("voiceType") in (1, 2):
            keys = (
                [skin["voiceId"]] if skin["voiceType"] == 2 else [key, skin["voiceId"]]
            )
        for key in keys:
            entry = languages.get(key)
            if entry is None:
                continue
            choices = entry["voiceLangInfoDataDict"]
            language = choices.get(table["defaultLangType"])
            if language is None:
                fallback = table["charDefaultTypeDict"].get(entry["charId"])
                language = choices.get(fallback)
            if language is None:
                continue
            group = table["voiceLangTypeDict"][language["voiceLangType"]]["groupType"]
            if group == 6:
                prefix = language["voicePath"]
            else:
                prefix = f"audio/sound_beta_2/{_VOICE_GROUP_PATHS[group]}/"
            for word in words.get(language["wordkey"], ()):
                name = (prefix + word["voiceAsset"]).lower()
                roots.setdefault(name, f"CharWordDB[{word['charWordId']}].voiceAsset")
    return [
        {"logical_name": name, "reason": reason}
        for name, reason in sorted(roots.items())
    ]


def originally_absent_clip(root, index):
    clip_reference = (root["logical_name"], root["reason"])
    return (
        clip_reference in _ABSENT_TILE_CLIPS
        and index.asset(root["logical_name"], allow_missing=True) is None
    )


class _AudioReader(TableReader):
    def fields(self, name):
        # Unpack_BGMBank40195/SoundFXBank40198 omit Bank's protected runtime
        # middleware/atom list and private caches; only public fields occupy slots.
        fields = super().fields(name)
        return [field for field in fields if field["attributes"] & 7 == 6]


def read_audio_data(reader):
    """Return original bank dictionaries and verified TextAsset provenance.

    Only reference selection uses this result. Absent numeric settings stay absent;
    this module does not reconstruct playback defaults or audio mixing behavior.
    """
    raw, source = reader.extract_text("gamedata/excel/audio_data")
    verify_signature(raw, reader.public_key)
    table = _AudioReader(raw[128:], reader.schema)
    try:
        root = table.indirect(0)
        fields = table.fields(_AUDIO_TYPE)
        result = {}
        for name in (*_BANK_FIELDS, "bankAlias", "musics"):
            index = next(i for i, field in enumerate(fields) if field["name"] == name)
            value = table.value(table.field(root, index), fields[index]["type"], name)
            if name in _BANK_FIELDS:
                banks = {}
                for bank in value or []:
                    key = bank["name"]
                    if not key or key in banks:
                        raise ValueError(f"原版音频 bank 名为空或重复：{name}/{key}")
                    banks[key] = bank
                result[name] = banks
            else:
                result[name] = value
        source = {
            **source,
            "signature_verified": True,
            "encoding": "RSA-MD5/FlatBuffer",
        }
        return result, source
    finally:
        table.close()


def _extra_ui_signals(reader):

    relative = "Arknights_Data/level4"
    raw = reader.read_file(relative)
    environment = reader.unity.Environment()
    environment.load_file(raw, name="level4")
    scene = next(
        file for file in environment.files.values() if hasattr(file, "objects")
    )
    data = scene.objects[304].get_raw_data()
    if struct.unpack_from("<iq", data, 16) != (1, BOOTSTRAP_AUDIO_SCRIPT_ID):
        raise ValueError("原版 BattleAudioLoader 的脚本引用变化")
    name_size = struct.unpack_from("<i", data, 28)[0]
    offset = (32 + name_size + 3) & ~3
    count = struct.unpack_from("<i", data, offset)[0]
    offset += 4
    if not 0 <= count <= 64:
        raise ValueError("原版额外 UI 音频信号数量无效")
    signals = []
    for _ in range(count):
        size = struct.unpack_from("<i", data, offset)[0]
        offset += 4
        if size < 0 or offset + size > len(data):
            raise ValueError("原版额外 UI 音频信号越界")
        signals.append(data[offset : offset + size].decode("utf-8"))
        offset = (offset + size + 3) & ~3
    if offset != len(data):
        raise ValueError("原版 BattleAudioLoader 存在未解释字段")
    return signals, {
        "relative_path": relative,
        "file_sha256": hashlib.sha256(raw).hexdigest(),
        "path_id": 304,
        "object_sha256": hashlib.sha256(data).hexdigest(),
        "field": "_extraUISignals",
        "signals": signals,
    }


def _battle_identities(snapshot, level, additional):
    identities = set(_PUBLIC_AUDIO_IDENTITIES)
    for row in snapshot["operators"]:
        for field in ("id", "base_id", "template_id", "skill_id"):
            if row.get(field):
                identities.add(row[field])
        if row.get("module"):
            identities.add(row["module"]["id"])
    identities.update(row["id"] for row in level.get("enemy_db_references") or [])

    def predefined(value):
        if isinstance(value, dict):
            if value.get("characterKey"):
                identities.add(value["characterKey"])
            for child in value.values():
                predefined(child)
        elif isinstance(value, list):
            for child in value:
                predefined(child)

    for field in ("predefines", "hardPredefines"):
        predefined(level.get(field))
    identities.update(
        value for value in additional or () if isinstance(value, str) and value
    )
    return identities


@lru_cache(maxsize=16384)
def _audio_identity_digest(value):
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def plan_battle_audio(
    reader,
    snapshot: dict,
    level: dict,
    *,
    audio_identities: set[str] | None = None,
    required_banks: set[str] | None = None,
    parsed_tables=None,
    include_duel=False,
    include_boss_entry=False,
    bank_index=None,
) -> dict:
    """Select public banks and banks named by this battle's source identities.

    The caller supplies identifiers from the selected, traversed resource graph,
    including abilities, projectiles and buffs. It also supplies required banks
    called directly by the selected mode's native code.
    """
    if parsed_tables is None:
        parsed_tables = read_audio_data(reader), _extra_ui_signals(reader)
    (data, source), (ui_signals, ui_source) = parsed_tables
    identities = sorted(_battle_identities(snapshot, level, audio_identities))
    explicit_banks = dict.fromkeys(
        "battle.ON_CUSTOM_TRIGGER" + ("." + action["key"] if action.get("key") else "")
        for _, action in level_actions(level)
        if action.get("actionType") == 4
    )
    for key in (*explicit_banks, level.get("bgmEvent"), level.get("environmentSe")):
        if key:
            normalized(key)
    query = {
        # Object scans also produce arbitrary strings. Preserve exact matches
        # without writing those source strings into portable theme evidence.
        "identities": sorted(_audio_identity_digest(value) for value in identities),
        "direct_assets": [
            normalized(value)
            for value in identities
            if value.lower().startswith("audio/")
        ],
        "required_banks": sorted(required_banks or ()),
        "explicit_banks": list(explicit_banks),
        "bgm": level.get("bgmEvent"),
        "environment": level.get("environmentSe"),
        "include_duel": bool(
            include_duel or snapshot.get("stage", {}).get("node_type") == 262144
        ),
        "include_boss_entry": bool(include_boss_entry),
    }
    return {
        **evaluate_audio_query(data, ui_signals, query, bank_index=bank_index),
        "source": source,
        "ui_signal_source": ui_source,
        "selection_scope": "原公共预载与当前配置、关卡及已遍历资源的原始音频标识",
        "audio_identities": identities,
        "query": query,
    }


def index_audio_banks(data):
    """Index the exact original bank selectors, including dotted unit prefixes."""
    names = set(data["bankAlias"] or {})
    for kind in _BANK_FIELDS:
        names.update(data[kind])
    common = set()
    cues = {}
    identities = {}
    for name in names:
        parts = name.split(".")
        if len(parts) < 2:
            continue
        identities.setdefault(_audio_identity_digest(name), set()).add(name)
        if parts[0] == "battle":
            if (
                parts[1] in _COMMON_SIGNALS
                or parts[1] == "ON_PREDEFINED_LOCATION"
                or (
                    parts[1] in _CATEGORY_SIGNALS
                    and parts[-1] in {"char", "enemy", "token"}
                )
            ):
                common.add(name)
            for end in range(3, len(parts) + 1):
                key = _audio_identity_digest(".".join(parts[2:end]))
                identities.setdefault(key, set()).add(name)
        elif parts[0] == "ui":
            cues.setdefault(parts[1], set()).add(name)
    return common, cues, identities


def evaluate_audio_query(data, ui_signals, query, *, bank_index=None):
    """Resolve the current audio roots using only bank tables and logical keys."""
    issues = []
    roots = {}
    selected = set()
    visiting = set()
    visited_nodes = set()

    def add_asset(asset, reason):
        if not asset:
            return
        roots.setdefault(asset.lower(), reason)

    def select_bank(name, required=False, kinds=_BANK_FIELDS, *, subject=None):
        node = (name, kinds)
        if node in visited_nodes:
            return
        if node in visiting:
            raise ValueError(f"原版音频 bank 引用成环：{name}")
        visiting.add(node)
        found = False
        alias = (data["bankAlias"] or {}).get(name)
        if alias:
            found = True
            select_bank(alias, required=True, subject=subject)
        for kind in kinds:
            bank = data[kind].get(name)
            if bank is None:
                continue
            found = True
            if kind == "bgmBanks":
                for field in ("intro", "loop"):
                    add_asset(bank.get(field), f"AudioDB {name}.{field}")
            elif kind == "soundFXBanks":
                for sound in bank.get("sounds") or []:
                    add_asset(sound.get("asset"), f"AudioDB {name}.sounds.asset")
            elif kind == "soundFXCtrlBanks":
                # SoundFXCtrlBank._InitTargetBank (58945) resolves one alias and
                # searches for a SoundFXBank. Play (58944) skips a missing target.
                target = bank.get("targetBank")
                sound = (data["bankAlias"] or {}).get(target, target)
                if sound in data["soundFXBanks"]:
                    for clip in data["soundFXBanks"][sound].get("sounds") or []:
                        add_asset(clip.get("asset"), f"AudioDB {sound}.sounds.asset")
            else:
                target = bank.get("hookSoundFxBank")
                if target:
                    select_bank(
                        target, required=True, kinds=("soundFXBanks",), subject=subject
                    )
        if required and not found:
            issues.append(
                {
                    "subject": subject or name,
                    "reason": "原版音频表中缺少所需 bank：" + name,
                }
            )
        visiting.remove(node)
        visited_nodes.add(node)
        selected.add(name)

    for name in query["required_banks"]:
        select_bank(name, required=True)

    # Scheduler._DoPlayBGM (73496) passes key as the original audio sub-signal.
    for name in query["explicit_banks"]:
        select_bank(name)

    bgm = query["bgm"]
    if query["include_duel"]:
        # 决斗准备阶段另外请求normal03；保留完整原版bank的intro和loop。
        select_bank("battle.ON_GAME_READY.normal03", required=True)
    if query["include_boss_entry"]:
        # GatherEnemy 72893 preloads ON_BOSS_ENTER for EnemyData.isBoss.
        select_bank("battle.ON_BOSS_ENTER")
    if bgm:
        select_bank("battle.ON_GAME_READY." + bgm, required=True)
    else:
        select_bank("battle.ON_GAME_READY")
    if query["environment"]:
        select_bank("battle.ON_ENV_SHOW." + query["environment"])
    for name in ("battle.ON_GAME_OVER.WIN", "battle.ON_GAME_OVER.LOSE"):
        select_bank(name, required=True)
    # 原版 InputModule 的页签点击路径直接调用 PlayUI，不在资源图的序列化信号中。
    select_bank("ui.ON_TAB_SWITCH_BTN_CLICK", required=True)
    for name in query["direct_assets"]:
        add_asset(name, "Selected resource graph audio asset")
    common, cues, identities = (
        bank_index if bank_index is not None else index_audio_banks(data)
    )
    candidates = set(common)
    for key in ui_signals:
        candidates.update(cues.get(key, ()))
    for key in query["identities"]:
        candidates.update(identities.get(key, ()))
    for name in sorted(candidates):
        select_bank(name)
    return {
        "roots": [
            {"logical_name": name, "reason": reason}
            for name, reason in sorted(roots.items())
        ],
        "issues": issues,
        "selected_banks": sorted(selected),
    }
