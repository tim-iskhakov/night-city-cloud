import json
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server
from server import GameStore, Handler, build_gm_context, campaign_brief_for_gm

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_CAMPAIGNS = {"jacket", "karaoke-night", "nothing-to-wear"}


class FakeGM:
    def __init__(self, answer="Ход принят. Что дальше?"):
        self.answer = answer
        self.calls = 0

    def status(self):
        return {"configured": True, "model": "fake", "message": "ИИ-мастер подключён."}

    def respond(self, state):
        self.calls += 1
        return self.answer


class SlowGM(FakeGM):
    def __init__(self, delay=0.7, answer="Медленный ответ ИИ-мастера."):
        super().__init__(answer)
        self.delay = delay
        self.started = threading.Event()

    def respond(self, state):
        self.calls += 1
        self.started.set()
        time.sleep(self.delay)
        return self.answer


class ApiTestCase(unittest.TestCase):
    def make_gm(self):
        return FakeGM()

    def setUp(self):
        self.store = GameStore(":memory:")
        self.gm = self.make_gm()
        handler = type("TestHandler", (Handler,), {"store": self.store, "gm": self.gm})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.store.close()

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            f"http://127.0.0.1:{self.server.server_port}{path}",
            data=data, headers={"Content-Type": "application/json"}, method=method,
        )
        try:
            with urlopen(request) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)


class CampaignCatalogTests(unittest.TestCase):
    def test_catalog_loads_the_three_russian_campaigns(self):
        self.assertTrue(EXPECTED_CAMPAIGNS.issubset(set(server.CAMPAIGN_CATALOG)))
        for campaign_id in sorted(EXPECTED_CAMPAIGNS):
            campaign = server.CAMPAIGN_CATALOG[campaign_id]
            with self.subTest(campaign=campaign_id):
                self.assertEqual(campaign["id"], campaign_id)
                self.assertEqual([beat["phase"] for beat in campaign["beats"]],
                                 ["hook", "investigation", "climax", "resolution"])
                self.assertGreaterEqual(len(campaign["endings"]), 2)
                self.assertTrue(campaign["start"]["objective"].strip())
                self.assertTrue(campaign["opening"]["description"].strip())
                self.assertGreaterEqual(len(campaign["gm"]["facts"]), 5)

    def test_public_catalog_meta_hides_gm_spoilers(self):
        for meta in server.campaign_catalog_public():
            with self.subTest(campaign=meta["id"]):
                serialized = json.dumps(meta, ensure_ascii=False)
                self.assertNotIn("premise", serialized)
                self.assertNotIn("secrets", serialized)
                self.assertNotIn("gm", meta)
                self.assertTrue(meta["title"].strip())
                self.assertTrue(meta["summary"].strip())

    def test_every_campaign_file_passes_the_full_validator(self):
        validator = ROOT / "tools" / "validate_campaign.py"
        for path in sorted((ROOT / "data" / "campaigns").glob("*.json")):
            with self.subTest(campaign=path.name):
                result = subprocess.run([sys.executable, str(validator), str(path)],
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_rules_digest_is_complete_and_valid(self):
        digest = server.RULES_DIGEST
        self.assertEqual(len(digest.get("sections", [])), 14)
        self.assertTrue(all(section.get("pages") for section in digest["sections"]))
        validator = ROOT / "tools" / "validate_rules_digest.py"
        result = subprocess.run([sys.executable, str(validator)], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class CampaignStartTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.addCleanup(self.store.close)

    def test_new_session_uses_template_scene_tracker_and_memory(self):
        campaign = server.CAMPAIGN_CATALOG["karaoke-night"]
        session = self.store.create_session("", "Вика", scenario="karaoke-night")

        self.assertEqual(session["scenario"], "karaoke-night")
        self.assertEqual(session["campaignName"], campaign["title"])
        self.assertEqual(session["scene"]["title"], campaign["opening"]["title"])
        self.assertEqual(session["scene"]["description"], campaign["opening"]["description"])
        self.assertEqual(session["tracker"]["objective"], campaign["start"]["objective"])
        self.assertEqual(session["tracker"]["clues"], campaign["start"]["clues"])
        self.assertEqual(session["lifecycle"]["phase"], "hook")
        self.assertEqual(session["memory"], {"facts": [], "turns": 0, "lastProgressTurn": 0, "recap": ""})

    def test_unknown_scenario_is_rejected_for_create_and_normalize(self):
        with self.assertRaisesRegex(ValueError, "Неизвестная кампания"):
            self.store.create_session("Икс", "Вика", scenario="no-such-campaign")
        with self.assertRaisesRegex(ValueError, "Неизвестная кампания"):
            self.store.normalize_session_create({"playerName": "Вика", "scenario": "no-such-campaign"})

    def test_normalize_session_create_defaults_name_to_template_title(self):
        normalized = self.store.normalize_session_create({"playerName": "Вика", "scenario": "nothing-to-wear"})
        self.assertEqual(normalized["campaignName"], server.CAMPAIGN_CATALOG["nothing-to-wear"]["title"])
        self.assertEqual(normalized["scenario"], "nothing-to-wear")


class GmBriefAndMemoryTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.addCleanup(self.store.close)

    def test_gm_context_includes_campaign_brief_for_current_phase(self):
        campaign = server.CAMPAIGN_CATALOG["jacket"]
        self.store.create_session("Куртка", "Вика", scenario="jacket")
        context = build_gm_context(self.store.get_state())

        brief = context["campaign_brief"]
        self.assertEqual(brief["title"], campaign["title"])
        self.assertEqual(brief["premise"], campaign["gm"]["premise"])
        self.assertEqual(brief["phase"]["id"], "hook")
        self.assertEqual(brief["phase"]["objective"], campaign["beats"][0]["objective"])
        self.assertEqual(brief["phase"]["advance"], campaign["beats"][0]["advance"])
        self.assertEqual(brief["next_phase"]["id"], "investigation")
        self.assertNotIn("endings", brief)
        self.assertEqual(context["gm_memory"], {"facts": [], "stalled_turns": 0, "ending_reminder": False})

    def test_gm_context_switches_to_resolution_brief_with_endings(self):
        self.store.create_session("Куртка", "Вика", scenario="jacket")
        state = self.store.get_state()
        state["lifecycle"]["phase"] = "resolution"
        self.store._save(state)

        brief = campaign_brief_for_gm("jacket", {"phase": "resolution"})
        self.assertEqual(brief["phase"]["id"], "resolution")
        self.assertIn("endings", brief)
        self.assertIn("next_phase", brief) if "next_phase" in brief else None
        self.assertEqual(len(brief["endings"]), len(server.CAMPAIGN_CATALOG["jacket"]["endings"]))

    def test_remember_markers_become_durable_memory_facts(self):
        self.store.create_session("Куртка", "Вика", scenario="jacket")
        event = self.store.add_gm_reply(
            "Фалько замолкает и смотрит в окно.\n[[REMEMBER|Фалько обещал 500 эдди за возврат куртки]]"
        )

        self.assertEqual(event["text"], "Фалько замолкает и смотрит в окно.")
        self.assertEqual(event["remembered"], ["Фалько обещал 500 эдди за возврат куртки"])
        self.assertEqual(self.store.get_state()["memory"]["facts"], ["Фалько обещал 500 эдди за возврат куртки"])

    def test_remember_deduplicates_and_limits_to_two_facts(self):
        self.store.create_session("Куртка", "Вика", scenario="jacket")
        first = self.store.add_gm_reply(
            "Ответ.\n[[REMEMBER|Первый факт]]\n[[REMEMBER|Второй факт]]\n[[REMEMBER|Третий лишний]]"
        )
        self.assertEqual(first["remembered"], ["Первый факт", "Второй факт"])
        second = self.store.add_gm_reply("Ещё ответ.\n[[REMEMBER|Первый факт]]\n[[REMEMBER|Новый факт]]")
        self.assertEqual(second["remembered"], ["Новый факт"])
        facts = self.store.get_state()["memory"]["facts"]
        self.assertEqual(facts, ["Первый факт", "Второй факт", "Новый факт"])

    def test_memory_facts_and_stalled_turns_reach_next_gm_context(self):
        self.store.create_session("Куртка", "Вика", scenario="jacket")
        self.store.set_character({"name": "Мика", "role": "Соло"})
        self.store.add_gm_reply("Ответ.\n[[REMEMBER|Фалько — кочевник, у него старый грузовик]]")
        for index in range(3):
            action = self.store.submit_action(f"Действие {index}", request_id=f"act-{index}")
            self.store.add_gm_reply("Мир ждёт.", reply_to=action["id"])

        context = build_gm_context(self.store.get_state())
        self.assertEqual(context["gm_memory"]["facts"], ["Фалько — кочевник, у него старый грузовик"])
        self.assertEqual(context["gm_memory"]["stalled_turns"], 3)
        self.assertFalse(context["gm_memory"]["ending_reminder"])

    def test_accepted_state_update_resets_stalled_turns(self):
        self.store.create_session("Куртка", "Вика", scenario="jacket")
        self.store.set_character({"name": "Мика", "role": "Соло"})
        self.store.submit_action("Осматриваюсь", request_id="a-1")
        self.store.add_gm_reply('Ты видишь след.\n[[STATE_UPDATE]]{"phase":"investigation","objective":"Идти по следу"}[[/STATE_UPDATE]]')
        self.assertEqual(build_gm_context(self.store.get_state())["gm_memory"]["stalled_turns"], 1)

        proposal = next(event for event in self.store.get_state()["events"]
                        if event.get("stateProposalStatus") == "pending")
        self.store.resolve_campaign_update(proposal["id"], accept=True)

        context = build_gm_context(self.store.get_state())
        self.assertEqual(context["gm_memory"]["stalled_turns"], 0)
        self.assertEqual(context["campaign_brief"]["phase"]["id"], "investigation")

    def test_ending_reminder_appears_on_resolution_phase_after_a_turn(self):
        self.store.create_session("Куртка", "Вика", scenario="jacket")
        self.store.set_character({"name": "Мика", "role": "Соло"})
        state = self.store.get_state()
        state["lifecycle"]["phase"] = "resolution"
        self.store._save(state)
        self.store.submit_action("Я готов уйти", request_id="fin-1")

        context = build_gm_context(self.store.get_state())
        self.assertTrue(context["gm_memory"]["ending_reminder"])


class MultiCampaignStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        self.addCleanup(self.store.close)

    def test_second_campaign_keeps_the_first_one(self):
        first = self.store.create_session("Первая", "Вика", scenario="jacket")
        self.store.set_character({"name": "Мика", "role": "Соло"})
        second = self.store.create_session("Вторая", "Вика", scenario="karaoke-night")

        listed = {item["id"]: item for item in self.store.list_campaigns()}
        self.assertEqual(set(listed), {first["id"], second["id"]})
        self.assertTrue(listed[second["id"]]["active"])
        self.assertFalse(listed[first["id"]]["active"])
        self.assertEqual(listed[first["id"]]["characterName"], "Мика")
        self.assertEqual(self.store.get_state()["id"], second["id"])

    def test_activate_and_delete_campaign(self):
        first = self.store.create_session("Первая", "Вика", scenario="jacket")
        self.store.set_character({"name": "Мика", "role": "Соло"})
        second = self.store.create_session("Вторая", "Вика", scenario="karaoke-night")

        restored = self.store.activate_campaign(first["id"])
        self.assertEqual(restored["character"]["name"], "Мика")
        self.assertEqual(self.store.get_state()["id"], first["id"])

        self.store.delete_campaign(second["id"])
        self.assertNotIn(second["id"], {item["id"] for item in self.store.list_campaigns()})
        self.assertEqual(self.store.get_state()["id"], first["id"])

        self.store.delete_campaign(first["id"])
        self.assertIsNone(self.store.get_state())

    def test_activating_missing_campaign_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.store.activate_campaign("missing-id")

    def test_legacy_single_session_database_is_migrated_into_campaign_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.sqlite3"
            legacy_state = {
                "id": "legacy000001", "campaignName": "Старая", "scenario": "jacket", "epoch": "2045",
                "playerName": "Вика", "createdAt": "2026-01-01T00:00:00+00:00",
                "scene": {"title": "Склад", "description": "Текст"},
                "character": None, "tracker": {"objective": "Найти памятную куртку", "clues": [], "contacts": []},
                "lifecycle": {"status": "active", "phase": "hook", "completedAt": None, "endingSummary": ""},
                "combatLibrary": {"npcTemplates": [], "encounters": []}, "events": [],
            }
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE session (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), payload TEXT NOT NULL)")
            connection.execute("INSERT INTO session(singleton, payload) VALUES(1, ?)", (json.dumps(legacy_state, ensure_ascii=False),))
            connection.commit()
            connection.close()

            migrated = GameStore(path)
            try:
                listed = migrated.list_campaigns()
                self.assertEqual([item["id"] for item in listed], ["legacy000001"])
                self.assertTrue(listed[0]["active"])
            finally:
                migrated.close()


class MultiCampaignApiTests(ApiTestCase):
    def test_new_campaign_endpoint_adds_second_campaign_without_touching_the_first(self):
        status, first = self.request("POST", "/api/campaigns", {"campaignName": "Первая", "playerName": "Вика", "scenario": "jacket"})
        self.assertEqual(status, 201, first)
        first_id = first["session"]["id"]
        self.store.set_character({"name": "Мика", "role": "Соло"})

        status, second = self.request("POST", "/api/campaigns", {"campaignName": "Вторая", "playerName": "Вика", "scenario": "karaoke-night"})
        self.assertEqual(status, 201, second)
        self.assertNotEqual(second["session"]["id"], first_id)
        self.assertEqual(second["session"]["scenario"], "karaoke-night")
        listed = {item["id"]: item for item in second["campaigns"]}
        self.assertEqual(set(listed), {first_id, second["session"]["id"]})
        self.assertEqual(listed[first_id]["characterName"], "Мика")

    def test_activate_and_delete_campaign_endpoints(self):
        _, first = self.request("POST", "/api/campaigns", {"campaignName": "Первая", "playerName": "Вика", "scenario": "jacket"})
        _, second = self.request("POST", "/api/campaigns", {"campaignName": "Вторая", "playerName": "Вика", "scenario": "karaoke-night"})

        status, activated = self.request("POST", f"/api/campaigns/{first['session']['id']}/activate", {})
        self.assertEqual(status, 200, activated)
        self.assertEqual(activated["session"]["id"], first["session"]["id"])
        self.assertTrue(next(item for item in activated["campaigns"] if item["id"] == first["session"]["id"])["active"])

        status, deleted = self.request("POST", f"/api/campaigns/{second['session']['id']}/delete", {})
        self.assertEqual(status, 200, deleted)
        self.assertEqual({item["id"] for item in deleted["campaigns"]}, {first["session"]["id"]})

        status, missing = self.request("POST", "/api/campaigns/unknown-id/activate", {})
        self.assertEqual(status, 404, missing)

    def test_session_endpoint_exposes_catalog_and_rules_digest_without_spoilers(self):
        status, payload = self.request("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertTrue(EXPECTED_CAMPAIGNS.issubset({item["id"] for item in payload["catalog"]}))
        self.assertEqual(len(payload["rulesDigest"]["sections"]), 14)
        self.assertNotIn("premise", json.dumps(payload["catalog"], ensure_ascii=False))
        self.assertEqual(payload["campaigns"], [])

    def test_create_over_existing_campaign_is_rejected_without_state_changes(self):
        status, created = self.request("POST", "/api/session", {"campaignName": "Первая", "playerName": "Вика", "scenario": "jacket"})
        self.assertEqual(status, 201, created)
        self.store.set_character({"name": "Мика", "role": "Соло"})
        before = self.store.get_state()

        for body in (
            {"campaignName": "Другая", "playerName": "Вика", "scenario": "jacket", "requestId": "fresh-id"},
            {"campaignName": "Другая", "playerName": "Вика", "scenario": "jacket"},
        ):
            with self.subTest(body=body):
                status, payload = self.request("POST", "/api/session", body)
                self.assertEqual(status, 409, payload)
                self.assertIn("Кампания уже начата", payload["error"])
                self.assertEqual(self.store.get_state(), before)

    def test_create_replay_and_conflict_keep_working(self):
        body = {"campaignName": "Первая", "playerName": "Вика", "scenario": "jacket", "requestId": "same-id"}
        status, created = self.request("POST", "/api/session", body)
        self.assertEqual(status, 201, created)

        status, replay = self.request("POST", "/api/session", body)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["session"]["id"], created["session"]["id"])

        status, conflict = self.request("POST", "/api/session", {**body, "campaignName": "Другая"})
        self.assertEqual(status, 409, conflict)


class SlowGmRaceTests(ApiTestCase):
    def make_gm(self):
        return SlowGM(delay=0.8)

    def setUp(self):
        super().setUp()
        self.store.create_session("Гонка", "Вика", scenario="jacket")
        self.store.set_character({"name": "Мика", "role": "Соло"})

    def _start_slow_turn(self):
        result = {}

        def run():
            result["response"] = self.request("POST", "/api/session/turn", {"text": "Осматриваю склад", "requestId": "slow-turn-1"})

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(self.gm.started.wait(3), "медленный ИИ-мастер не начал отвечать")
        return thread, result

    def test_reset_is_rejected_while_gm_answers_and_no_stale_event_lands(self):
        thread, result = self._start_slow_turn()
        status, payload = self.request("POST", "/api/session/reset", {})
        self.assertEqual(status, 409, payload)
        self.assertIn("уже обрабатывается", payload["error"])
        thread.join(timeout=5)

        turn_status, turn_payload = result["response"]
        self.assertIn(turn_status, (200, 201), turn_payload)
        state = self.store.get_state()
        self.assertIsNotNone(state)
        kinds = [event["kind"] for event in state["events"]]
        self.assertEqual(kinds.count("action"), 1)
        self.assertEqual(kinds.count("gm"), 1)
        self.assertEqual(kinds[-2:], ["action", "gm"])
        self.assertEqual(self.gm.calls, 1)

    def test_restore_is_rejected_while_gm_answers(self):
        backup = self.store.campaign_backup()
        thread, result = self._start_slow_turn()
        status, payload = self.request("POST", "/api/session/backup/restore", backup)
        self.assertEqual(status, 409, payload)
        self.assertIn("уже обрабатывается", payload["error"])
        thread.join(timeout=5)

        turn_status, turn_payload = result["response"]
        self.assertIn(turn_status, (200, 201), turn_payload)
        state = self.store.get_state()
        self.assertEqual(state["id"], backup["session"]["id"])
        kinds = [event["kind"] for event in state["events"]]
        self.assertEqual(kinds.count("action"), 1)
        self.assertEqual(kinds.count("gm"), 1)
        self.assertEqual(kinds[-2:], ["action", "gm"])

    def test_client_disconnect_during_slow_gm_does_not_drop_persisted_reply(self):
        payload = json.dumps({"text": "Осматриваю склад", "requestId": "disconnect-turn-1"}).encode()
        request = (
            f"POST /api/session/turn HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.server.server_port}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(payload)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode() + payload
        client = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=2)
        client.sendall(request)
        self.assertTrue(self.gm.started.wait(3), "медленный ИИ-мастер не начал отвечать")
        client.close()

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            events = self.store.get_state()["events"]
            if any(event["kind"] == "gm" for event in events):
                break
            time.sleep(0.05)
        state = self.store.get_state()
        kinds = [event["kind"] for event in state["events"]]
        self.assertEqual(kinds[-2:], ["action", "gm"])
        self.assertEqual(self.gm.calls, 1)


class IdempotencyAndProposalApiTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.store.create_session("Проверки", "Вика", scenario="jacket")
        self.store.set_character({"name": "Мика", "role": "Соло"})

    def test_same_turn_request_id_with_changed_text_conflicts(self):
        status, first = self.request("POST", "/api/session/turn", {"text": "Стучу в дверь", "requestId": "turn-A"})
        self.assertEqual(status, 200, first)
        before = self.store.get_state()

        status, conflict = self.request("POST", "/api/session/turn", {"text": "Ломаю дверь", "requestId": "turn-A"})
        self.assertEqual(status, 409, conflict)
        self.assertIn("другого действия", conflict["error"])
        self.assertEqual(self.store.get_state(), before)

        status, recovered = self.request("POST", "/api/session/turn", {"text": "Ломаю дверь", "requestId": "turn-B"})
        self.assertEqual(status, 200, recovered)
        self.assertEqual(self.gm.calls, 2)

    def test_double_accept_is_rejected(self):
        self.store.add_gm_reply('След ведёт в Пустоши.\n[[STATE_UPDATE]]{"phase":"investigation","objective":"Ехать в Пустоши"}[[/STATE_UPDATE]]')
        proposal = next(event for event in self.store.get_state()["events"] if event.get("stateProposalStatus") == "pending")

        status, accepted = self.request("POST", "/api/session/state-proposals/accept", {"proposalId": proposal["id"]})
        self.assertEqual(status, 200, accepted)
        self.assertEqual(accepted["session"]["lifecycle"]["phase"], "investigation")

        status, again = self.request("POST", "/api/session/state-proposals/accept", {"proposalId": proposal["id"]})
        self.assertEqual(status, 400, again)
        self.assertIn("уже обработано", again["error"])

    def test_backward_phase_proposal_is_rejected(self):
        self.store.add_gm_reply('Пора в город.\n[[STATE_UPDATE]]{"phase":"investigation"}[[/STATE_UPDATE]]')
        first = next(event for event in self.store.get_state()["events"] if event.get("stateProposalStatus") == "pending")
        self.assertEqual(self.request("POST", "/api/session/state-proposals/accept", {"proposalId": first["id"]})[0], 200)

        self.store.add_gm_reply('Снова начало.\n[[STATE_UPDATE]]{"phase":"hook"}[[/STATE_UPDATE]]')
        backward = next(event for event in self.store.get_state()["events"] if event.get("stateProposalStatus") == "pending")
        status, rejected = self.request("POST", "/api/session/state-proposals/accept", {"proposalId": backward["id"]})
        self.assertEqual(status, 400, rejected)
        self.assertIn("не может вернуться назад", rejected["error"])
        self.assertEqual(self.store.get_state()["lifecycle"]["phase"], "investigation")


if __name__ == "__main__":
    unittest.main()
