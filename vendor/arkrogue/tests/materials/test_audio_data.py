"""Check source-driven battle audio selection."""

import unittest
from unittest.mock import patch

from arkrogue.materials.catalog import audio_data


class AudioSelectionTests(unittest.TestCase):
    def test_portable_audio_query_excludes_unrelated_raw_strings(self):
        local_path = r"C:\Example\client"
        result = audio_data.plan_battle_audio(
            None,
            {"operators": []},
            {},
            parsed_tables=((self.data, {}), ([], {})),
            audio_identities={local_path, "audio/clip"},
        )
        self.assertNotIn(local_path, str(result["query"]))
        self.assertEqual(result["query"]["direct_assets"], ["audio/clip"])

    def test_snapshot_alias_and_control_bank_share_the_original_sound_target(self):
        self.data["snapshotBanks"]["battle.ON_GAME_START"] = {
            "hookSoundFxBank": "profile.alias"
        }
        self.data["bankAlias"]["profile.alias"] = "profile.sound"
        self.data["soundFXBanks"]["profile.sound"] = {
            "sounds": [{"asset": "audio/shared/alias"}]
        }
        self.data["soundFXCtrlBanks"]["battle.ON_ENEMY_ALERT"] = {
            "targetBank": "profile.sound"
        }
        result = self.select()
        self.assertEqual(result["issues"], [])
        self.assertEqual(
            sum(row["logical_name"] == "audio/shared/alias" for row in result["roots"]),
            1,
        )

    def test_sound_control_skips_missing_and_non_sound_targets(self):
        event = "battle.ON_HIT.selected_projectile"
        target = "profile.control_target"
        self.data["soundFXCtrlBanks"][event] = {"targetBank": target}
        self.data["bgmBanks"][target] = {"loop": "audio/unrelated_music"}

        missing = self.select()
        self.assertFalse(missing["issues"])
        self.assertNotIn(
            "audio/unrelated_music", {row["logical_name"] for row in missing["roots"]}
        )

        self.data["bankAlias"][target] = "profile.sound"
        self.data["soundFXBanks"]["profile.sound"] = {
            "sounds": [{"asset": "audio/control_sound"}]
        }
        present = self.select()
        self.assertFalse(present["issues"])
        self.assertIn(
            "audio/control_sound", {row["logical_name"] for row in present["roots"]}
        )

    def test_shared_elemental_and_event_counter_audio_are_prepared(self):
        for signal, identity, path in [
            ("ON_BUFF_START", "ep_break_anger_audio", "audio/battle/anger"),
            ("ON_TALENT_TRIGGER", "SPARE_SHOT", "audio/battle/spare_shot"),
        ]:
            self.data["soundFXBanks"][f"battle.{signal}.{identity}"] = {
                "sounds": [{"asset": path}]
            }
        roots = {row["logical_name"] for row in self.select()["roots"]}
        self.assertTrue({"audio/battle/anger", "audio/battle/spare_shot"} <= roots)

    def setUp(self):
        self.snapshot = {
            "stage": {"node_type": 1},
            "operators": [{"id": "other_operator", "skill_id": "other_skill"}],
        }
        self.level = {
            "bgmEvent": "other_music",
            "enemy_db_references": [{"id": "other_enemy"}],
        }
        self.data = {
            "bgmBanks": {
                "battle.ON_GAME_READY.other_music": {
                    "intro": "audio/music/other_intro",
                    "loop": "audio/music/other_loop",
                },
                "battle.ON_GAME_OVER.WIN": {"intro": "audio/music/win"},
                "battle.ON_GAME_OVER.LOSE": {
                    "intro": "audio/music/failed_intro_voice",
                },
            },
            "soundFXBanks": {
                "ui.ON_TAB_SWITCH_BTN_CLICK": {
                    "sounds": [{"asset": "audio/ui/tab_switch"}],
                },
                "battle.ON_UNIT_BORN.other_enemy": {
                    "sounds": [{"asset": "audio/enemy/born"}],
                },
                "battle.ON_CAST.other_skill": {
                    "sounds": [{"asset": "audio/voice_cn/other_operator/cast"}],
                },
                "battle.ON_HIT.selected_projectile": {
                    "sounds": [{"asset": "audio/effects/selected_hit"}],
                },
                "battle.ON_CAST.unselected_skill": {
                    "sounds": [{"asset": "audio/effects/unselected_cast"}],
                },
            },
            "soundFXCtrlBanks": {},
            "snapshotBanks": {},
            "bankAlias": {},
        }

    def select(self, **options):
        with (
            patch.object(audio_data, "read_audio_data", return_value=(self.data, {})),
            patch.object(audio_data, "_extra_ui_signals", return_value=([], {})),
        ):
            return audio_data.plan_battle_audio(
                None,
                self.snapshot,
                self.level,
                audio_identities={"selected_projectile"},
                **options,
            )

    def test_snapshot_hook_can_reference_same_named_sound_bank(self):
        key = "battle.ON_HIT.selected_projectile"
        self.data["snapshotBanks"][key] = {"hookSoundFxBank": key}
        result = self.select()
        self.assertFalse(result["issues"])
        self.assertIn(
            "audio/effects/selected_hit", {r["logical_name"] for r in result["roots"]}
        )

    def test_alias_cycle_still_fails(self):
        key = "battle.ON_HIT.selected_projectile"
        self.data["bankAlias"].update({key: "cycle", "cycle": key})
        with self.assertRaisesRegex(ValueError, "引用成环"):
            self.select()

    def test_selection_follows_current_identities_without_a_profile_whitelist(self):
        result = self.select()
        roots = {row["logical_name"] for row in result["roots"]}
        self.assertFalse(result["issues"])
        self.assertIn("audio/music/other_loop", roots)
        self.assertIn("audio/enemy/born", roots)
        self.assertIn("audio/effects/selected_hit", roots)
        self.assertIn("audio/ui/tab_switch", roots)
        self.assertNotIn("audio/effects/unselected_cast", roots)

    def test_banks_keep_explicit_voice_assets(self):
        result = self.select()
        roots = {row["logical_name"] for row in result["roots"]}
        self.assertIn("audio/music/failed_intro_voice", roots)
        self.assertIn("audio/voice_cn/other_operator/cast", roots)

    def test_a_missing_required_music_bank_is_reported(self):
        self.level["bgmEvent"] = "missing_music"
        result = self.select()
        self.assertTrue(result["issues"])
        self.assertEqual(
            result["issues"][0]["subject"], "battle.ON_GAME_READY.missing_music"
        )

    def test_native_mode_bank_is_required_and_resolves_to_its_clip(self):
        bank = "ui.ON_SANDBOX_V2_GRISNDAMAGE"
        missing = self.select(required_banks={bank})
        self.assertEqual([row["subject"] for row in missing["issues"]], [bank])
        self.data["soundFXBanks"][bank] = {
            "sounds": [{"asset": "audio/ui/base_damage"}]
        }
        present = self.select(required_banks={bank})
        self.assertFalse(present["issues"])
        self.assertIn(
            "audio/ui/base_damage", {row["logical_name"] for row in present["roots"]}
        )

    def test_duel_preparation_music_keeps_intro_and_loop(self):
        self.snapshot["stage"]["node_type"] = 262144
        self.data["bgmBanks"]["battle.ON_GAME_READY.normal03"] = {
            "intro": "audio/music/duel_intro",
            "loop": "audio/music/duel_loop",
        }
        result = self.select()
        paths = {r["logical_name"] for r in result["roots"]}
        self.assertTrue({"audio/music/duel_intro", "audio/music/duel_loop"} <= paths)
        self.assertFalse(result["issues"])

    def test_boss_entry_preloads_the_original_alias_bank(self):
        self.data["bankAlias"]["battle.ON_BOSS_ENTER"] = "battle.ON_GAME_READY.normal03"
        self.data["bgmBanks"]["battle.ON_GAME_READY.normal03"] = {
            "intro": "audio/music/boss_intro",
            "loop": "audio/music/boss_loop",
        }
        normal = {row["logical_name"] for row in self.select()["roots"]}
        boss = {
            row["logical_name"] for row in self.select(include_boss_entry=True)["roots"]
        }
        self.assertEqual(
            boss - normal, {"audio/music/boss_intro", "audio/music/boss_loop"}
        )

    def test_scheduled_audio_resolves_original_keys(self):
        self.data["bgmBanks"]["battle.ON_CUSTOM_TRIGGER.stock"] = {
            "loop": "audio/music/stock"
        }
        self.level["branches"] = {
            "stock": {"phases": [{"actions": [{"actionType": 4, "key": "stock"}]}]}
        }
        result = self.select()
        self.assertFalse(result["issues"])
        self.assertIn(
            "audio/music/stock", {row["logical_name"] for row in result["roots"]}
        )


class CharacterVoiceSelectionTests(unittest.TestCase):
    def test_selects_battle_cues_by_skin_identity_and_original_language(self):
        def word(key, name, place_type):
            return {
                "wordKey": key,
                "charWordId": f"{key}_{name}",
                "voiceAsset": f"{key}/{name}",
                "placeType": place_type,
            }

        def language(character, key, voice_type, path=None):
            return {
                "wordkeys": [key],
                "charId": character,
                "voiceLangInfoDataDict": {
                    voice_type: {
                        "wordkey": key,
                        "voiceLangType": voice_type,
                        "voicePath": path,
                    }
                },
            }

        table = {
            "charWords": {
                "base": word("base", "start", 13),
                "template": word("template", "select", 15),
                "skin": word("skin", "place", 16),
                "skin_trust": word("skin", "trust", 9),
                "collab": word("collab", "skill", 17),
            },
            "voiceLangDict": {
                "base": language("base", "base", 2),
                "template": language("base", "template", 1),
                "skin": language("base", "skin", 2),
                "collab": language("collab", "collab", 6, "Audio/Linkage/"),
            },
            "defaultLangType": 2,
            "charDefaultTypeDict": {"base": 1, "collab": 6},
            "voiceLangTypeDict": {
                1: {"groupType": 2},
                2: {"groupType": 1},
                6: {"groupType": 6},
            },
        }
        skins = [
            {"charId": "base", "tmplId": "template"},
            {"charId": "base", "voiceType": 2, "voiceId": "skin"},
            {"charId": "collab"},
        ]
        self.assertEqual(
            [
                row["logical_name"]
                for row in audio_data.character_voice_roots(table, skins)
            ],
            [
                "audio/linkage/collab/skill",
                "audio/sound_beta_2/voice/template/select",
                "audio/sound_beta_2/voice_cn/skin/place",
            ],
        )


if __name__ == "__main__":
    unittest.main()
