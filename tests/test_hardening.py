"""Hardening tests: HTTP validation, security headers, bounded server, events cap, schema migrations, logging."""
import http.client
import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from http.server import HTTPServer
from pathlib import Path

import server
from server import GameStore, Handler


def make_handler(store, gm=None):
    class GM:
        def status(self):
            return {"configured": False, "model": None, "message": "не подключён"}

    return type("TestHandler", (Handler,), {"store": store, "gm": gm or GM()})


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.store = GameStore(":memory:")
        handler = make_handler(self.store)
        self.http = HTTPServer(("127.0.0.1", 0), handler)
        self.port = self.http.server_port
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(timeout=2)
        self.store.close()

    def request(self, method, path, payload=None, raw_path=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        target = raw_path if raw_path is not None else path
        connection.request(method, target, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        try:
            parsed = json.loads(data.decode("utf-8")) if data else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            parsed = {}
        return response.status, dict(response.getheaders()), parsed


def raw_http(port, raw_request_bytes, timeout=5.0):
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(raw_request_bytes)
        chunks = []
        while True:
            try:
                chunk = sock.recv(4096)
            except (socket.timeout, ConnectionResetError):
                break
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)


class HttpHardeningTests(ServerCase):
    def test_api_responses_carry_security_and_no_store_headers(self):
        status, headers, payload = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        lowered = {key.lower(): value for key, value in headers.items()}
        self.assertEqual(lowered.get("x-content-type-options"), "nosniff")
        self.assertEqual(lowered.get("referrer-policy"), "no-referrer")
        self.assertEqual(lowered.get("cache-control"), "no-store")
        self.assertEqual(lowered.get("x-frame-options"), "SAMEORIGIN")

    def test_html_page_has_content_security_policy(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        lowered = {key.lower(): value for key, value in headers.items()}
        csp = lowered.get("content-security-policy", "")
        self.assertIn("script-src 'self'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertIn("frame-src 'self'", csp)

    def test_api_rules_and_backup_routes(self):
        status, _, payload = self.request("GET", "/api/rules")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["digest"]["sections"]), 14)
        status, _, payload = self.request("GET", "/api/session/backup")
        self.assertEqual(status, 404)
        self.store.create_session("Проверка", "Тим")
        status, _, payload = self.request("GET", "/api/session/backup")
        self.assertEqual(status, 200)
        self.assertEqual(payload["format"], "night-city-campaign")
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["session"]["campaignName"], "Проверка")

    def test_static_path_traversal_is_blocked(self):
        for raw_path in ("/kuznitsa/../server.py", "/kuznitsa/%2e%2e/server.py", "/fonts/../server.py"):
            status, _, _ = self.request("GET", "/", raw_path=raw_path)
            self.assertEqual(status, 404, raw_path)

    def test_negative_content_length_is_rejected_without_hanging(self):
        started = time.monotonic()
        response = raw_http(self.port, b"POST /api/campaigns HTTP/1.0\r\nContent-Length: -1\r\n\r\n")
        self.assertLess(time.monotonic() - started, 3)
        self.assertTrue(response.startswith(b"HTTP/1.0 400"), response[:60])

    def test_non_numeric_and_oversized_content_length_are_rejected(self):
        response = raw_http(self.port, b"POST /api/campaigns HTTP/1.0\r\nContent-Length: abc\r\n\r\n")
        self.assertTrue(response.startswith(b"HTTP/1.0 400"), response[:60])
        response = raw_http(self.port, b"POST /api/campaigns HTTP/1.0\r\nContent-Length: 9999999\r\n\r\n")
        self.assertTrue(response.startswith(b"HTTP/1.0 400"), response[:60])

    def test_unexpected_errors_are_logged_with_traceback(self):
        original = self.store.get_state
        calls = {"count": 0}

        def broken():
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("тестовый сбой")
            return original()

        self.store.get_state = broken
        try:
            with self.assertLogs("nightcity", level="ERROR") as logs:
                status, _, payload = self.request("GET", "/api/session/backup")
            self.assertEqual(status, 500)
            self.assertIn("Внутренняя ошибка сервера", payload.get("error", ""))
            self.assertIn("Необработанная ошибка", "\n".join(logs.output))
            self.assertIn("RuntimeError", "\n".join(logs.output))
        finally:
            self.store.get_state = original


class BoundedServerTests(unittest.TestCase):
    def test_extra_connections_get_503_when_slots_are_full(self):
        store = GameStore(":memory:")

        from nightcity.http import BoundedThreadingHTTPServer

        class ZeroSlots(BoundedThreadingHTTPServer):
            max_workers = 0

        handler = make_handler(store)
        server_obj = ZeroSlots(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server_obj.serve_forever, daemon=True)
        thread.start()
        try:
            response = raw_http(server_obj.server_port, b"GET /api/health HTTP/1.0\r\n\r\n")
            self.assertIn(b"503 Service Unavailable", response)
        finally:
            server_obj.shutdown()
            server_obj.server_close()
            thread.join(timeout=2)
            store.close()


class EventLimitTests(unittest.TestCase):
    def test_save_trims_journal_and_backup_roundtrips(self):
        store = GameStore(":memory:")
        try:
            store.create_session("Длинная", "Тим")
            state = store.get_state()
            extra = [{"id": f"e{i}", "at": "2026-12-29T00:00:00Z", "kind": "system", "actor": "Система", "text": f"событие {i}"}
                     for i in range(server.MAX_EVENTS + 400)]
            total = len(state["events"]) + len(extra)
            expected_archived = total - server.MAX_EVENTS
            state["events"].extend(extra)
            store._save(state)
            saved = store.get_state()
            self.assertEqual(len(saved["events"]), server.MAX_EVENTS)
            self.assertEqual(saved["archivedEvents"], expected_archived)
            self.assertEqual(saved["events"][-1]["text"], f"событие {server.MAX_EVENTS + 399}")

            backup = store.campaign_backup()
            other = GameStore(":memory:")
            try:
                restored = other.restore_campaign_backup(backup)
                self.assertEqual(len(restored["events"]), server.MAX_EVENTS)
                self.assertEqual(restored["archivedEvents"], expected_archived)
            finally:
                other.close()
        finally:
            store.close()

    def test_restore_rejects_oversized_journal_and_bad_archive_counter(self):
        store = GameStore(":memory:")
        try:
            store.create_session("Проверка", "Тим")
            payload = store.campaign_backup()
            big = json.loads(json.dumps(payload))
            big["session"]["events"] = [{"id": f"x{i}", "kind": "system", "text": "x"} for i in range(server.MAX_RESTORE_EVENTS + 1)]
            with self.assertRaisesRegex(ValueError, "Журнал кампании"):
                store.restore_campaign_backup(big)
            bad = json.loads(json.dumps(payload))
            bad["session"]["archivedEvents"] = -5
            with self.assertRaisesRegex(ValueError, "архивных событий"):
                store.restore_campaign_backup(bad)
        finally:
            store.close()


class SchemaMigrationTests(unittest.TestCase):
    def test_new_campaign_has_schema_version_and_pure_read_get_state(self):
        store = GameStore(":memory:")
        try:
            store.create_session("Проверка", "Тим")
            state = store.get_state()
            self.assertEqual(state["schemaVersion"], server.CAMPAIGN_STATE_VERSION)
            # get_state must not write: strip a field in the raw payload and check it stays after reads.
            payload = json.loads(store._db.execute("SELECT payload FROM session WHERE singleton = 1").fetchone()[0])
            payload.pop("schemaVersion")
            payload.pop("tracker")
            store._db.execute("UPDATE session SET payload = ? WHERE singleton = 1", (json.dumps(payload, ensure_ascii=False),))
            store._db.commit()
            normalized = store.get_state()
            self.assertEqual(normalized["schemaVersion"], server.CAMPAIGN_STATE_VERSION)
            self.assertEqual(normalized["tracker"]["objective"], "Найти памятную куртку")
            raw_after = store._db.execute("SELECT payload FROM session WHERE singleton = 1").fetchone()[0]
            self.assertNotIn("schemaVersion", json.loads(raw_after))
        finally:
            store.close()

    def test_legacy_database_gets_columns_and_request_id_backfill(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite3"
            connection = sqlite3.connect(db_path)
            connection.execute("CREATE TABLE session (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), payload TEXT NOT NULL)")
            connection.execute(
                "CREATE TABLE campaigns (id TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            legacy_state = {
                "id": "legacy1", "campaignName": "Старая", "scenario": "jacket", "epoch": "2045",
                "playerName": "Тим", "createdAt": "2026-12-01T10:00:00Z",
                "scene": {"title": "Сцена", "location": "", "description": ""},
                "character": None, "events": [], "createRequestId": "legacy-request-1",
                "createRequestPayload": {"campaignName": "Старая", "playerName": "Тим", "scenario": "jacket"},
            }
            payload = json.dumps(legacy_state, ensure_ascii=False)
            connection.execute("INSERT INTO session(singleton, payload) VALUES(1, ?)", (payload,))
            connection.execute(
                "INSERT INTO campaigns(id, payload, created_at, updated_at) VALUES(?, ?, ?, ?)",
                ("legacy1", payload, "2026-12-01T10:00:00Z", "2026-12-01T10:00:00Z"),
            )
            connection.commit()
            connection.close()

            store = GameStore(db_path)
            try:
                columns = {row[1] for row in store._db.execute("PRAGMA table_info(campaigns)").fetchall()}
                self.assertIn("create_request_id", columns)
                self.assertIn("schema_version", columns)
                row = store._db.execute("SELECT create_request_id, schema_version FROM campaigns WHERE id = 'legacy1'").fetchone()
                self.assertEqual(row[0], "legacy-request-1")
                self.assertEqual(row[1], 1)
                self.assertEqual(store.find_campaign_by_request_id("legacy-request-1")["id"], "legacy1")
                normalized = store.get_state()
                self.assertEqual(normalized["schemaVersion"], server.CAMPAIGN_STATE_VERSION)
                self.assertEqual(normalized["memory"]["facts"], [])
                self.assertEqual(normalized["combatLibrary"], {"npcTemplates": [], "encounters": []})
                listed = store.list_campaigns()
                self.assertEqual([item["id"] for item in listed], ["legacy1"])
                self.assertTrue(listed[0]["active"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
