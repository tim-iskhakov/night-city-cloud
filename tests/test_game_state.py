import json
import server
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from server import GameStore, Handler, OpenAICompatibleGM, AIConfigError, SKILL_CATALOG, parse_roll_directive, resolve_check, resolve_roll_turn


class RollDirectiveParsingTests(unittest.TestCase):
    def test_extracts_hidden_check_request_and_keeps_narration(self):
        text = "Ты замечаешь запертую дверь. Проверь Восприятие, СЛ 15.\n[[ROLL|skill=Восприятие|stat=INT|dv=15]]"
        narration, request = parse_roll_directive(text)
        self.assertEqual(narration, "Ты замечаешь запертую дверь. Проверь Восприятие, СЛ 15.")
        self.assertEqual(request, {"skill": "Восприятие", "stat": "INT", "target": 15})

    def test_extracts_campaign_state_proposal_without_showing_marker(self):
        text = (
            "На телефоне всплывает адрес барахолки.\n"
            '[[STATE_UPDATE]]{"objective":"Найти куртку на рынке","addClues":["За рынком есть старый вход в метро"],'
            '"addContacts":[{"name":"Вера","detail":"Продавец у восточного навеса"}]}[[/STATE_UPDATE]]'
        )
        narration, proposal = server.parse_campaign_update(text)
        self.assertEqual(narration, "На телефоне всплывает адрес барахолки.")
        self.assertEqual(proposal, {
            "objective": "Найти куртку на рынке",
            "addClues": ["За рынком есть старый вход в метро"],
            "addContacts": [{"name": "Вера", "detail": "Продавец у восточного навеса"}],
        })

    def test_campaign_ending_is_an_approval_gated_resolution_proposal(self):
        text = ('Финал: Далтон уезжает с кочевниками.\n'
                '[[STATE_UPDATE]]{"phase":"resolution","ending":"Далтон спасён; данные куртки переданы Фалько."}[[/STATE_UPDATE]]')
        narration, proposal = server.parse_campaign_update(text)
        self.assertEqual(narration, "Финал: Далтон уезжает с кочевниками.")
        self.assertEqual(proposal, {"phase": "resolution", "ending": "Далтон спасён; данные куртки переданы Фалько."})

    def test_campaign_ending_without_resolution_phase_is_rejected(self):
        text = '[[STATE_UPDATE]]{"phase":"climax","ending":"История закончена."}[[/STATE_UPDATE]]'
        _, proposal = server.parse_campaign_update(text)
        self.assertEqual(proposal, {"phase": "climax"})

    def test_bad_optional_field_does_not_discard_valid_campaign_update_fields(self):
        text = (
            "Ты находишь адрес.\n"
            '[[STATE_UPDATE]]{"objective":"Найти Далтона","addClues":["Адрес в Мегабашне H4"],"phase":"epilogue","addContacts":"не список"}[[/STATE_UPDATE]]'
        )
        narration, proposal = server.parse_campaign_update(text)
        self.assertEqual(narration, "Ты находишь адрес.")
        self.assertEqual(proposal, {"objective": "Найти Далтона", "addClues": ["Адрес в Мегабашне H4"]})

    def test_malformed_items_inside_lists_are_dropped_not_the_whole_proposal(self):
        text = (
            "На столе лежат записи.\n"
            '[[STATE_UPDATE]]{"addClues":["Верный след", 15, ""],"addContacts":[{"name":"Мария","detail":"Валентино"},'
            '{"name":""},{"detail":"без имени"}]}[[/STATE_UPDATE]]'
        )
        _, proposal = server.parse_campaign_update(text)
        self.assertEqual(proposal, {
            "addClues": ["Верный след"],
            "addContacts": [{"name": "Мария", "detail": "Валентино"}],
        })

    def test_valid_place_ids_survive_invalid_and_duplicate_items(self):
        text = (
            '[[STATE_UPDATE]]{"addPlaces":["jacket-stans-warehouse","bad id",'
            '"jacket-stans-warehouse","jacket-toms-diner"],"addClues":["След"]}[[/STATE_UPDATE]]'
        )
        _, proposal = server.parse_campaign_update(text)
        self.assertEqual(proposal, {
            "addClues": ["След"],
            "addPlaces": ["jacket-stans-warehouse", "jacket-toms-diner"],
        })

    def test_ending_with_invalid_phase_is_dropped_but_other_fields_survive(self):
        text = '[[STATE_UPDATE]]{"phase":"финал","ending":"Итог","objective":"Уехать из города"}[[/STATE_UPDATE]]'
        _, proposal = server.parse_campaign_update(text)
        self.assertEqual(proposal, {"objective": "Уехать из города"})

    def test_does_not_create_pending_check_without_exact_directive(self):
        narration, request = parse_roll_directive("Сделай проверку Восприятия против СЛ 15.")
        self.assertEqual(narration, "Сделай проверку Восприятия против СЛ 15.")
        self.assertIsNone(request)


class GMContextBudgetTests(unittest.TestCase):
    def test_prompt_builder_bounds_large_native_sheet_and_event_history(self):
        state = {
            "campaignName": "Длинная кампания", "playerName": "Вика", "scenario": "jacket",
            "scene": {"title": "Склад", "description": "Встреча"},
            "character": {
                "name": "Мика", "role": "Соло", "hp": 20, "maxHp": 40,
                "redNative": {"system": "red", "version": 1, "privateBlob": "HIDDEN_NATIVE_" * 40_000},
            },
            "events": [{"id": str(index), "kind": "action", "actor": "Вика", "text": "OLD_EVENT_" * 10_000} for index in range(18)],
            "tracker": {"objective": "Найти улику", "clues": [], "contacts": []},
        }

        original_state = json.loads(json.dumps(state))
        messages = OpenAICompatibleGM().build_messages(state)
        context = messages[1]["content"]

        self.assertLessEqual(len(context.encode("utf-8")), server.GM_CONTEXT_MAX_BYTES + 128)
        self.assertLessEqual(sum(len(message["content"].encode("utf-8")) for message in messages), server.GM_PROMPT_MAX_BYTES)
        self.assertNotIn("HIDDEN_NATIVE_", context)
        self.assertNotIn("OLD_EVENT_" * 100, context)
        self.assertIn("Мика", context)
        self.assertEqual(state, original_state)


class GameStateTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.session = self.store.create_session("Куртка: первая вылазка", "Вика")

    def tearDown(self):
        self.store.close()

    def test_new_campaign_starts_with_the_template_tracker(self):
        expected = server.CAMPAIGN_CATALOG["jacket"]["start"]
        self.assertEqual(self.session["tracker"]["objective"], expected["objective"])
        self.assertEqual(self.session["tracker"]["clues"], expected["clues"])
        self.assertEqual(self.session["tracker"]["contacts"], expected["contacts"])
        self.assertEqual(len(self.session["tracker"]["mapPoints"]), 1)
        self.assertEqual(self.session["tracker"]["mapPoints"][0]["id"], "jacket-stans-warehouse")

    def test_player_can_manually_update_objective_clue_and_contact(self):
        state = self.store.update_tracker({
            "objective": "Найти фиксёра на Кабуки",
            "addClues": ["Встреча после полуночи"],
            "addContacts": [{"name": "Тая", "detail": "Диспетчер у доков"}],
        })

        expected = server.CAMPAIGN_CATALOG["jacket"]["start"]
        self.assertEqual(state["tracker"]["objective"], "Найти фиксёра на Кабуки")
        self.assertEqual(state["tracker"]["clues"], [*expected["clues"], "Встреча после полуночи"])
        self.assertEqual(state["tracker"]["contacts"], [*expected["contacts"], {"name": "Тая", "detail": "Диспетчер у доков"}])

    def test_legacy_campaign_without_tracker_loads_with_default_tracker(self):
        legacy = self.store.get_state()
        legacy.pop("tracker")
        self.store._save(legacy)

        state = self.store.get_state()

        self.assertEqual(state["tracker"], {
            "objective": "Найти памятную куртку",
            "clues": [],
            "contacts": [],
            "mapPoints": [],
        })

    def test_single_session_has_no_login_or_other_players(self):
        state = self.store.get_state()
        self.assertEqual(state["playerName"], "Вика")
        self.assertEqual(state["scenario"], "jacket")
        self.assertIsNone(state["character"])
        self.assertNotIn("players", state)
        self.assertNotIn("roomCode", state)
        self.assertNotIn("token", state)

    def test_player_can_create_character_in_single_session(self):
        character = self.store.set_character({
            "name": "Мика", "role": "Соло", "hp": 35, "maxHp": 35,
            "humanity": 60, "luck": 6, "stats": {"REF": 8, "BODY": 6},
        })
        self.assertEqual(character["name"], "Мика")
        self.assertEqual(character["stats"]["REF"], 8)
        self.assertEqual(self.store.get_state()["character"]["role"], "Соло")

    def test_character_stores_skill_ranks_and_defaults_untrained_skills_to_zero(self):
        character = self.store.set_character({
            "name": "Мика", "role": "Соло", "skills": {"Поиск информации": 4},
        })
        self.assertEqual(character["name"], "Мика")
        self.assertEqual(character["skills"]["Поиск информации"], 4)
        self.assertEqual(character["skills"]["Восприятие"], 0)
        self.assertEqual(len(character["skills"]), 66)

    def test_character_allows_zero_hit_points(self):
        character = self.store.set_character({"name": "Мика", "role": "Соло", "hp": 0, "maxHp": 35})

        self.assertEqual(character["hp"], 0)
        self.assertEqual(character["maxHp"], 35)

    def test_imported_character_armor_is_validated_and_restored(self):
        character = self.store.set_character({
            "name": "Мика", "role": "Соло",
            "armor": {"body": {"current": 5, "max": 7}, "head": {"current": 2, "max": 3}},
        })

        self.assertEqual(character["armor"], {
            "body": {"current": 5, "max": 7},
            "head": {"current": 2, "max": 3},
        })
        with self.assertRaisesRegex(ValueError, "ОС брони"):
            self.store.set_character({"name": "Мика", "role": "Соло", "armor": {"body": {"current": 9, "max": 7}}})

    def test_legacy_character_edit_preserves_maximum_hit_points(self):
        self.store.set_character({"name": "Мика", "role": "Соло", "hp": 18, "maxHp": 40})

        edited = self.store.set_character({"name": "Мика", "role": "Соло", "hp": 18})

        self.assertEqual(edited["maxHp"], 40)

    def test_legacy_character_edit_preserves_biography_when_omitted(self):
        self.store.set_character({"name": "Мика", "role": "Соло", "biography": "Выросла в Кабуки."})

        edited = self.store.set_character({"name": "Мика", "role": "Соло"})

        self.assertEqual(edited["biography"], "Выросла в Кабуки.")

    def test_native_weapon_reference_survives_sheet_normalization_and_combat_updates(self):
        character = self.store.set_character({
            "name": "Мика", "role": "Соло",
            "sheet": {"weapons": [{
                "name": "Средний пистолет", "skill": "Короткоствольное оружие", "damage": "2d6",
                "ammo": 7, "capacity": 12, "rof": 2, "source": "kuznitsa", "nativeKey": "pistol.normal:1",
                "nativeAmmoKey": "basic.medium",
            }]},
        })

        self.assertEqual(character["sheet"]["weapons"][0]["nativeKey"], "pistol.normal:1")
        self.assertEqual(character["sheet"]["weapons"][0]["source"], "kuznitsa")
        self.assertEqual(character["sheet"]["weapons"][0]["nativeAmmoKey"], "basic.medium")

        updated = self.store.set_character({"name": "Мика", "role": "Соло"})

        self.assertEqual(updated["sheet"]["weapons"][0]["nativeKey"], "pistol.normal:1")

    def test_character_persists_inventory_cyberware_and_notes(self):
        character = self.store.set_character({
            "name": "Мика", "role": "Соло", "gear": "Тяжёлый пистолет\\nМедиапластырь",
            "cyberware": "Кибероптика", "notes": "Должна фиксеру 200 эдди",
        })
        self.assertEqual(character["gear"], "Тяжёлый пистолет\\nМедиапластырь")
        self.assertEqual(character["cyberware"], "Кибероптика")
        self.assertEqual(character["notes"], "Должна фиксеру 200 эдди")

    def test_character_preserves_full_native_red_sheet_across_legacy_edits(self):
        red_native = {
            "system": "red", "version": 1,
            "identity": {"name": "Мика", "alias": "Ноль"},
            "customSections": [{"title": "Личные заметки", "rows": ["Спрятала чип"]}],
            "unknownFutureField": {"nested": [1, {"value": True}]},
        }
        saved = self.store.set_character({
            "name": "Мика", "role": "Соло", "redNative": red_native,
        })

        self.assertEqual(saved["redNative"], red_native)
        self.assertEqual(self.store.get_state()["character"]["redNative"], red_native)

        edited = self.store.set_character({"name": "Мика", "role": "Соло", "hp": 20})

        self.assertEqual(edited["redNative"], red_native)

    def test_character_persists_structured_sheet_sections(self):
        sheet = {
            "identity": {"alias": "Ноль", "age": 27},
            "roleAbility": {"rank": 4, "notes": "Боевой темп"},
            "improvementPoints": 120,
            "reputation": 3,
            "eddies": 850,
            "housing": {"type": "Капсула", "lifestyle": "Скромный", "monthlyCost": 500},
            "criticalInjuries": ["Перелом руки"],
            "addictions": ["Стимуляторы"],
            "weapons": [{"name": "Пистолет", "type": "Пистолет", "skill": "Короткоствольное оружие", "damage": "2d6", "ammo": 8, "capacity": 12, "rof": 2, "hands": 1, "concealment": "Да", "range": "Близкая", "notes": ""}],
            "gearItems": [{"name": "Медиапластырь", "quantity": 2, "notes": ""}],
            "cyberwareItems": [{"name": "Кибероптика", "slot": "Глаза", "category": "Имплант", "humanityCost": "2d6", "notes": ""}],
            "lifepath": {"culture": "Найт-Сити", "personality": "Недоверчивый", "clothing": "Рабочий стиль", "value": "Свобода", "person": "Сестра", "possession": "Кольцо", "family": "Разлучена", "childhood": "Коммуна", "crisis": "Переезд", "goals": "Найти сестру", "friends": "Тая", "romance": "Бывший партнёр", "enemies": "Корпоративная охрана"},
        }

        character = self.store.set_character({"name": "Мика", "role": "Соло", "sheet": sheet})

        saved_sheet = character["sheet"]
        self.assertEqual(saved_sheet["identity"]["alias"], "Ноль")
        self.assertEqual(saved_sheet["roleAbility"]["rank"], 4)
        self.assertEqual(saved_sheet["weapons"][0], sheet["weapons"][0])
        self.assertEqual(saved_sheet["gearItems"], sheet["gearItems"])
        self.assertEqual(saved_sheet["cyberwareItems"], sheet["cyberwareItems"])
        self.assertEqual(saved_sheet["lifepath"], sheet["lifepath"])
        self.assertEqual(self.store.get_state()["character"]["sheet"]["weapons"][0]["ammo"], 8)

    def test_character_sheet_defaults_and_survives_legacy_edit(self):
        character = self.store.set_character({"name": "Мика", "role": "Соло"})
        self.assertEqual(character["sheet"]["identity"]["alias"], "")
        self.assertEqual(character["sheet"]["weapons"], [])

        self.store.set_character({"name": "Мика", "role": "Соло", "sheet": {"identity": {"alias": "Ноль"}, "eddies": 75}})
        edited = self.store.set_character({"name": "Мика", "role": "Соло"})

        self.assertEqual(edited["sheet"]["identity"]["alias"], "Ноль")
        self.assertEqual(edited["sheet"]["eddies"], 75)

    def test_character_sheet_rejects_invalid_structured_rows(self):
        with self.assertRaisesRegex(ValueError, "Оружие"):
            self.store.set_character({"name": "Мика", "role": "Соло", "sheet": {"weapons": "пистолет"}})
        with self.assertRaisesRegex(ValueError, "(?i)ранг"):
            self.store.set_character({"name": "Мика", "role": "Соло", "sheet": {"roleAbility": {"rank": 11}}})

    def test_character_rejects_skill_rank_above_ten(self):
        with self.assertRaisesRegex(ValueError, "Навык"):
            self.store.set_character({
                "name": "Мика", "role": "Соло", "skills": {"Поиск информации": 11},
            })

    def test_weapon_attack_updates_catalog_magazine_in_native_red_sheet(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 8},
            "skills": {"Короткоствольное оружие": 4},
            "redNative": {"system": "red", "version": 1, "ammo": {"mags": {}, "active": {}}},
            "sheet": {"weapons": [{
                "name": "Средний пистолет", "skill": "Короткоствольное оружие", "damage": "2d6",
                "ammo": 7, "capacity": 12, "rof": 2, "source": "kuznitsa",
                "nativeKey": "pistol.normal:1", "nativeAmmoKey": "basic.medium",
            }]},
        })

        with patch("server.secrets.randbelow", return_value=4):
            result = self.store.attack_weapon({"weaponIndex": 0, "target": 12, "attackCount": 1})

        native_ammo = result["session"]["character"]["redNative"]["ammo"]
        self.assertEqual(native_ammo["active"]["pistol.normal"], 1)
        self.assertEqual(native_ammo["mags"]["pistol.normal:1"], {"key": "basic.medium", "qty": 6})

    def test_weapon_rof_two_rolls_two_shots_and_applies_each_hit_to_tracked_npc(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 8},
            "skills": {"Короткоствольное оружие": 4},
            "redNative": {"system": "red", "version": 1, "custom": [{"id": 4, "kind": "weapon", "ammo": 8, "mag": 8}]},
            "sheet": {"weapons": [{
                "name": "Пистолет", "skill": "Короткоствольное оружие", "damage": "2d6",
                "ammo": 8, "capacity": 8, "rof": 2, "source": "kuznitsa", "nativeKey": "custom:4",
            }]},
        })
        combat = self.store.start_combat([{
            "name": "Охранник", "ref": 6, "maxHp": 24, "bodySp": 1,
        }])
        guard = next(item for item in combat["combat"]["combatants"] if not item["isPlayer"])

        with patch("server.secrets.randbelow", side_effect=[4, 0, 0, 4, 2, 2]):
            result = self.store.attack_weapon({
                "weaponIndex": 0, "target": 15, "targetName": "Охранник",
                "targetCombatantId": guard["id"], "zone": "body", "attackCount": 2,
            })

        npc = next(item for item in result["session"]["combat"]["combatants"] if item["id"] == guard["id"])
        self.assertEqual(len(result["rolls"]), 2)
        self.assertEqual([item["total"] for item in result["rolls"]], [17, 17])
        self.assertEqual([item["damageRoll"]["total"] for item in result["attackResults"]], [2, 6])
        self.assertEqual((npc["hp"], npc["maxHp"]), (17, 24))
        self.assertEqual(npc["armor"]["body"], {"current": 0, "max": 1})
        self.assertEqual(result["weapon"]["ammo"], 6)
        self.assertEqual(result["session"]["character"]["redNative"]["custom"][0]["ammo"], 6)
        self.assertIn("ПЗ 24→23", result["action"]["text"])
        self.assertIn("ПЗ 23→17", result["action"]["text"])
        self.assertIn("по цели «Охранник» (тело)", result["action"]["text"])

    def test_weapon_attack_rejects_more_shots_than_rof_before_consuming_ammo(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло",
            "sheet": {"weapons": [{
                "name": "Пистолет", "skill": "Короткоствольное оружие", "ammo": 8, "capacity": 8, "rof": 1,
            }]},
        })
        before = self.store.get_state()

        with self.assertRaisesRegex(ValueError, "СКОР 1"):
            self.store.attack_weapon({"weaponIndex": 0, "target": 15, "attackCount": 2})

        self.assertEqual(self.store.get_state(), before)

    def test_weapon_attack_rejects_insufficient_ammo_for_burst_without_mutating_state(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло",
            "sheet": {"weapons": [{
                "name": "Пистолет", "skill": "Короткоствольное оружие", "ammo": 1, "capacity": 8, "rof": 2,
            }]},
        })
        before = self.store.get_state()

        with self.assertRaisesRegex(ValueError, "не хватает патронов"):
            self.store.attack_weapon({"weaponIndex": 0, "target": 15, "attackCount": 2})

        self.assertEqual(self.store.get_state(), before)

    def test_failed_weapon_attacks_consume_ammo_but_do_not_damage_npc(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 2},
            "skills": {"Короткоствольное оружие": 0},
            "sheet": {"weapons": [{
                "name": "Пистолет", "skill": "Короткоствольное оружие", "damage": "2d6",
                "ammo": 3, "capacity": 3, "rof": 1,
            }]},
        })
        combat = self.store.start_combat([{"name": "Охранник", "ref": 1, "maxHp": 20, "bodySp": 2}])
        guard = next(item for item in combat["combat"]["combatants"] if not item["isPlayer"])
        with patch("server.secrets.randbelow", side_effect=[0, 0]):
            result = self.store.attack_weapon({
                "weaponIndex": 0, "target": 40, "targetCombatantId": guard["id"],
            })

        npc = next(item for item in result["session"]["combat"]["combatants"] if item["id"] == guard["id"])
        self.assertFalse(result["roll"]["success"])
        self.assertIsNone(result["attackResults"][0]["damageRoll"])
        self.assertEqual((npc["hp"], npc["armor"]["body"]["current"]), (20, 2))
        self.assertEqual(result["weapon"]["ammo"], 2)

    def test_legacy_tracked_npc_without_hp_fields_gets_explicit_manual_damage_note(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 8},
            "skills": {"Короткоствольное оружие": 4},
            "sheet": {"weapons": [{
                "name": "Пистолет", "skill": "Короткоствольное оружие", "damage": "2d6",
                "ammo": 4, "capacity": 4, "rof": 1,
            }]},
        })
        combat = self.store.start_combat([{"name": "Охранник", "ref": 1}])
        guard = next(item for item in combat["combat"]["combatants"] if not item["isPlayer"])
        state = self.store.get_state()
        legacy_guard = next(item for item in state["combat"]["combatants"] if item["id"] == guard["id"])
        legacy_guard.pop("hp", None)
        legacy_guard.pop("maxHp", None)
        legacy_guard.pop("armor", None)
        self.store._save(state)

        with patch("server.secrets.randbelow", side_effect=[4, 0, 0]):
            result = self.store.attack_weapon({
                "weaponIndex": 0, "target": 15, "targetCombatantId": guard["id"],
            })

        self.assertEqual(result["attackResults"][0]["damageRoll"]["total"], 2)
        self.assertIsNone(result["attackResults"][0]["npcDamage"])
        self.assertIn("ПЗ и ОС цели не отслеживаются", result["action"]["text"])

    def test_weapon_attack_uses_saved_skill_consumes_ammo_and_records_campaign_action(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 8},
            "skills": {"Короткоствольное оружие": 4},
            "sheet": {"weapons": [{
                "name": "Смарт-пистолет", "skill": "Короткоствольное оружие",
                "damage": "2d6", "ammo": 8, "capacity": 12,
            }]},
        })

        result = self.store.attack_weapon({"weaponIndex": 0, "target": 15, "targetName": "охранник"})

        self.assertEqual(result["weapon"]["ammo"], 7)
        self.assertEqual(result["roll"]["stat"], 8)
        self.assertEqual(result["roll"]["skill"], 4)
        self.assertEqual(result["roll"]["target"], 15)
        self.assertIn("охранник", result["action"]["text"])
        self.assertIn("Смарт-пистолет", result["action"]["text"])
        self.assertEqual([event["kind"] for event in result["session"]["events"][-2:]], ["roll", "action"])

    def test_weapon_attack_rejects_empty_tracked_magazine_without_changing_state(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло",
            "sheet": {"weapons": [{"name": "Пистолет", "skill": "Короткоствольное оружие", "ammo": 0, "capacity": 8}]},
        })
        before = self.store.get_state()

        with self.assertRaisesRegex(ValueError, "Патронов не осталось"):
            self.store.attack_weapon({"weaponIndex": 0, "target": 15})

        self.assertEqual(self.store.get_state(), before)

    def test_weapon_attack_does_not_consume_ammo_while_gm_roll_is_pending(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло",
            "sheet": {"weapons": [{"name": "Пистолет", "skill": "Короткоствольное оружие", "ammo": 8, "capacity": 8}]},
        })
        action = self.store.submit_action("Проверяю цель")
        self.store.add_gm_reply("Проверь Восприятие." + chr(10) + "[[ROLL|skill=Восприятие|stat=INT|dv=13]]", reply_to=action["id"])
        before = self.store.get_state()

        with self.assertRaisesRegex(ValueError, "Сначала ответь"):
            self.store.attack_weapon({"weaponIndex": 0, "target": 15})

        self.assertEqual(self.store.get_state(), before)

    def test_player_action_and_gm_reply_are_persisted_in_order(self):
        self.store.set_character({"name": "Мика", "role": "Соло"})
        action = self.store.submit_action("Проверяю вход")
        self.store.add_gm_reply("У ворот видны свежие следы.", reply_to=action["id"])
        events = self.store.get_state()["events"][-2:]
        self.assertEqual([event["kind"] for event in events], ["action", "gm"])
        self.assertEqual(events[0]["text"], "Проверяю вход")
        self.assertEqual(events[1]["text"], "У ворот видны свежие следы.")
        self.assertEqual(events[1]["replyTo"], action["id"])
        self.assertIsNone(self.store.pending_action_id())

    def test_gm_campaign_update_is_hidden_and_waits_for_player_approval(self):
        marker = '[[STATE_UPDATE]]{"objective":"Найти куртку на рынке","addClues":["За рынком старый вход"],"addContacts":[{"name":"Вера","detail":"Продавец"}]}[[/STATE_UPDATE]]'
        self.store.add_gm_reply(f"Ты получаешь наводку.\n{marker}")
        state = self.store.get_state()
        event = state["events"][-1]
        self.assertEqual(event["text"], "Ты получаешь наводку.")
        self.assertEqual(event["stateProposalStatus"], "pending")
        self.assertEqual(event["stateProposal"]["objective"], "Найти куртку на рынке")
        expected = server.CAMPAIGN_CATALOG["jacket"]["start"]
        self.assertEqual(state["tracker"]["objective"], expected["objective"])
        self.assertEqual(state["tracker"]["clues"], expected["clues"])

    def test_accepting_campaign_proposal_applies_tracker_changes(self):
        marker = '[[STATE_UPDATE]]{"objective":"Найти куртку на рынке","addClues":["За рынком старый вход"],"addContacts":[{"name":"Вера","detail":"Продавец у восточного навеса"}],"addPlaces":["jacket-toms-diner"]}[[/STATE_UPDATE]]'
        self.store.add_gm_reply(f"Ты получаешь наводку.\n{marker}")
        proposal_id = self.store.get_state()["events"][-1]["id"]
        state = self.store.resolve_campaign_update(proposal_id, accept=True)
        expected = server.CAMPAIGN_CATALOG["jacket"]["start"]
        self.assertEqual(state["tracker"]["objective"], "Найти куртку на рынке")
        self.assertEqual(state["tracker"]["clues"], [*expected["clues"], "За рынком старый вход"])
        self.assertEqual(state["tracker"]["contacts"], [*expected["contacts"], {"name": "Вера", "detail": "Продавец у восточного навеса"}])
        self.assertEqual([point["id"] for point in state["tracker"]["mapPoints"]], ["jacket-stans-warehouse", "jacket-toms-diner"])
        proposal_event = next(event for event in state["events"] if event["id"] == proposal_id)
        self.assertEqual(proposal_event["stateProposalStatus"], "accepted")

    def test_accepted_resolution_ends_campaign_and_blocks_more_turns(self):
        self.store.create_session("Куртка", "Вика")
        self.store.set_character({"name": "Мика", "role": "Соло"})
        marker = '[[STATE_UPDATE]]{"phase":"resolution","ending":"Далтон уехал с кочевниками; данные переданы Фалько."}[[/STATE_UPDATE]]'
        self.store.add_gm_reply(f"История завершилась.\n{marker}")
        proposal_id = self.store.get_state()["events"][-1]["id"]

        state = self.store.resolve_campaign_update(proposal_id, accept=True)

        self.assertEqual(state["lifecycle"]["status"], "completed")
        self.assertEqual(state["lifecycle"]["phase"], "resolution")
        self.assertEqual(state["lifecycle"]["endingSummary"], "Далтон уехал с кочевниками; данные переданы Фалько.")
        self.assertTrue(state["lifecycle"]["completedAt"])
        with self.assertRaisesRegex(ValueError, "Кампания завершена"):
            self.store.submit_action("Продолжаю заказывать новые сцены")

    def test_rejecting_resolution_keeps_campaign_active(self):
        self.store.create_session("Куртка", "Вика")
        marker = '[[STATE_UPDATE]]{"phase":"resolution","ending":"История завершена."}[[/STATE_UPDATE]]'
        self.store.add_gm_reply(f"Предлагаю завершить эту историю.\n{marker}")
        proposal_id = self.store.get_state()["events"][-1]["id"]
        state = self.store.resolve_campaign_update(proposal_id, accept=False)
        self.assertEqual(state["lifecycle"]["status"], "active")

    def test_gm_check_directive_is_hidden_and_remains_pending_until_roll(self):
        self.store.add_gm_reply("Проверь Восприятие, СЛ 15." + "\n" + "[[ROLL|skill=Восприятие|stat=INT|dv=15]]")
        event = self.store.get_state()["events"][-1]
        self.assertEqual(event["text"], "Проверь Восприятие, СЛ 15.")
        self.assertEqual(event["rollRequest"], {"skill": "Восприятие", "stat": "INT", "target": 15})
        self.assertEqual(self.store.pending_roll_request(), event["rollRequest"])

    def test_roll_request_stays_pending_until_player_rolls(self):
        self.store.add_gm_reply("Проверь Восприятие, СЛ 15." + "\n" + "[[ROLL|skill=Восприятие|stat=INT|dv=15]]")
        self.store.set_character({"name": "Мика", "role": "Соло"})
        with self.assertRaisesRegex(ValueError, "ИИ-мастер ждёт бросок"):
            self.store.submit_action("Вместо этого спрашиваю охранника")
        self.assertEqual(self.store.pending_roll_request(), {"skill": "Восприятие", "stat": "INT", "target": 15})

    def test_action_without_gm_reply_can_be_retried(self):
        self.store.set_character({"name": "Мика", "role": "Соло"})
        action = self.store.submit_action("Слушаю за дверью")
        self.assertEqual(self.store.pending_action_id(), action["id"])

    def test_rejects_new_player_action_while_previous_action_is_unanswered(self):
        self.store.set_character({"name": "Мика", "role": "Соло"})
        self.store.submit_action("Слушаю за дверью")

        with self.assertRaisesRegex(ValueError, "ИИ-мастер ещё не ответил"):
            self.store.submit_action("Открываю дверь")

        self.assertEqual(sum(event["kind"] == "action" for event in self.store.get_state()["events"]), 1)

    def test_gm_turn_lock_rejects_concurrent_and_releases_after_failure(self):
        with self.store.gm_turn():
            with self.assertRaisesRegex(server.GMTurnBusyError, "уже обрабатывается"):
                with self.store.gm_turn():
                    self.fail("second GM request must not run")
        with self.store.gm_turn():
            self.assertTrue(True)

    def test_check_result_is_saved_with_server_rolled_dice(self):
        event = self.store.add_roll({"label": "Восприятие", "stat": 6, "skill": 4, "target": 13})
        self.assertIn(event["firstDie"], range(1, 11))
        if event["firstDie"] in (1, 10):
            self.assertIn(event["extraDie"], range(1, 11))
        self.assertEqual(event["total"], event["firstDie"] + 6 + 4 + (event["extraDie"] if event["critical"] else -(event["extraDie"] or 0) if event["fumble"] else 0))
        self.assertEqual(self.store.get_state()["events"][-1]["kind"], "roll")


class CombatLibraryTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.store.create_session("Перестрелка", "Вика")
        self.store.set_character({"name": "Мика", "role": "Соло"})

    def tearDown(self):
        self.store.close()

    def test_saving_encounter_preset_snapshots_validated_npcs_into_campaign(self):
        preset = self.store.save_encounter_preset({
            "name": "Охрана склада",
            "npcs": [{"name": "Старший охраны", "ref": 7, "maxHp": 30, "bodySp": 4, "headSp": 2, "notes": "Поднимает тревогу"}],
        })

        self.assertEqual(preset["name"], "Охрана склада")
        self.assertEqual(preset["npcs"], [{
            "name": "Старший охраны", "ref": 7, "maxHp": 30, "bodySp": 4, "headSp": 2, "notes": "Поднимает тревогу",
        }])
        self.assertEqual(self.store.get_state()["combatLibrary"]["encounters"], [preset])

    def test_saving_npc_template_adds_validated_reusable_record_to_campaign(self):
        template = self.store.save_npc_template({
            "name": "Охранник", "ref": 6, "maxHp": 24, "bodySp": 2, "headSp": 1,
        })

        self.assertEqual(template["name"], "Охранник")
        self.assertEqual(template["ref"], 6)
        self.assertEqual(template["maxHp"], 24)
        self.assertEqual(template["bodySp"], 2)
        self.assertEqual(template["headSp"], 1)
        state = self.store.get_state()
        self.assertEqual(state["combatLibrary"]["npcTemplates"], [template])


class CombatStateTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.store.create_session("Перестрелка", "Вика")
        self.store.set_character({"name": "Мика", "role": "Соло", "hp": 35, "maxHp": 35})

    def tearDown(self):
        self.store.close()

    def test_wound_state_uses_red_health_thresholds(self):
        self.assertEqual(server.wound_state(35, 35), "Невредим")
        self.assertEqual(server.wound_state(18, 35), "Лёгкое ранение")
        self.assertEqual(server.wound_state(17, 35), "Тяжёлое ранение")
        self.assertEqual(server.wound_state(1, 35), "Тяжёлое ранение")
        self.assertEqual(server.wound_state(0, 35), "Смертельное ранение")

    def test_healing_restores_hit_points_without_exceeding_maximum(self):
        self.store.set_character({"name": "Мика", "role": "Соло", "hp": 20, "maxHp": 35})

        result = self.store.apply_healing(30)

        self.assertEqual(result["healing"]["healed"], 15)
        self.assertEqual(result["session"]["character"]["hp"], 35)
        self.assertEqual(result["healing"]["woundState"], "Невредим")

    def test_new_character_starts_with_zero_armor_in_both_zones(self):
        character = self.store.get_state()["character"]

        self.assertEqual(character["armor"], {
            "body": {"current": 0, "max": 0},
            "head": {"current": 0, "max": 0},
        })

    def test_editing_character_sheet_preserves_current_armor(self):
        self.store.set_armor(body_sp=7, head_sp=4)

        self.store.set_character({"name": "Мика", "role": "Соло", "hp": 35, "maxHp": 35})

        character = self.store.get_state()["character"]
        self.assertEqual(character["armor"]["body"], {"current": 7, "max": 7})
        self.assertEqual(character["armor"]["head"], {"current": 4, "max": 4})

    def test_body_damage_uses_body_armor_and_ablates_it_after_penetration(self):
        self.store.set_armor(body_sp=7, head_sp=4)

        result = self.store.apply_damage(12, zone="body")

        self.assertEqual(result["damage"]["hpDamage"], 5)
        self.assertTrue(result["damage"]["armorAblated"])
        character = result["session"]["character"]
        self.assertEqual(character["hp"], 30)
        self.assertEqual(character["armor"]["body"], {"current": 6, "max": 7})
        self.assertEqual(character["armor"]["head"], {"current": 4, "max": 4})


class CombatInitiativeTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.store.create_session("Перестрелка", "Вика")
        self.store.set_character({"name": "Мика", "role": "Соло", "stats": {"REF": 8}})

    def tearDown(self):
        self.store.close()

    def test_combat_starts_with_ref_plus_d10_sorted_highest_first(self):
        with patch("server.secrets.randbelow", side_effect=[2, 5]):
            session = self.store.start_combat([{"name": "Охранник", "ref": 6}])

        combat = session["combat"]
        self.assertEqual(combat["round"], 1)
        self.assertEqual(combat["turnIndex"], 0)
        self.assertEqual([item["name"] for item in combat["combatants"]], ["Охранник", "Мика"])
        self.assertEqual([item["initiative"] for item in combat["combatants"]], [12, 11])
        self.assertFalse(combat["combatants"][0]["isPlayer"])
        self.assertTrue(combat["combatants"][1]["isPlayer"])

    def test_combatant_tracks_npc_hit_points_and_armor(self):
        with patch("server.secrets.randbelow", side_effect=[0, 0]):
            session = self.store.start_combat([{
                "name": "Охранник", "ref": 6, "maxHp": 24, "bodySp": 7, "headSp": 4,
            }])

        guard = next(item for item in session["combat"]["combatants"] if not item["isPlayer"])
        self.assertEqual((guard["hp"], guard["maxHp"]), (24, 24))
        self.assertEqual(guard["armor"], {
            "body": {"current": 7, "max": 7},
            "head": {"current": 4, "max": 4},
        })

    def test_combatant_keeps_npc_notes_for_ai_master_context(self):
        session = self.store.start_combat([{
            "name": "Охранник", "ref": 1, "notes": "Пытается поднять тревогу",
        }])

        npc = next(item for item in session["combat"]["combatants"] if not item["isPlayer"])
        self.assertEqual(npc["notes"], "Пытается поднять тревогу")

    def test_tied_initiative_is_rerolled_until_everyone_has_a_unique_score(self):
        self.store.set_character({"name": "Мика", "role": "Соло", "stats": {"REF": 5}})
        dice = [4, 4, 4, 6, 3]

        with patch("server.secrets.randbelow", side_effect=dice):
            session = self.store.start_combat([
                {"name": "Охранник", "ref": 5},
                {"name": "Дрон", "ref": 3},
            ])

        combatants = session["combat"]["combatants"]
        self.assertEqual([(item["name"], item["initiative"]) for item in combatants], [
            ("Мика", 12), ("Охранник", 9), ("Дрон", 8),
        ])
        self.assertEqual(len({item["initiative"] for item in combatants}), 3)

    def test_persistent_initiative_tie_falls_back_to_stable_order_after_bounded_rerolls(self):
        self.store.set_character({"name": "Мика", "role": "Соло", "stats": {"REF": 5}})
        with patch("server.secrets.randbelow", side_effect=[4] * 18) as dice:
            session = self.store.start_combat([{"name": "Охранник", "ref": 5}])

        self.assertEqual(dice.call_count, 18)
        combatants = session["combat"]["combatants"]
        self.assertEqual([(item["name"], item["initiative"]) for item in combatants], [
            ("Мика", 10), ("Охранник", 10),
        ])
        self.assertIn("равенство", session["events"][-1]["text"].lower())

    def test_advance_combat_moves_to_next_turn_and_increments_round_after_last(self):
        with patch("server.secrets.randbelow", side_effect=[9, 0]):
            self.store.start_combat([{"name": "Охранник", "ref": 4}])

        second_turn = self.store.advance_combat()
        self.assertEqual(second_turn["combat"]["turnIndex"], 1)
        self.assertEqual(second_turn["combat"]["round"], 1)
        next_round = self.store.advance_combat()
        self.assertEqual(next_round["combat"]["turnIndex"], 0)
        self.assertEqual(next_round["combat"]["round"], 2)


class WeaponDamageRollTests(unittest.TestCase):
    def test_rolls_weapon_damage_dice_with_flat_modifier(self):
        with patch("server.secrets.randbelow", side_effect=[0, 5]):
            damage = server.roll_weapon_damage("2d6+3")

        self.assertEqual(damage, {
            "formula": "2d6+3", "dice": [1, 6], "modifier": 3, "total": 10,
        })

    def test_rejects_unsupported_weapon_damage_formula(self):
        with self.assertRaisesRegex(ValueError, "формула урона"):
            server.roll_weapon_damage("2d6/4d6")


class StaticAssetTests(unittest.TestCase):
    def _serve(self):
        store = GameStore(":memory:")

        class GM:
            def status(self):
                return {"configured": False}

        handler = type("TestHandler", (Handler,), {"store": store, "gm": GM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        return store, http_server, thread

    def _get(self, path):
        store, http_server, thread = self._serve()
        try:
            try:
                with urlopen(f"http://127.0.0.1:{http_server.server_port}{path}") as response:
                    return response.status, response.headers.get("Content-Type"), response.read()
            except HTTPError as error:
                return error.code, error.headers.get("Content-Type"), error.read()
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

    def test_shared_night_city_design_system_is_served(self):
        status, content_type, body = self._get("/night-city-ui.css")
        text = body.decode("utf-8", "replace")

        self.assertEqual(status, 200, text[:200])
        self.assertIn("text/css", content_type)
        self.assertIn("--nc-yellow", text)
        self.assertIn("BlenderProBook", text)

    def test_night_city_fonts_are_served(self):
        status, content_type, body = self._get("/fonts/Oxanium.woff2")
        self.assertEqual(status, 200)
        self.assertIn("font/woff2", content_type)
        self.assertGreater(len(body), 1000)

    def test_embedded_kuznitsa_entrypoint_is_served(self):
        status, content_type, body = self._get("/kuznitsa/index.html")
        text = body.decode("utf-8", "replace")

        self.assertEqual(status, 200, text[:200])
        self.assertIn("text/html", content_type)
        self.assertIn("Кузница героев", text)

    def test_embedded_kuznitsa_script_is_served(self):
        status, content_type, body = self._get("/kuznitsa/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", content_type)
        self.assertGreater(len(body), 100_000)

    def test_embedded_night_city_map_is_served(self):
        status, content_type, body = self._get("/map/index.html")
        text = body.decode("utf-8", "replace")

        self.assertEqual(status, 200, text[:200])
        self.assertIn("text/html", content_type)


class CharacterSheetAPITests(unittest.TestCase):
    def test_api_accepts_native_sheet_with_inline_portrait(self):
        store = GameStore(":memory:")
        store.create_session("Персонаж", "Вика")

        class GM:
            def status(self):
                return {"configured": False}

        handler = type("TestHandler", (Handler,), {"store": store, "gm": GM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        red_native = {
            "system": "red", "version": 1, "name": "Мика",
            "portrait": "data:image/png;base64," + "A" * 120_000,
        }
        try:
            request = Request(
                f"http://127.0.0.1:{http_server.server_port}/api/session/character",
                data=json.dumps({"character": {
                    "name": "Мика", "role": "Соло", "redNative": red_native,
                }}).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            try:
                with urlopen(request) as response:
                    status = response.status
                    payload = json.load(response)
            except HTTPError as error:
                status = error.code
                payload = json.load(error)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["character"]["redNative"], red_native)
        self.assertEqual(payload["session"]["character"]["redNative"], red_native)


class WeaponAttackAPITests(unittest.TestCase):
    def test_api_hands_weapon_attack_to_campaign_master_and_returns_updated_sheet(self):
        store = GameStore(":memory:")
        store.create_session("Перестрелка", "Вика")
        store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 8},
            "skills": {"Короткоствольное оружие": 4},
            "sheet": {"weapons": [{"name": "Смарт-пистолет", "skill": "Короткоствольное оружие", "damage": "2d6", "ammo": 10, "capacity": 12}]},
        })

        class GM:
            def status(self):
                return {"configured": True, "model": "test-model"}

            def respond(self, state):
                self.received = state
                return "Охранник пригибается за укрытие."

        gm = GM()
        handler = type("TestHandler", (Handler,), {"store": store, "gm": gm})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{http_server.server_port}/api/session/combat/attack",
                data=json.dumps({"weaponIndex": 0, "target": 15, "targetName": "охранник"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with patch("server.secrets.randbelow", return_value=5):
                with urlopen(request) as response:
                    payload = json.load(response)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        self.assertTrue(payload["continued"])
        self.assertEqual(payload["session"]["character"]["sheet"]["weapons"][0]["ammo"], 9)
        self.assertEqual([event["kind"] for event in payload["session"]["events"][-3:]], ["roll", "action", "gm"])
        self.assertIn("охранник", gm.received["events"][-1]["text"])
        self.assertEqual(payload["reply"], "Охранник пригибается за укрытие.")


    def test_duplicate_attack_request_id_does_not_consume_ammo_or_call_gm_twice(self):
        store = GameStore(":memory:")
        store.create_session("Перестрелка", "Вика")
        store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 8},
            "skills": {"Короткоствольное оружие": 4},
            "sheet": {"weapons": [{"name": "Пистолет", "skill": "Короткоствольное оружие", "damage": "2d6", "ammo": 10, "capacity": 12}]},
        })

        class GM:
            def __init__(self):
                self.calls = 0

            def status(self):
                return {"configured": True, "model": "test-model"}

            def respond(self, state):
                self.calls += 1
                return "Ответ мастера."

        gm = GM()
        handler = type("TestHandler", (Handler,), {"store": store, "gm": gm})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        payload = {"weaponIndex": 0, "target": 15, "targetName": "охранник", "requestId": "attack-duplicate-1"}
        try:
            with patch("server.secrets.randbelow", return_value=5):
                first_request = Request(
                    f"http://127.0.0.1:{http_server.server_port}/api/session/combat/attack",
                    data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST",
                )
                with urlopen(first_request) as response:
                    self.assertEqual(response.status, 201)
                duplicate_request = Request(
                    f"http://127.0.0.1:{http_server.server_port}/api/session/combat/attack",
                    data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST",
                )
                try:
                    with urlopen(duplicate_request) as response:
                        duplicate_status = response.status
                        duplicate_payload = json.load(response)
                except HTTPError as error:
                    duplicate_status = error.code
                    duplicate_payload = json.load(error)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
        state = store.get_state()
        store.close()

        self.assertEqual(duplicate_status, 409)
        self.assertTrue(duplicate_payload["attackAlreadyApplied"])
        self.assertEqual(gm.calls, 1)
        self.assertEqual(state["character"]["sheet"]["weapons"][0]["ammo"], 9)
        self.assertEqual(sum(event.get("requestId") == "attack-duplicate-1" for event in state["events"]), 1)

    def test_api_sends_post_damage_npc_state_to_the_gm(self):
        store = GameStore(":memory:")
        store.create_session("Перестрелка", "Вика")
        store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"REF": 8},
            "skills": {"Короткоствольное оружие": 4},
            "sheet": {"weapons": [{
                "name": "Смарт-пистолет", "skill": "Короткоствольное оружие", "damage": "2d6",
                "ammo": 10, "capacity": 12, "rof": 1,
            }]},
        })
        combat = store.start_combat([{"name": "Охранник", "ref": 1, "maxHp": 24, "bodySp": 1}])
        guard = next(item for item in combat["combat"]["combatants"] if not item["isPlayer"])

        class GM:
            def status(self):
                return {"configured": True, "model": "test-model"}

            def respond(self, state):
                self.received = state
                return "Охранник теряет позицию."

        gm = GM()
        handler = type("TestHandler", (Handler,), {"store": store, "gm": gm})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{http_server.server_port}/api/session/combat/attack",
                data=json.dumps({
                    "weaponIndex": 0, "target": 15, "targetCombatantId": guard["id"],
                }).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with patch("server.secrets.randbelow", return_value=5):
                with urlopen(request) as response:
                    payload = json.load(response)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        npc = next(item for item in gm.received["combat"]["combatants"] if item["id"] == guard["id"])
        self.assertEqual((npc["hp"], npc["armor"]["body"]["current"]), (13, 0))
        self.assertEqual(payload["targetCombatant"]["hp"], 13)
        self.assertEqual(payload["reply"], "Охранник теряет позицию.")


class CombatLibraryAPITests(unittest.TestCase):
    def test_api_saves_encounter_preset_and_returns_updated_campaign_library(self):
        store = GameStore(":memory:")
        store.create_session("Перестрелка", "Вика")
        store.set_character({"name": "Мика", "role": "Соло"})
        handler = type("TestHandler", (Handler,), {"store": store, "gm": OpenAICompatibleGM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        request = Request(
            f"http://127.0.0.1:{http_server.server_port}/api/session/combat/encounter-preset",
            data=json.dumps({
                "name": "Охрана склада",
                "npcs": [{"name": "Старший охраны", "ref": 7, "maxHp": 30, "bodySp": 4, "headSp": 2}],
            }).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urlopen(request) as response:
                payload = json.load(response)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        self.assertEqual(payload["preset"]["name"], "Охрана склада")
        self.assertEqual(payload["session"]["combatLibrary"]["encounters"], [payload["preset"]])

    def test_api_saves_npc_template_and_returns_updated_campaign_library(self):
        store = GameStore(":memory:")
        store.create_session("Перестрелка", "Вика")
        store.set_character({"name": "Мика", "role": "Соло"})
        handler = type("TestHandler", (Handler,), {"store": store, "gm": OpenAICompatibleGM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        request = Request(
            f"http://127.0.0.1:{http_server.server_port}/api/session/combat/npc-template",
            data=json.dumps({"name": "Наблюдатель", "ref": 7, "maxHp": 30, "bodySp": 4, "headSp": 2}).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urlopen(request) as response:
                payload = json.load(response)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        self.assertEqual(payload["template"]["name"], "Наблюдатель")
        self.assertEqual(payload["session"]["combatLibrary"]["npcTemplates"], [payload["template"]])


class CombatInitiativeAPITests(unittest.TestCase):
    def test_api_starts_and_advances_persisted_combat(self):
        store = GameStore(":memory:")
        store.create_session("Перестрелка", "Вика")
        store.set_character({"name": "Мика", "role": "Соло", "stats": {"REF": 8}})
        handler = type("TestHandler", (Handler,), {"store": store, "gm": OpenAICompatibleGM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{http_server.server_port}"

        def post(path, payload):
            request = Request(
                base_url + path,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request) as response:
                return json.load(response)

        try:
            with patch("server.secrets.randbelow", return_value=2):
                started = post("/api/session/combat/initiative/start", {"npcs": []})
            advanced = post("/api/session/combat/initiative/next", {})
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        self.assertEqual(started["session"]["combat"]["combatants"][0]["initiative"], 11)
        self.assertEqual(advanced["session"]["combat"]["round"], 2)
        self.assertEqual(advanced["session"]["combat"]["turnIndex"], 0)


class CombatStateAPITests(unittest.TestCase):
    def test_api_applies_damage_and_returns_updated_character_state(self):
        store = GameStore(":memory:")
        store.create_session("Перестрелка", "Вика")
        store.set_character({"name": "Мика", "role": "Соло", "hp": 35, "maxHp": 35})
        store.set_armor(body_sp=7, head_sp=4)
        handler = type("TestHandler", (Handler,), {"store": store, "gm": OpenAICompatibleGM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{http_server.server_port}/api/session/combat/damage",
                data=json.dumps({"amount": 12, "zone": "body", "ignoreArmor": False}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request) as response:
                payload = json.load(response)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        self.assertEqual(payload["damage"]["hpDamage"], 5)
        self.assertEqual(payload["session"]["character"]["hp"], 30)


class RollHandoffTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.store.create_session("Проверка", "Вика")
        self.store.set_character({"name": "Мика", "role": "Соло", "stats": {"INT": 7}})
        self.action = self.store.submit_action("Проверяю замок")
        self.store.add_gm_reply(
            "Проверь Восприятие, СЛ 15." + chr(10) + "[[ROLL|skill=Восприятие|stat=INT|dv=15]]",
            reply_to=self.action["id"],
        )

    def tearDown(self):
        self.store.close()

    def test_roll_requested_by_gm_is_saved_and_automatically_returned_to_gm(self):
        class GM:
            def __init__(self):
                self.received = None

            def status(self):
                return {"configured": True, "model": "test-model"}

            def respond(self, state):
                self.received = state
                return "Замок щёлкает, дверь приоткрывается."

        gm = GM()
        result = resolve_roll_turn(self.store, gm, {"label": "ignored", "stat": 5, "statName": "REF", "skill": 4, "target": 12})
        self.assertTrue(result["continued"])
        self.assertEqual(result["event"]["label"], "Восприятие")
        self.assertEqual(result["event"]["statName"], "INT")
        self.assertEqual(result["event"]["stat"], 7)
        self.assertEqual(result["event"]["target"], 15)
        self.assertEqual(result["reply"], "Замок щёлкает, дверь приоткрывается.")
        self.assertEqual([event["kind"] for event in result["session"]["events"][-3:]], ["roll", "action", "gm"])
        self.assertIn("Восприятие", gm.received["events"][-2]["text"])
        self.assertIn(str(result["event"]["total"]), gm.received["events"][-2]["text"])

    def test_replayed_roll_request_id_returns_saved_roll_without_extra_gm_call(self):
        class GM:
            def __init__(self):
                self.calls = 0

            def status(self):
                return {"configured": True, "model": "test-model"}

            def respond(self, state):
                self.calls += 1
                return "Замок щёлкает, дверь приоткрывается."

        gm = GM()
        payload = {
            "label": "ignored", "stat": 5, "statName": "REF", "skill": 4, "target": 12,
            "requestId": "roll-replay-1",
        }
        first = resolve_roll_turn(self.store, gm, payload)
        replay = resolve_roll_turn(self.store, gm, payload)

        self.assertEqual(replay["event"]["id"], first["event"]["id"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(gm.calls, 1)
        state = self.store.get_state()
        self.assertEqual(sum(event.get("requestId") == "roll-replay-1" for event in state["events"]), 1)

    def test_requested_roll_uses_saved_skill_rank(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"INT": 7},
            "skills": {"Восприятие": 8},
        })
        self.store.add_gm_reply("Проверь Восприятие, СЛ 15.\n[[ROLL|skill=Восприятие|stat=INT|dv=15]]")

        class GM:
            def status(self):
                return {"configured": True, "model": "test-model"}

            def respond(self, state):
                return "Ты замечаешь следы у двери."

        result = resolve_roll_turn(
            self.store, GM(), {"label": "ручной ввод", "stat": 5, "statName": "REF", "skill": 2, "target": 12},
        )
        self.assertEqual(result["event"]["skill"], 8)

    def test_requested_roll_uses_catalog_characteristic_when_gm_marker_differs(self):
        self.store.set_character({
            "name": "Мика", "role": "Соло", "stats": {"INT": 7, "REF": 3},
            "skills": {"Восприятие": 8},
        })
        self.store.add_gm_reply("Проверь Восприятие, СЛ 15.\n[[ROLL|skill=Восприятие|stat=REF|dv=15]]")

        class GM:
            def status(self):
                return {"configured": True, "model": "test-model"}

            def respond(self, state):
                return "Ты замечаешь следы у двери."

        result = resolve_roll_turn(self.store, GM(), {"label": "ручной ввод", "stat": 5, "skill": 2, "target": 12})
        self.assertEqual(result["event"]["statName"], "INT")
        self.assertEqual(result["event"]["stat"], 7)

    def test_manual_roll_without_gm_request_does_not_send_an_extra_turn(self):
        manual_store = GameStore(":memory:")
        try:
            manual_store.create_session("Проверка", "Вика")
            manual_store.set_character({"name": "Мика", "role": "Соло", "stats": {"INT": 7}})
            action = manual_store.submit_action("Проверяю замок")
            manual_store.add_gm_reply("Замок поддаётся без отдельной проверки.", reply_to=action["id"])

            class GM:
                def __init__(self):
                    self.calls = 0

                def status(self):
                    return {"configured": True, "model": "test-model"}

                def respond(self, state):
                    self.calls += 1
                    return "unexpected"

            gm = GM()
            result = resolve_roll_turn(manual_store, gm, {"label": "Проверка", "stat": 5, "skill": 4, "target": 13})
            self.assertFalse(result["continued"])
            self.assertEqual(gm.calls, 0)
        finally:
            manual_store.close()


class CheckResolutionTests(unittest.TestCase):
    def test_regular_check_adds_die_stat_and_skill(self):
        result = resolve_check(7, None, 6, 4, 16)
        self.assertEqual(result["total"], 17)
        self.assertTrue(result["success"])

    def test_check_must_exceed_target_by_one(self):
        self.assertFalse(resolve_check(7, None, 6, 4, 17)["success"])

    def test_natural_ten_adds_one_bonus_die(self):
        result = resolve_check(10, 4, 6, 4, 20)
        self.assertEqual(result["total"], 24)
        self.assertTrue(result["critical"])
        self.assertTrue(result["success"])

    def test_natural_one_subtracts_one_bonus_die(self):
        result = resolve_check(1, 6, 6, 4, 6)
        self.assertEqual(result["total"], 5)
        self.assertTrue(result["fumble"])
        self.assertFalse(result["success"])


class OpenAICompatibleGMTests(unittest.TestCase):
    def test_prompt_uses_current_character_sheet_as_campaign_context(self):
        prompt = OpenAICompatibleGM._system_prompt()
        self.assertIn("актуальный лист персонажа", prompt)
        self.assertIn("ПЗ, ранения, броню, снаряжение и киберимпланты", prompt)
        self.assertIn("биографию и жизненный путь", prompt)

    def test_updated_character_sheet_is_sent_with_campaign_to_gm(self):
        store = GameStore(":memory:")
        try:
            store.create_session("Проверка связи", "Игрок")
            store.set_character({
                "name": "Мика", "role": "Соло", "hp": 12, "maxHp": 40,
                "biography": "Выросла в Кабуки.",
                "sheet": {"weapons": [{"name": "Пистолет", "skill": "Короткоствольное оружие"}]},
            })
            messages = OpenAICompatibleGM().build_messages(store.get_state())
            context = json.loads(messages[1]["content"].partition("\n")[2])

            self.assertEqual(context["character"]["hp"], 12)
            self.assertEqual(context["character"]["biography"], "Выросла в Кабуки.")
            self.assertEqual(context["character"]["sheet"]["weapons"][0]["name"], "Пистолет")
        finally:
            store.close()

    def test_native_portrait_is_not_forwarded_to_the_gm(self):
        portrait = "data:image/png;base64," + "A" * 120_000
        messages = OpenAICompatibleGM().build_messages({
            "character": {
                "name": "Мика", "role": "Соло",
                "redNative": {"system": "red", "version": 1, "name": "Мика", "portrait": portrait},
            },
        })
        serialized = messages[1]["content"]
        context = json.loads(serialized.partition("\n")[2])

        self.assertNotIn(portrait, serialized)
        self.assertNotIn("redNative", context["character"])
        self.assertNotIn("portrait", serialized)

    def test_active_red_chase_and_net_state_are_explicit_in_gm_campaign_context(self):
        native = {
            "system": "red", "version": 1,
            "chase": {"phase": "action", "round": 3, "log": ["Погоня началась."], "rows": [
                {"name": "Машина Соло", "hp": 12, "max": 20, "speed": 15, "pos": 2, "init": 18, "hero": True, "out": False, "crew": []},
            ]},
            "net": {"online": True, "slide": True, "targets": [
                {"name": "Сторожевой ICE", "ice": 2, "left": 1, "direct": False, "noticed": True},
            ], "tried": ["Сторожевой ICE"], "locked": [], "loadout": [
                {"id": "slide", "name": "Слайд", "active": True, "used": False, "rez": 1, "attacked": False},
            ]},
            "netSpent": 2,
        }
        store = GameStore(":memory:")
        try:
            store.create_session("Погоня и NET", "Игрок")
            store.set_character({"name": "Мика", "role": "Соло", "redNative": native})
            messages = OpenAICompatibleGM().build_messages(store.get_state())
            context = json.loads(messages[1]["content"].partition("\n")[2])

            self.assertEqual(context["specialized_scene"]["chase"]["round"], 3)
            self.assertEqual(context["specialized_scene"]["chase"]["vehicles"][0]["pos"], 2)
            self.assertEqual(context["specialized_scene"]["net"]["targets"][0]["left"], 1)
            self.assertEqual(context["specialized_scene"]["net"]["actions_spent"], 2)
        finally:
            store.close()

    def test_incomplete_legacy_chase_log_does_not_break_gm_context(self):
        messages = OpenAICompatibleGM().build_messages({
            "character": {"name": "Мика", "role": "Соло", "redNative": {
                "system": "red", "version": 1,
                "chase": {"phase": "setup", "round": 0, "rows": [{"name": "Машина"}], "log": None},
                "net": {"online": True, "slide": False, "targets": None, "tried": None, "locked": None},
            }},
        })
        context = json.loads(messages[1]["content"].partition("\n")[2])

        self.assertEqual(context["specialized_scene"]["chase"]["log"], [])
        self.assertEqual(context["specialized_scene"]["net"]["targets"], [])

    def test_prompt_treats_chase_and_net_scene_state_as_authoritative(self):
        prompt = OpenAICompatibleGM._system_prompt()
        self.assertIn("specialized_scene", prompt)
        self.assertIn("Погони и NET-сцены", prompt)
        self.assertIn("не меняй состояние", prompt)

    def test_combatant_state_is_sent_to_the_openai_compatible_gm(self):
        state = {
            "combat": {"active": True, "round": 2, "combatants": [{
                "name": "Охранник", "isPlayer": False, "hp": 11, "maxHp": 24,
                "armor": {"body": {"current": 2, "max": 4}},
            }]},
        }
        messages = OpenAICompatibleGM().build_messages(state)
        context = json.loads(messages[1]["content"].partition("\n")[2])

        self.assertEqual(context["combat"]["combatants"][0]["hp"], 11)
        self.assertEqual(context["combat"]["combatants"][0]["armor"]["body"]["current"], 2)

    def test_prompt_treats_tracked_combat_hp_and_armor_as_current_state(self):
        prompt = OpenAICompatibleGM._system_prompt()
        self.assertIn("текущие ПЗ и ОС противников из активного боя", prompt)

    def test_prompt_has_machine_marker_for_checks_and_omits_it_otherwise(self):
        prompt = OpenAICompatibleGM._system_prompt()
        self.assertIn("[[ROLL|skill=Восприятие|stat=INT|dv=15]]", prompt)
        self.assertIn("Не добавляй эту строку", prompt)

    def test_prompt_has_machine_marker_for_campaign_tracker_proposals(self):
        prompt = OpenAICompatibleGM._system_prompt()
        self.assertIn("[[STATE_UPDATE]]", prompt)
        self.assertIn("addClues", prompt)
        self.assertIn("не выдумывай", prompt.lower())

    def test_unconfigured_provider_fails_explicitly(self):
        client = OpenAICompatibleGM(base_url="", model="", api_key="")
        with self.assertRaises(AIConfigError):
            client.respond({"events": []})

    def test_provider_adapter_sends_context_and_reads_real_response_shape(self):
        observed = {}

        class StubHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                observed["path"] = self.path
                observed["payload"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                body = json.dumps({"choices": [{"message": {"content": "Ответ ИИ-мастера."}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), StubHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = OpenAICompatibleGM(
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
                model="test-model",
                api_key="test-key",
            )
            answer = client.respond({
                "campaignName": "Куртка", "scene": {"title": "Склад"},
                "character": {"name": "Мика", "role": "Соло"},
                "events": [{"kind": "action", "text": "Осматриваю вход"}],
            })
            self.assertEqual(answer, "Ответ ИИ-мастера.")
            self.assertEqual(observed["path"], "/v1/chat/completions")
            self.assertEqual(observed["payload"]["model"], "test-model")
            self.assertIn("Осматриваю вход", observed["payload"]["messages"][1]["content"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class SkillCatalogAPITests(unittest.TestCase):
    def test_session_api_exposes_the_full_skill_catalog(self):
        store = GameStore(":memory:")
        store.create_session("Каталог", "Вика")
        gm = OpenAICompatibleGM()
        handler = type("TestHandler", (Handler,), {"store": store, "gm": gm})
        server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/session") as response:
                payload = json.load(response)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            store.close()
        names = [item["name"] for item in payload["skillCatalog"]]
        self.assertEqual(len(names), 66)
        self.assertEqual(len(set(names)), len(names))
        self.assertIn("Поиск информации", names)
        self.assertEqual(set(payload["characterPresets"]["roles"]), {
            "Рокербой", "Соло", "Нетраннер", "Техник", "Медтех", "Медиа",
            "Менеджер", "Законник", "Фиксер", "Кочевник",
        })
        self.assertEqual(len(payload["characterPresets"]["roles"]["Соло"]["stats"]), 10)


class SessionTurnIdempotencyAPITests(unittest.TestCase):
    def test_repeated_turn_request_id_returns_saved_reply_without_second_gm_call(self):
        store = GameStore(":memory:")
        store.create_session("Куртка", "Вика")
        store.set_character({"name": "Мика", "role": "Соло"})

        class StubGM:
            calls = 0

            def status(self):
                return {"configured": True, "model": "stub"}

            def respond(self, state):
                self.calls += 1
                return "Ответ ИИ-мастера."

        gm = StubGM()
        handler = type("TestHandler", (Handler,), {"store": store, "gm": gm})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{http_server.server_port}/api/session/turn"
        body = json.dumps({"text": "Осматриваю склад", "requestId": "turn-once-1"}).encode()
        try:
            responses = []
            for _ in range(2):
                request = Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(request) as response:
                    responses.append(json.load(response))
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        events = responses[-1]["session"]["events"]
        self.assertEqual(gm.calls, 1)
        self.assertEqual(sum(event["kind"] == "action" for event in events), 1)
        self.assertEqual(sum(event["kind"] == "gm" for event in events), 1)
        self.assertEqual(responses[0]["reply"], responses[1]["reply"])
        self.assertTrue(responses[1]["replayed"])


class TrackerProposalAPITests(unittest.TestCase):
    def test_player_can_manually_update_tracker_through_the_api(self):
        store = GameStore(":memory:")
        store.create_session("Куртка", "Вика")
        handler = type("TestHandler", (Handler,), {"store": store, "gm": OpenAICompatibleGM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{http_server.server_port}/api/session/tracker",
                data=json.dumps({"objective": "Найти врача", "addClues": ["В клинике Нортсайда"]}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request) as response:
                payload = json.load(response)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        expected = server.CAMPAIGN_CATALOG["jacket"]["start"]
        self.assertEqual(payload["session"]["tracker"]["objective"], "Найти врача")
        self.assertEqual(payload["session"]["tracker"]["clues"], [*expected["clues"], "В клинике Нортсайда"])

    def test_player_can_reject_tracker_proposal_without_applying_it(self):
        store = GameStore(":memory:")
        store.create_session("Куртка", "Вика")
        store.add_gm_reply(
            'Наводка мелькает на экране. [[STATE_UPDATE]]'
            '{"objective":"Найти продавца","addClues":["Красный вход"],"addContacts":[]}[[/STATE_UPDATE]]'
        )
        proposal_id = store.get_state()["events"][-1]["id"]
        handler = type("TestHandler", (Handler,), {"store": store, "gm": OpenAICompatibleGM()})
        http_server = HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(
                f"http://127.0.0.1:{http_server.server_port}/api/session/state-proposals/reject",
                data=json.dumps({"proposalId": proposal_id}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request) as response:
                payload = json.load(response)
        finally:
            http_server.shutdown()
            http_server.server_close()
            thread.join(timeout=2)
            store.close()

        expected = server.CAMPAIGN_CATALOG["jacket"]["start"]
        self.assertEqual(payload["session"]["tracker"]["objective"], expected["objective"])
        self.assertEqual(payload["session"]["tracker"]["clues"], expected["clues"])
        proposal = next(event for event in payload["session"]["events"] if event["id"] == proposal_id)
        self.assertEqual(proposal["stateProposalStatus"], "rejected")


class CharacterPresetTests(unittest.TestCase):
    def test_all_roles_have_ten_rules_based_stat_variants_and_twenty_skills(self):
        self.assertEqual(set(server.ROLE_PRESETS), server.ROLE_NAMES)
        skill_names = {item["name"] for item in SKILL_CATALOG}
        for role, preset in server.ROLE_PRESETS.items():
            with self.subTest(role=role):
                self.assertEqual(len(preset["stats"]), 10)
                self.assertTrue(all(len(row) == len(server.STAT_NAMES) for row in preset["stats"]))
                self.assertTrue(all(2 <= value <= 8 for row in preset["stats"] for value in row))
                self.assertEqual(len(preset["skills"]), 20)
                self.assertTrue(set(preset["skills"]).issubset(skill_names))
                self.assertTrue(all(rank in (2, 4, 6) for rank in preset["skills"].values()))

    def test_solo_variant_six_fills_characteristics_skills_and_derived_values(self):
        character = server.build_character_preset("Соло", 6)
        self.assertEqual(character["stats"], {
            "INT": 7, "REF": 7, "DEX": 6, "TECH": 5, "COOL": 7,
            "WILL": 6, "LUCK": 6, "MOVE": 7, "BODY": 7, "EMP": 5,
        })
        self.assertEqual(character["skills"]["Уклонение"], 6)
        self.assertEqual(character["skills"]["Восприятие"], 6)
        self.assertEqual(character["skills"]["Автоогонь"], 6)
        self.assertEqual(character["skills"]["Язык"], 2)
        self.assertEqual(character["skills"]["Атлетика"], 2)
        self.assertEqual(character["hp"], 45)
        self.assertEqual(character["maxHp"], 45)
        self.assertEqual(character["humanity"], 50)
        self.assertEqual(character["luck"], 6)

    def test_preset_rejects_unknown_role_or_roll_outside_one_to_ten(self):
        with self.assertRaises(ValueError):
            server.build_character_preset("Киберпсих", 6)
        with self.assertRaises(ValueError):
            server.build_character_preset("Соло", 11)


class CampaignBackupAPITests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.original = self.store.create_session("Тестовая кампания", "Вика")
        handler = type("TestHandler", (Handler,), {"store": self.store, "gm": OpenAICompatibleGM()})
        self.http_server = HTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.http_server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._close_server)

    def _close_server(self):
        self.http_server.shutdown()
        self.http_server.server_close()
        self.thread.join(timeout=2)
        self.store.close()

    def test_duplicate_campaign_create_request_id_replays_existing_session(self):
        self.store.reset_session()
        payload = {"campaignName": "Новый заход", "playerName": "Вика", "scenario": "jacket", "requestId": "create-replay-1"}
        request = Request(
            f"http://127.0.0.1:{self.http_server.server_port}/api/session",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST",
        )
        with urlopen(request) as response:
            first = json.load(response)
        duplicate_request = Request(
            f"http://127.0.0.1:{self.http_server.server_port}/api/session",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST",
        )
        with urlopen(duplicate_request) as response:
            duplicate = json.load(response)

        self.assertEqual(duplicate["session"]["id"], first["session"]["id"])
        self.assertTrue(duplicate["replayed"])

    def test_campaign_create_during_gm_turn_cannot_replace_the_active_session(self):
        before = self.store.get_state()
        request = Request(
            f"http://127.0.0.1:{self.http_server.server_port}/api/session",
            data=json.dumps({
                "campaignName": "Не перезаписывать", "playerName": "Вика", "scenario": "jacket",
                "requestId": "create-while-busy-1",
            }).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with self.store.gm_turn():
            try:
                urlopen(request)
            except HTTPError as error:
                status = error.code
                payload = json.load(error)
            else:
                self.fail("Создание должно быть отклонено во время хода ИИ-мастера")

        self.assertEqual(status, 409)
        self.assertIn("уже обрабатывается", payload["error"])
        self.assertEqual(self.store.get_state(), before)

    def test_campaign_backup_api_exports_versioned_full_session(self):
        with urlopen(f"http://127.0.0.1:{self.http_server.server_port}/api/session/backup") as response:
            self.assertEqual(response.status, 200)
            backup = json.load(response)

        self.assertEqual(backup["format"], "night-city-campaign")
        self.assertEqual(backup["version"], 1)
        self.assertEqual(backup["session"], self.original)
        self.assertIn("exportedAt", backup)

    def test_campaign_backup_restore_replaces_the_whole_session(self):
        expected = self.store.get_state()
        expected["scene"]["title"] = "Крыша над Кабуки"
        expected["events"].append({"id": "evt-backup", "kind": "note", "text": "Сохранённая улика"})
        expected["tracker"]["clues"] = ["Синий фургон"]
        expected["combatLibrary"] = {"npcTemplates": [{"name": "Охрана"}], "encounters": [{"name": "Склад"}]}
        expected["character"] = {"name": "Мика", "role": "Соло", "sheet": {"weapons": [{"name": "Пистолет"}]}}
        expected["combat"] = {"round": 3, "combatants": [{"name": "Охранник", "hp": 12}]}
        self.store._save(expected)
        backup = self.store.campaign_backup()
        self.store.create_session("Другая кампания", "Тим")
        request = Request(
            f"http://127.0.0.1:{self.http_server.server_port}/api/session/backup/restore",
            data=json.dumps(backup).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )

        with urlopen(request) as response:
            restored = json.load(response)["session"]

        self.assertEqual(restored, expected)
        self.assertEqual(self.store.get_state(), expected)

    def test_campaign_backup_restore_rejects_completed_lifecycle_without_ending_metadata(self):
        before = self.store.get_state()
        malformed = self.store.campaign_backup()
        malformed["session"]["lifecycle"] = {
            "status": "completed", "phase": "resolution", "completedAt": None, "endingSummary": "",
        }

        with self.assertRaisesRegex(ValueError, "завершения кампании"):
            self.store.restore_campaign_backup(malformed)

        self.assertEqual(self.store.get_state(), before)

    def test_campaign_backup_restore_accepts_a_large_journal(self):
        backup = {
            "format": "night-city-campaign", "version": 1,
            "session": {**self.original, "events": [{"id": "large", "kind": "note", "text": "x" * 800_000}]},
        }
        request = Request(
            f"http://127.0.0.1:{self.http_server.server_port}/api/session/backup/restore",
            data=json.dumps(backup).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urlopen(request) as response:
                status = response.status
                restored = json.load(response)["session"]
        except HTTPError as error:
            status = error.code
            restored = json.load(error)

        self.assertEqual(status, 200, restored)
        self.assertEqual(len(restored["events"][0]["text"]), 800_000)

    def test_unsupported_campaign_backup_version_does_not_change_session(self):
        before = self.store.get_state()
        request = Request(
            f"http://127.0.0.1:{self.http_server.server_port}/api/session/backup/restore",
            data=json.dumps({"format": "night-city-campaign", "version": 2, "session": self.original}).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            urlopen(request)
        except HTTPError as error:
            status = error.code
            payload = json.load(error)
        else:
            self.fail("Ожидался отказ для неподдерживаемой версии резервной копии")

        self.assertEqual(status, 400)
        self.assertIn("Версия резервной копии", payload["error"])
        self.assertEqual(self.store.get_state(), before)


if __name__ == "__main__":
    unittest.main()
