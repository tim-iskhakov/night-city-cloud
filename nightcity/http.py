from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from urllib.parse import unquote, urlparse

from .config import ROOT, WEB_ROOT
from .content import SKILL_CATALOG, CHARACTER_PRESETS, RULES_DIGEST, campaign_catalog_public
from .errors import (
    AIConfigError, AIRequestError, GMTurnBusyError, PendingGMReplyError,
    IdempotencyConflictError, CampaignAlreadyExistsError,
)
from .gm import OpenAICompatibleGM, create_gm_from_env
from .store import GameStore, resolve_roll_turn

LOGGER = logging.getLogger("nightcity.http")

# Same-origin CSP for the SPA: external scripts are local files, styles are inline-heavy
# (style attributes and the injected shadow-root stylesheet), images include data:/blob: portraits.
HTML_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; font-src 'self'; frame-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'"
)
SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "SAMEORIGIN"),
)


class Handler(BaseHTTPRequestHandler):
    store: GameStore
    gm: OpenAICompatibleGM
    timeout = 30  # seconds; читать запрос дольше — подозрительно (slowloris и т.п.)

    def log_message(self, format, *args):
        LOGGER.debug("%s %s", getattr(self, "address_string", lambda: "-")(), format % args)

    def log_request(self, code="-", size="-"):
        path = (getattr(self, "path", "") or "").split("?", 1)[0]
        started = getattr(self, "_started", None)
        duration = f"{(time.monotonic() - started) * 1000:.0f}ms" if started is not None else "-"
        client = self.client_address[0] if self.client_address else "-"
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            code_int = 0
        LOGGER.log(
            logging.WARNING if code_int >= 500 else logging.INFO,
            "%s %s %s → %s (%s, %s)", client, getattr(self, "command", "-"), path, code, size, duration,
        )

    def _json(self, status: int, value: dict) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for header_name, header_value in SECURITY_HEADERS:
                self.send_header(header_name, header_value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError) as error:
            # Mobile browsers may abandon a long GM request before Hermes responds.
            # The action/reply is already persisted; do not turn that normal disconnect
            # into a misleading server-side 500.
            LOGGER.info("Клиент отключился до JSON-ответа %s: %s", getattr(self, "path", "-"), type(error).__name__)

    def _read_json(self, max_bytes: int = 750_000) -> dict:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(str(raw_length).strip() or "0")
        except (TypeError, ValueError):
            raise ValueError("Некорректный Content-Length") from None
        if length < 0:
            raise ValueError("Некорректный Content-Length")
        if length > max_bytes:
            raise ValueError("Запрос слишком большой")
        body = self.rfile.read(length) if length else b"{}"
        value = json.loads(body.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Ожидался JSON-объект")
        return value

    def _handle_error(self, error: Exception) -> None:
        if isinstance(error, (AIConfigError, AIRequestError)):
            LOGGER.warning("ИИ-мастер: %s: %s", type(error).__name__, error)
        elif not isinstance(error, (GMTurnBusyError, PendingGMReplyError, IdempotencyConflictError,
                                    CampaignAlreadyExistsError, KeyError, ValueError)):
            LOGGER.exception(
                "Необработанная ошибка %s %s", getattr(self, "command", "-"), getattr(self, "path", "-")
            )
        if isinstance(error, GMTurnBusyError):
            self._json(409, {"error": str(error)})
        elif isinstance(error, PendingGMReplyError):
            self._json(409, {"error": str(error), "session": self.store.get_state(), "ai": self.gm.status()})
        elif isinstance(error, IdempotencyConflictError):
            self._json(409, {"error": str(error), "session": self.store.get_state(), "ai": self.gm.status()})
        elif isinstance(error, CampaignAlreadyExistsError):
            self._json(409, {"error": str(error), "session": self.store.get_state(), "ai": self.gm.status()})
        elif isinstance(error, KeyError):
            self._json(404, {"error": str(error.args[0])})
        elif isinstance(error, ValueError):
            self._json(400, {"error": str(error)})
        elif isinstance(error, AIConfigError):
            self._json(503, {"error": str(error), "ai": self.gm.status()})
        elif isinstance(error, AIRequestError):
            self._json(502, {"error": str(error), "ai": self.gm.status()})
        else:
            self._json(500, {"error": "Внутренняя ошибка сервера"})

    def do_GET(self):
        self._started = time.monotonic()
        path = unquote(urlparse(self.path).path)
        for prefix, folder in (("/kuznitsa/", "kuznitsa"), ("/map/", "map"), ("/fonts/", "fonts")):
            if not path.startswith(prefix):
                continue
            static_root = (WEB_ROOT / folder).resolve()
            target = (WEB_ROOT / path.lstrip("/")).resolve()
            if not target.is_relative_to(static_root) or not target.is_file():
                self.send_error(404)
                return
            content = target.read_bytes()
            suffix = target.suffix.lower()
            content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if suffix == ".woff2":
                content_type = "font/woff2"
            elif suffix == ".otf":
                content_type = "font/otf"
            if content_type.startswith("text/") or content_type in ("application/javascript", "application/json", "image/svg+xml"):
                content_type += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-cache")
            for header_name, header_value in SECURITY_HEADERS:
                self.send_header(header_name, header_value)
            self.end_headers()
            self.wfile.write(content)
            return
        if path == "/api/health":
            self._json(200, {"ok": True, "service": "night-city-solo-session"})
            return
        if path == "/api/session/backup":
            try:
                self._json(200, self.store.campaign_backup())
            except Exception as error:
                self._handle_error(error)
            return
        if path == "/api/session":
            campaigns = self.store.list_campaigns()
            self._json(200, {
                "session": self.store.get_state(),
                "ai": self.gm.status(),
                "skillCatalog": SKILL_CATALOG,
                "characterPresets": CHARACTER_PRESETS,
                "campaigns": campaigns,
                "catalog": campaign_catalog_public(),
                "rulesDigest": RULES_DIGEST,
                "activeCampaignId": next((item["id"] for item in campaigns if item.get("active")), None),
            })
            return
        if path == "/api/campaigns/catalog":
            self._json(200, {"catalog": campaign_catalog_public()})
            return
        if path == "/api/campaigns":
            campaigns = self.store.list_campaigns()
            self._json(200, {
                "campaigns": campaigns,
                "activeCampaignId": next((item["id"] for item in campaigns if item.get("active")), None),
            })
            return
        if path == "/api/rules":
            self._json(200, {"digest": RULES_DIGEST})
            return
        assets = {"/": "solo.html", "/index.html": "solo.html", "/solo.js": "solo.js", "/kuznitsa-loader.js": "kuznitsa-loader.js", "/night-city-ui.css": "night-city-ui.css"}
        name = assets.get(path)
        if not name:
            self.send_error(404)
            return
        try:
            content = (WEB_ROOT / name).read_bytes()
            if name.endswith(".html"):
                mime = "text/html; charset=utf-8"
            elif name.endswith(".js"):
                mime = "text/javascript; charset=utf-8"
            else:
                mime = "text/css; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-cache")
            for header_name, header_value in SECURITY_HEADERS:
                self.send_header(header_name, header_value)
            if name.endswith(".html"):
                self.send_header("Content-Security-Policy", HTML_CONTENT_SECURITY_POLICY)
            self.end_headers()
            self.wfile.write(content)
        except OSError:
            self._json(500, {"error": "Файлы интерфейса не найдены"})

    def do_POST(self):
        self._started = time.monotonic()
        try:
            path = unquote(urlparse(self.path).path).strip("/").split("/")
            payload = self._read_json(max_bytes=10_000_000 if path == ["api", "session", "backup", "restore"] else 750_000)
            if path == ["api", "session", "backup", "restore"]:
                with self.store.gm_turn():
                    session = self.store.restore_campaign_backup(payload)
                self._json(200, {"session": session, "backupVersion": 1})
                return
            if path == ["api", "session"]:
                with self.store.gm_turn():
                    normalized = self.store.normalize_session_create(payload)
                    request_id = self.store.clean_request_id(payload)
                    current = self.store.get_state()
                    if request_id and current and current.get("createRequestId") == request_id:
                        if current.get("createRequestPayload") != normalized:
                            raise IdempotencyConflictError("Этот ID уже использован для создания другой кампании.")
                        self._json(200, {"session": current, "ai": self.gm.status(), "replayed": True})
                        return
                    if current is not None:
                        raise CampaignAlreadyExistsError(
                            "Кампания уже начата. Продолжи её или создай новую кампанию из каталога."
                        )
                    session = self.store.create_session(
                        normalized["campaignName"], normalized["playerName"], normalized["scenario"],
                        request_id=request_id, request_payload=normalized,
                    )
                    self._json(201, {"session": session, "ai": self.gm.status()})
                return
            if path == ["api", "campaigns"]:
                with self.store.gm_turn():
                    normalized = self.store.normalize_session_create(payload)
                    request_id = self.store.clean_request_id(payload)
                    if request_id:
                        existing = self.store.find_campaign_by_request_id(request_id)
                        if existing:
                            if existing.get("createRequestPayload") != normalized:
                                raise IdempotencyConflictError("Этот ID уже использован для создания другой кампании.")
                            self._json(200, {"session": existing, "ai": self.gm.status(), "replayed": True,
                                             "campaigns": self.store.list_campaigns()})
                            return
                    session = self.store.create_session(
                        normalized["campaignName"], normalized["playerName"], normalized["scenario"],
                        request_id=request_id, request_payload=normalized,
                    )
                    self._json(201, {"session": session, "ai": self.gm.status(), "campaigns": self.store.list_campaigns()})
                return
            if len(path) == 4 and path[0] == "api" and path[1] == "campaigns" and path[3] == "activate":
                with self.store.gm_turn():
                    session = self.store.activate_campaign(path[2])
                self._json(200, {"session": session, "ai": self.gm.status(), "campaigns": self.store.list_campaigns()})
                return
            if len(path) == 4 and path[0] == "api" and path[1] == "campaigns" and path[3] == "delete":
                with self.store.gm_turn():
                    self.store.delete_campaign(path[2])
                self._json(200, {"ok": True, "session": self.store.get_state(), "campaigns": self.store.list_campaigns()})
                return
            if path == ["api", "session", "character"]:
                character = self.store.set_character(payload.get("character", {}))
                self._json(200, {"character": character, "session": self.store.get_state()})
                return
            if path == ["api", "session", "combat", "npc-template"]:
                template = self.store.save_npc_template(payload)
                self._json(201, {"template": template, "session": self.store.get_state()})
                return
            if path == ["api", "session", "combat", "encounter-preset"]:
                preset = self.store.save_encounter_preset(payload)
                self._json(201, {"preset": preset, "session": self.store.get_state()})
                return
            if path == ["api", "session", "combat", "damage"]:
                result = self.store.apply_damage(
                    payload.get("amount"),
                    zone=payload.get("zone", "body"),
                    ignore_armor=payload.get("ignoreArmor", False),
                )
                self._json(200, result)
                return
            if path == ["api", "session", "combat", "heal"]:
                self._json(200, self.store.apply_healing(payload.get("amount")))
                return
            if path == ["api", "session", "combat", "attack"]:
                with self.store.gm_turn():
                    request_id = self.store.clean_request_id(payload)
                    existing = self.store.action_for_request_id(request_id)
                    if existing:
                        prior_action, _ = existing
                        if prior_action.get("requestType") != "combat_attack" or prior_action.get("attackRequest") != self.store.normalize_attack_request(payload):
                            raise IdempotencyConflictError("Этот ID уже использован для другой атаки; отправь атаку заново.")
                        self._json(409, {
                            "error": "Эта атака с тем же ID уже применена; повторная атака отменена. Смотри сохранённый бросок в журнале.",
                            "session": self.store.get_state(), "ai": self.gm.status(), "attackAlreadyApplied": True,
                        })
                        return
                    result = self.store.attack_weapon(payload)
                    try:
                        answer = self.gm.respond(self.store.get_state())
                    except (AIConfigError, AIRequestError) as error:
                        status = 503 if isinstance(error, AIConfigError) else 502
                        result.update({"error": str(error), "ai": self.gm.status()})
                        self._json(status, result)
                        return
                    self.store.add_gm_reply(answer, reply_to=result["action"]["id"])
                    result.update({"continued": True, "reply": answer, "session": self.store.get_state(), "ai": self.gm.status()})
                    self._json(201, result)
                return
            if path == ["api", "session", "combat", "initiative", "start"]:
                session = self.store.start_combat(payload.get("npcs", []))
                self._json(201, {"session": session})
                return
            if path == ["api", "session", "combat", "initiative", "next"]:
                self._json(200, {"session": self.store.advance_combat()})
                return
            if path == ["api", "session", "combat", "armor"]:
                session = self.store.set_armor(payload.get("bodySp", 0), payload.get("headSp", 0))
                self._json(200, {"session": session})
                return
            if path == ["api", "session", "tracker"]:
                session = self.store.update_tracker(payload)
                self._json(200, {"session": session})
                return
            if path in (["api", "session", "state-proposals", "accept"], ["api", "session", "state-proposals", "reject"]):
                accept = path[-1] == "accept"
                session = self.store.resolve_campaign_update(payload.get("proposalId", ""), accept=accept)
                self._json(200, {"session": session})
                return
            if path == ["api", "session", "roll"]:
                result = resolve_roll_turn(self.store, self.gm, payload)
                error = result.pop("error", None)
                if error:
                    status = 503 if isinstance(error, AIConfigError) else 502
                    result["error"] = str(error)
                    self._json(status, result)
                    return
                self._json(201, result)
                return
            if path == ["api", "session", "turn"]:
                with self.store.gm_turn():
                    request_id = payload.get("requestId", "")
                    existing = self.store.action_for_request_id(request_id)
                    if existing:
                        prior_action, prior_reply = existing
                        if prior_action.get("text") != str(payload.get("text", "")).strip():
                            raise IdempotencyConflictError("Этот ID уже использован для другого действия; отправь ход заново.")
                        if prior_reply:
                            self._json(200, {
                                "reply": prior_reply["text"], "session": self.store.get_state(),
                                "ai": self.gm.status(), "replayed": True,
                            })
                            return
                        raise PendingGMReplyError("Этот ход уже сохранён и ждёт ответа ИИ-мастера; используй «Повторить последний ход».")
                    action = self.store.submit_action(payload.get("text", ""), request_id=request_id)
                    try:
                        answer = self.gm.respond(self.store.get_state())
                    except (AIConfigError, AIRequestError) as error:
                        self._json(503 if isinstance(error, AIConfigError) else 502, {
                            "error": str(error), "action": action, "session": self.store.get_state(), "ai": self.gm.status(),
                        })
                        return
                    self.store.add_gm_reply(answer, reply_to=action["id"])
                    self._json(200, {"reply": answer, "session": self.store.get_state(), "ai": self.gm.status()})
                return
            if path == ["api", "session", "retry"]:
                with self.store.gm_turn():
                    session = self.store.get_state()
                    if session is None:
                        raise KeyError("Сначала начни кампанию")
                    pending_action_id = self.store.pending_action_id()
                    if pending_action_id is None:
                        raise ValueError("Нет неотвеченного действия для повтора")
                    answer = self.gm.respond(session)
                    self.store.add_gm_reply(answer, reply_to=pending_action_id)
                    self._json(200, {"reply": answer, "session": self.store.get_state(), "ai": self.gm.status()})
                return
            if path == ["api", "session", "reset"]:
                with self.store.gm_turn():
                    self.store.reset_session()
                self._json(200, {"ok": True})
                return
            self._json(404, {"error": "Маршрут не найден"})
        except Exception as error:
            self._handle_error(error)


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer с ограничением одновременных соединений и демоническими потоками."""

    daemon_threads = True
    request_queue_size = 64
    max_workers = 32

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_workers)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            LOGGER.warning("Слишком много одновременных соединений; отклоняю %s", client_address[0])
            try:
                request.settimeout(0.05)
                try:
                    request.recv(1024)  # дочитать запрос, чтобы закрытие не вызывало RST
                except OSError:
                    pass
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                request.shutdown(0)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def configure_logging() -> logging.Logger:
    """Пишем лог сервера в data/server.log (или NIGHTCITY_LOG), предупреждения — ещё и в консоль."""
    logger = logging.getLogger("nightcity")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        log_path = Path(os.environ.get("NIGHTCITY_LOG") or (ROOT / "data" / "server.log"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        pass
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(formatter)
    logger.addHandler(console)
    return logger


def serve(host: str = "127.0.0.1", port: int = 8765, db_path: str | None = None) -> None:
    logger = configure_logging()
    database = db_path or os.environ.get("CYBERPUNK_DB", str(ROOT / "data" / "campaigns.sqlite3"))
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    store = GameStore(database)
    gm = create_gm_from_env()
    handler = type("AppHandler", (Handler,), {"store": store, "gm": gm})
    server = BoundedThreadingHTTPServer((host, port), handler)
    actual_port = server.server_address[1]
    print(f"Night City solo session: http://{host}:{actual_port}", flush=True)
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("LAN-режим: сервер доступен другим устройствам в сети без аутентификации.", flush=True)

    def _request_shutdown(signum, frame):
        logger.info("Получен сигнал %s, останавливаю сервер", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _request_shutdown)
    except (ValueError, OSError):
        pass
    logger.info("Сервер запущен на %s:%s (база: %s, ИИ: %s)", host, actual_port, database, gm.status().get("model"))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Остановка по Ctrl+C")
    finally:
        server.server_close()
        store.close()
        logger.info("Сервер остановлен")
