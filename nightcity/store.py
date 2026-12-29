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

from .config import (
    ROLE_NAMES, STAT_NAMES, SKILL_CATALOG, SKILL_BY_NAME, CAMPAIGN_PHASES,
    CAMPAIGN_PHASE_ORDER, GM_MEMORY_FACT_LIMIT, GM_CONTEXT_EVENT_LIMIT,
    CAMPAIGN_STATE_VERSION, MAX_EVENTS, MAX_RESTORE_EVENTS, MAX_RESTORE_ARCHIVED_EVENTS,
)
from .content import (
    CAMPAIGN_CATALOG, RULES_DIGEST, _campaign_problems, campaign_public_meta, campaign_map_points,
    normalize_skill_name, find_skill, build_character_preset, now_iso, new_tracker,
    red_scene_systems_for_gm, character_for_gm, roll_weapon_damage, resolve_check,
    wound_state, parse_roll_directive, parse_campaign_update, parse_remember_directives,
    new_campaign_lifecycle, new_campaign_memory, _clip_prompt_text, _bounded_prompt_value,
    _bounded_prompt_event,
)
from .errors import (
    AIConfigError, AIRequestError, GMTurnBusyError, PendingGMReplyError,
    IdempotencyConflictError, CampaignAlreadyExistsError,
)

class GameStore:
    def __init__(self, db_path: str | os.PathLike = "campaigns.sqlite3") -> None:
        self._lock = threading.RLock()
        self._gm_turn_lock = threading.Lock()
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS session (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), payload TEXT NOT NULL)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS campaigns ("
            "id TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        self._db.commit()
        self._migrate_schema()
        self._migrate_campaigns_table()

    def _migrate_schema(self) -> None:
        """Add columns introduced after the first public schema and backfill them from payloads."""
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(campaigns)").fetchall()}
        if "create_request_id" not in columns:
            self._db.execute("ALTER TABLE campaigns ADD COLUMN create_request_id TEXT")
        if "schema_version" not in columns:
            self._db.execute("ALTER TABLE campaigns ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1")
        rows = self._db.execute(
            "SELECT id, payload FROM campaigns WHERE create_request_id IS NULL"
        ).fetchall()
        for campaign_id, payload in rows:
            try:
                state = json.loads(payload)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(state, dict):
                continue
            request_id = state.get("createRequestId")
            version = state.get("schemaVersion")
            self._db.execute(
                "UPDATE campaigns SET create_request_id = ?, schema_version = ? WHERE id = ?",
                (
                    request_id.strip() if isinstance(request_id, str) and request_id.strip() else None,
                    version if isinstance(version, int) else 1,
                    campaign_id,
                ),
            )
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_campaigns_request_id ON campaigns(create_request_id)")
        self._db.commit()

    def _migrate_campaigns_table(self) -> None:
        """Existing single-session databases keep working: mirror the active row into campaigns."""
        row = self._db.execute("SELECT payload FROM session WHERE singleton = 1").fetchone()
        if not row:
            return
        try:
            state = json.loads(row[0])
        except (TypeError, json.JSONDecodeError):
            return
        campaign_id = state.get("id") if isinstance(state, dict) else None
        if not isinstance(campaign_id, str) or not campaign_id:
            return
        exists = self._db.execute("SELECT 1 FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if exists:
            return
        timestamp = str(state.get("createdAt") or now_iso())
        request_id = state.get("createRequestId")
        version = state.get("schemaVersion")
        self._db.execute(
            "INSERT INTO campaigns(id, payload, created_at, updated_at, create_request_id, schema_version) VALUES(?, ?, ?, ?, ?, ?)",
            (
                campaign_id, row[0], timestamp, now_iso(),
                request_id.strip() if isinstance(request_id, str) and request_id.strip() else None,
                version if isinstance(version, int) else 1,
            ),
        )
        self._db.commit()

    @contextmanager
    def gm_turn(self):
        if not self._gm_turn_lock.acquire(blocking=False):
            raise GMTurnBusyError("Ход ИИ-мастера уже обрабатывается; дождись ответа и не отправляй повторно.")
        try:
            yield
        finally:
            self._gm_turn_lock.release()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _load(self) -> dict | None:
        row = self._db.execute("SELECT payload FROM session WHERE singleton = 1").fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _encode_state(state: dict) -> str:
        return json.dumps(state, ensure_ascii=False, separators=(",", ":"))

    def _write_active(self, payload: str) -> None:
        self._db.execute(
            "INSERT INTO session(singleton, payload) VALUES(1, ?) "
            "ON CONFLICT(singleton) DO UPDATE SET payload = excluded.payload",
            (payload,),
        )

    @staticmethod
    def _trim_events(state: dict) -> bool:
        """Keep the journal bounded: the oldest events move into the `archivedEvents` counter."""
        events = state.get("events")
        if not isinstance(events, list) or len(events) <= MAX_EVENTS:
            return False
        overflow = len(events) - MAX_EVENTS
        state["events"] = events[-MAX_EVENTS:]
        previous = state.get("archivedEvents")
        state["archivedEvents"] = (previous if isinstance(previous, int) and previous >= 0 else 0) + overflow
        return True

    @staticmethod
    def _normalize_state(state: dict) -> bool:
        """Fill defaults and apply schema migrations in place; returns True when something changed."""
        changed = False
        if state.get("schemaVersion") != CAMPAIGN_STATE_VERSION:
            state["schemaVersion"] = CAMPAIGN_STATE_VERSION
            changed = True
        library = state.get("combatLibrary")
        if not isinstance(library, dict):
            state["combatLibrary"] = {"npcTemplates": [], "encounters": []}
            changed = True
        else:
            for key in ("npcTemplates", "encounters"):
                if not isinstance(library.get(key), list):
                    library[key] = []
                    changed = True
        tracker = state.get("tracker")
        if not isinstance(tracker, dict):
            state["tracker"] = new_tracker()
            changed = True
        else:
            if not isinstance(tracker.get("objective"), str):
                tracker["objective"] = "Найти памятную куртку"
                changed = True
            for key in ("clues", "contacts"):
                if not isinstance(tracker.get(key), list):
                    tracker[key] = []
                    changed = True
            scenario = state.get("scenario")
            catalog_campaign = CAMPAIGN_CATALOG.get(scenario, {}) if isinstance(scenario, str) else {}
            points_by_id = {point["id"]: point for point in campaign_map_points(catalog_campaign)}
            raw_points = tracker.get("mapPoints")
            if not isinstance(raw_points, list):
                raw_points = []
            normalized_points = []
            seen_points = set()
            for raw_point in raw_points[:12]:
                point_id = raw_point.get("id") if isinstance(raw_point, dict) else None
                point = points_by_id.get(point_id)
                if point is not None and point_id not in seen_points:
                    normalized_points.append(dict(point))
                    seen_points.add(point_id)
            if tracker.get("mapPoints") != normalized_points:
                tracker["mapPoints"] = normalized_points
                changed = True
        memory = state.get("memory")
        if not isinstance(memory, dict):
            state["memory"] = new_campaign_memory()
            changed = True
        else:
            if not isinstance(memory.get("facts"), list):
                memory["facts"] = []
                changed = True
            for key in ("turns", "lastProgressTurn"):
                if not isinstance(memory.get(key), int):
                    memory[key] = 0
                    changed = True
            if not isinstance(memory.get("recap"), str):
                memory["recap"] = ""
                changed = True
        lifecycle = state.get("lifecycle")
        if not isinstance(lifecycle, dict):
            state["lifecycle"] = new_campaign_lifecycle()
            changed = True
        else:
            if lifecycle.get("status") not in ("active", "completed"):
                lifecycle["status"] = "active"
                changed = True
            if lifecycle.get("phase") not in CAMPAIGN_PHASES:
                lifecycle["phase"] = "hook"
                changed = True
        if not isinstance(state.get("events"), list):
            state["events"] = []
            changed = True
        if not isinstance(state.get("scene"), dict):
            state["scene"] = {"title": "Сцена", "location": "", "description": ""}
            changed = True
        if "archivedEvents" in state:
            archived = state.get("archivedEvents")
            if not isinstance(archived, int) or archived < 0:
                state["archivedEvents"] = 0
                changed = True
        return changed

    def _save(self, state: dict) -> None:
        self._trim_events(state)
        payload = self._encode_state(state)
        self._write_active(payload)
        campaign_id = state.get("id") if isinstance(state.get("id"), str) else ""
        if campaign_id:
            timestamp = now_iso()
            request_id = state.get("createRequestId")
            version = state.get("schemaVersion") if isinstance(state.get("schemaVersion"), int) else 1
            self._db.execute(
                "INSERT INTO campaigns(id, payload, created_at, updated_at, create_request_id, schema_version) "
                "VALUES(?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at, "
                "create_request_id = excluded.create_request_id, schema_version = excluded.schema_version",
                (
                    campaign_id, payload, str(state.get("createdAt") or timestamp), timestamp,
                    request_id.strip() if isinstance(request_id, str) and request_id.strip() else None,
                    version,
                ),
            )
        self._db.commit()

    def list_campaigns(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, payload, created_at, updated_at FROM campaigns ORDER BY updated_at DESC"
            ).fetchall()
            active = self._db.execute("SELECT payload FROM session WHERE singleton = 1").fetchone()
            active_id = None
            if active:
                try:
                    active_id = json.loads(active[0]).get("id")
                except json.JSONDecodeError:
                    active_id = None
            result = []
            for campaign_id, payload, created_at, updated_at in rows:
                try:
                    state = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(state, dict):
                    self._normalize_state(state)
                lifecycle = state.get("lifecycle") if isinstance(state.get("lifecycle"), dict) else {}
                template = CAMPAIGN_CATALOG.get(str(state.get("scenario", ""))) or {}
                character = state.get("character") if isinstance(state.get("character"), dict) else {}
                result.append({
                    "id": campaign_id,
                    "campaignName": state.get("campaignName", ""),
                    "scenario": state.get("scenario", ""),
                    "templateTitle": template.get("title", ""),
                    "createdAt": created_at,
                    "updatedAt": updated_at,
                    "phase": lifecycle.get("phase", "hook"),
                    "status": lifecycle.get("status", "active"),
                    "endingSummary": lifecycle.get("endingSummary", "") if lifecycle.get("status") == "completed" else "",
                    "hasCharacter": bool(character),
                    "characterName": character.get("name", "") if character else "",
                    "eventCount": len(state.get("events", [])) if isinstance(state.get("events"), list) else 0,
                    "active": campaign_id == active_id,
                })
            return result

    def activate_campaign(self, campaign_id: str) -> dict:
        campaign_id = self._clean_text(campaign_id, "ID кампании", 64)
        with self._lock:
            row = self._db.execute("SELECT payload FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
            if not row:
                raise KeyError("Кампания не найдена")
            self._write_active(row[0])
            self._db.commit()
            return json.loads(row[0])

    def find_campaign_by_request_id(self, request_id: str) -> dict | None:
        request_id = self._clean_text(request_id, "ID запроса", 80, required=False)
        if not request_id:
            return None
        with self._lock:
            rows = self._db.execute(
                "SELECT payload FROM campaigns WHERE create_request_id = ? ORDER BY updated_at DESC LIMIT 2",
                (request_id,),
            ).fetchall()
            for (payload,) in rows:
                try:
                    state = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if state.get("createRequestId") == request_id:
                    return state
            return None

    def delete_campaign(self, campaign_id: str) -> None:
        campaign_id = self._clean_text(campaign_id, "ID кампании", 64)
        with self._lock:
            row = self._db.execute("SELECT payload FROM session WHERE singleton = 1").fetchone()
            active_id = None
            if row:
                try:
                    active_id = json.loads(row[0]).get("id")
                except json.JSONDecodeError:
                    active_id = None
            self._db.execute("DELETE FROM campaigns WHERE id = ?", (campaign_id,))
            if active_id == campaign_id:
                self._db.execute("DELETE FROM session WHERE singleton = 1")
            self._db.commit()

    @staticmethod
    def _event(kind: str, actor: str, **fields) -> dict:
        return {"id": uuid.uuid4().hex[:12], "at": now_iso(), "kind": kind, "actor": actor, **fields}

    @staticmethod
    def _clean_text(value, label: str, limit: int, required: bool = True) -> str:
        text = str(value or "").strip()
        if required and not text:
            raise ValueError(f"Поле «{label}» не должно быть пустым")
        if len(text) > limit:
            raise ValueError(f"Поле «{label}» слишком длинное (максимум {limit} символов)")
        return text

    @staticmethod
    def _bounded_int(value, label: str, minimum: int, maximum: int) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{label}: нужно целое число") from None
        if not minimum <= number <= maximum:
            raise ValueError(f"{label}: допустимо от {minimum} до {maximum}")
        return number

    def _normalize_character_sheet(self, value: dict | None, base: dict | None = None) -> dict:
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise ValueError("Дополнительный лист персонажа должен быть объектом")
        base = base if isinstance(base, dict) else {}

        def merged_object(key: str, defaults: dict) -> dict:
            previous = base.get(key) if isinstance(base.get(key), dict) else {}
            incoming = value.get(key) if isinstance(value.get(key), dict) else {}
            if key in value and not isinstance(value[key], dict):
                raise ValueError(f"Раздел «{key}» должен быть объектом")
            return {**defaults, **previous, **incoming}

        def text(source: dict, key: str, label: str, limit: int, required: bool = False) -> str:
            return self._clean_text(source.get(key, ""), label, limit, required=required)

        def number(source: dict, key: str, label: str, minimum: int, maximum: int, default: int = 0) -> int:
            return self._bounded_int(source.get(key, default), label, minimum, maximum)

        def string_rows(key: str, label: str, maximum: int = 20) -> list[str]:
            rows = value.get(key, base.get(key, []))
            if not isinstance(rows, list) or len(rows) > maximum:
                raise ValueError(f"{label}: ожидается список не более {maximum} строк")
            result = []
            for row in rows:
                if not isinstance(row, str):
                    raise ValueError(f"{label}: каждая запись должна быть текстом")
                cleaned = row.strip()
                if cleaned:
                    if len(cleaned) > 180:
                        raise ValueError(f"{label}: запись слишком длинная (максимум 180 символов)")
                    result.append(cleaned)
            return result

        def object_rows(key: str, label: str, maximum: int) -> list[dict]:
            rows = value.get(key, base.get(key, []))
            if not isinstance(rows, list) or len(rows) > maximum:
                raise ValueError(f"{label}: ожидается список не более {maximum} записей")
            return rows

        identity = merged_object("identity", {"alias": "", "age": None})
        age = identity.get("age")
        if age in (None, ""):
            age = None
        else:
            age = self._bounded_int(age, "Возраст", 1, 120)

        ability = merged_object("roleAbility", {"name": "", "rank": 0, "notes": ""})
        role_ability = {
            "name": text(ability, "name", "Название ролевой способности", 80),
            "rank": number(ability, "rank", "Ранг ролевой способности", 0, 10),
            "notes": text(ability, "notes", "Заметки ролевой способности", 500),
        }
        housing = merged_object("housing", {"type": "", "lifestyle": "", "monthlyCost": 0})
        normalized_housing = {
            "type": text(housing, "type", "Жильё", 120),
            "lifestyle": text(housing, "lifestyle", "Образ жизни", 120),
            "monthlyCost": number(housing, "monthlyCost", "Ежемесячная стоимость", 0, 999999),
        }

        lifepath_defaults = {
            "culture": "", "personality": "", "clothing": "", "value": "",
            "person": "", "possession": "", "family": "", "childhood": "",
            "crisis": "", "goals": "", "friends": "", "romance": "", "enemies": "",
        }
        lifepath_input = merged_object("lifepath", lifepath_defaults)
        lifepath = {key: text(lifepath_input, key, f"Жизненный путь: {key}", 500) for key in lifepath_defaults}

        weapons = []
        for row in object_rows("weapons", "Оружие", 20):
            if not isinstance(row, dict):
                raise ValueError("Оружие: каждая запись должна быть объектом")
            weapon = {
                "name": text(row, "name", "Название оружия", 80, required=True),
                "type": text(row, "type", "Тип оружия", 60),
                "skill": text(row, "skill", "Навык оружия", 80),
                "damage": text(row, "damage", "Урон оружия", 40),
                "ammo": number(row, "ammo", "Патроны", 0, 9999),
                "capacity": number(row, "capacity", "Ёмкость магазина", 0, 9999),
                "rof": number(row, "rof", "Скорострельность", 1, 10, 1),
                "hands": number(row, "hands", "Количество рук", 1, 2, 1),
                "concealment": text(row, "concealment", "Скрытность оружия", 40),
                "range": text(row, "range", "Дальность оружия", 80),
                "notes": text(row, "notes", "Заметки об оружии", 300),
            }
            source = text(row, "source", "Источник оружия", 24)
            native_key = text(row, "nativeKey", "Связь оружия с нативным листом", 120)
            native_ammo_key = text(row, "nativeAmmoKey", "Тип боеприпасов нативного оружия", 120)
            if source and source != "kuznitsa":
                raise ValueError("Неизвестный источник оружия")
            if bool(source) != bool(native_key) or native_ammo_key and not source:
                raise ValueError("Связь с нативным листом должна содержать источник и ключ оружия")
            if source:
                weapon["source"] = source
                weapon["nativeKey"] = native_key
                if native_ammo_key:
                    weapon["nativeAmmoKey"] = native_ammo_key
            weapons.append(weapon)

        gear_items = []
        for row in object_rows("gearItems", "Снаряжение", 60):
            if not isinstance(row, dict):
                raise ValueError("Снаряжение: каждая запись должна быть объектом")
            gear_items.append({
                "name": text(row, "name", "Предмет снаряжения", 100, required=True),
                "quantity": number(row, "quantity", "Количество предметов", 1, 9999, 1),
                "notes": text(row, "notes", "Заметки о предмете", 300),
            })

        cyberware_items = []
        for row in object_rows("cyberwareItems", "Киберимпланты", 40):
            if not isinstance(row, dict):
                raise ValueError("Киберимпланты: каждая запись должна быть объектом")
            cyberware_items.append({
                "name": text(row, "name", "Название киберимпланта", 100, required=True),
                "slot": text(row, "slot", "Слот киберимпланта", 80),
                "category": text(row, "category", "Категория киберимпланта", 80),
                "humanityCost": text(row, "humanityCost", "Потеря человечности", 40),
                "notes": text(row, "notes", "Заметки о киберимпланте", 300),
            })

        return {
            "identity": {"alias": text(identity, "alias", "Псевдоним", 48), "age": age},
            "roleAbility": role_ability,
            "improvementPoints": number({**base, **value}, "improvementPoints", "Очки улучшения", 0, 999999),
            "reputation": number({**base, **value}, "reputation", "Репутация", 0, 9999),
            "eddies": number({**base, **value}, "eddies", "Эдди", 0, 99999999),
            "housing": normalized_housing,
            "deathSaveAttempts": number({**base, **value}, "deathSaveAttempts", "Попытки спасброска от смерти", 0, 10),
            "criticalInjuries": string_rows("criticalInjuries", "Критические травмы"),
            "addictions": string_rows("addictions", "Зависимости"),
            "weapons": weapons,
            "gearItems": gear_items,
            "cyberwareItems": cyberware_items,
            "lifepath": lifepath,
        }

    def save_npc_template(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Шаблон NPC должен быть объектом")
        name = self._clean_text(payload.get("name"), "Название шаблона NPC", 48)
        template = {
            "id": uuid.uuid4().hex[:12],
            "name": name,
            "ref": self._bounded_int(payload.get("ref"), "РЕФ NPC", 0, 20),
            "maxHp": self._bounded_int(payload.get("maxHp", 20), "Максимум ПЗ NPC", 1, 200),
            "bodySp": self._bounded_int(payload.get("bodySp", 0), "ОС тела NPC", 0, 30),
            "headSp": self._bounded_int(payload.get("headSp", 0), "ОС головы NPC", 0, 30),
            "notes": self._clean_text(payload.get("notes", ""), "Заметки NPC", 500, required=False),
        }
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            library = state.get("combatLibrary")
            if not isinstance(library, dict):
                library = {"npcTemplates": [], "encounters": []}
            templates = library.get("npcTemplates")
            if not isinstance(templates, list):
                templates = []
            if len(templates) >= 100:
                raise ValueError("В библиотеке может быть не более 100 шаблонов NPC")
            if any(isinstance(item, dict) and item.get("name", "").casefold() == name.casefold() for item in templates):
                raise ValueError("Шаблон NPC с таким именем уже существует")
            library["npcTemplates"] = [*templates, template]
            library.setdefault("encounters", [])
            state["combatLibrary"] = library
            self._save(state)
            return json.loads(json.dumps(template, ensure_ascii=False))

    def save_encounter_preset(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Пресет встречи должен быть объектом")
        name = self._clean_text(payload.get("name"), "Название встречи", 60)
        rows = payload.get("npcs")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
            raise ValueError("В пресете встречи должно быть от 1 до 20 NPC")
        npcs = []
        names = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("NPC в пресете встречи должен быть объектом")
            npc_name = self._clean_text(row.get("name"), "Имя NPC", 48)
            if npc_name.casefold() in names:
                raise ValueError("Имена NPC в пресете должны различаться")
            names.add(npc_name.casefold())
            npcs.append({
                "name": npc_name,
                "ref": self._bounded_int(row.get("ref"), f"РЕФ NPC «{npc_name}»", 0, 20),
                "maxHp": self._bounded_int(row.get("maxHp", 20), f"Максимум ПЗ NPC «{npc_name}»", 1, 200),
                "bodySp": self._bounded_int(row.get("bodySp", 0), f"ОС тела NPC «{npc_name}»", 0, 30),
                "headSp": self._bounded_int(row.get("headSp", 0), f"ОС головы NPC «{npc_name}»", 0, 30),
                "notes": self._clean_text(row.get("notes", ""), f"Заметки NPC «{npc_name}»", 500, required=False),
            })
        preset = {"id": uuid.uuid4().hex[:12], "name": name, "npcs": npcs}
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            library = state.get("combatLibrary")
            if not isinstance(library, dict):
                library = {"npcTemplates": [], "encounters": []}
            encounters = library.get("encounters")
            if not isinstance(encounters, list):
                encounters = []
            if len(encounters) >= 50:
                raise ValueError("В библиотеке может быть не более 50 пресетов встреч")
            if any(isinstance(item, dict) and item.get("name", "").casefold() == name.casefold() for item in encounters):
                raise ValueError("Пресет встречи с таким именем уже существует")
            library["encounters"] = [*encounters, preset]
            library.setdefault("npcTemplates", [])
            state["combatLibrary"] = library
            self._save(state)
            return json.loads(json.dumps(preset, ensure_ascii=False))

    def get_state(self) -> dict | None:
        with self._lock:
            state = self._load()
            if state is None:
                return None
            self._normalize_state(state)
            return json.loads(json.dumps(state, ensure_ascii=False))

    def campaign_backup(self) -> dict:
        state = self.get_state()
        if state is None:
            raise KeyError("Кампания не найдена")
        return {"format": "night-city-campaign", "version": 1, "exportedAt": now_iso(), "session": state}

    def restore_campaign_backup(self, backup: dict) -> dict:
        if not isinstance(backup, dict) or backup.get("format") != "night-city-campaign":
            raise ValueError("Формат резервной копии кампании не распознан")
        if type(backup.get("version")) is not int or backup["version"] != 1:
            raise ValueError("Версия резервной копии кампании не поддерживается")
        state = backup.get("session")
        if not isinstance(state, dict):
            raise ValueError("В резервной копии нет объекта кампании")
        required_text = {
            "id": (64, "ID кампании"),
            "campaignName": (80, "Название кампании"),
            "epoch": (16, "Эпоха кампании"),
            "playerName": (40, "Имя игрока"),
            "createdAt": (64, "Дата создания кампании"),
        }
        for key, (limit, label) in required_text.items():
            value = state.get(key)
            if not isinstance(value, str):
                raise ValueError(f"Поле «{label}» должно быть текстом")
            self._clean_text(value, label, limit)
        if state.get("scenario") not in CAMPAIGN_CATALOG:
            raise ValueError("Сценарий резервной копии не поддерживается")
        if not isinstance(state.get("scene"), dict):
            raise ValueError("Сцена кампании должна быть объектом")
        if state.get("character") is not None and not isinstance(state.get("character"), dict):
            raise ValueError("Лист персонажа в резервной копии должен быть объектом")
        events = state.get("events")
        if not isinstance(events, list) or len(events) > MAX_RESTORE_EVENTS or any(not isinstance(event, dict) for event in events):
            raise ValueError("Журнал кампании должен быть списком событий")
        archived = state.get("archivedEvents", 0)
        if not isinstance(archived, int) or isinstance(archived, bool) or not 0 <= archived <= MAX_RESTORE_ARCHIVED_EVENTS:
            raise ValueError("Счётчик архивных событий кампании имеет неверный формат")
        if "tracker" in state and not isinstance(state["tracker"], dict):
            raise ValueError("Трекер кампании должен быть объектом")
        if "combatLibrary" in state:
            library = state["combatLibrary"]
            if not isinstance(library, dict) or any(
                key in library and not isinstance(library[key], list)
                for key in ("npcTemplates", "encounters")
            ):
                raise ValueError("Библиотека боевых шаблонов имеет неверный формат")
        if "lifecycle" in state:
            lifecycle = state["lifecycle"]
            if (not isinstance(lifecycle, dict)
                    or lifecycle.get("status", "active") not in ("active", "completed")
                    or lifecycle.get("phase", "hook") not in CAMPAIGN_PHASES
                    or not isinstance(lifecycle.get("endingSummary", ""), str)
                    or len(lifecycle.get("endingSummary", "")) > 1200):
                raise ValueError("Состояние завершения кампании имеет неверный формат")
            if lifecycle.get("status", "active") == "completed":
                completed_at = lifecycle.get("completedAt")
                ending = lifecycle.get("endingSummary", "").strip()
                if (lifecycle.get("phase") != "resolution"
                        or not isinstance(completed_at, str) or not completed_at.strip()
                        or not ending):
                    raise ValueError("Состояние завершения кампании должно содержать дату, фазу развязки и итог")
        restored = json.loads(json.dumps(state, ensure_ascii=False, allow_nan=False))
        self._normalize_state(restored)
        self._trim_events(restored)
        with self._lock:
            self._save(restored)
            return json.loads(json.dumps(restored, ensure_ascii=False))

    def normalize_session_create(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Данные новой кампании должны быть объектом")
        scenario = str(payload.get("scenario") or "jacket").strip()
        campaign = CAMPAIGN_CATALOG.get(scenario)
        if not campaign:
            raise ValueError("Неизвестная кампания: выбери одну из доступных в каталоге")
        campaign_name = self._clean_text(
            payload.get("campaignName") or campaign.get("title", "Куртка"), "Название кампании", 80,
        )
        player_name = self._clean_text(payload.get("playerName", "Игрок"), "Имя игрока", 40)
        return {"campaignName": campaign_name, "playerName": player_name, "scenario": scenario}

    def create_session(self, campaign_name: str, player_name: str, scenario: str = "jacket", request_id: str = "", request_payload: dict | None = None) -> dict:
        campaign = CAMPAIGN_CATALOG.get(scenario)
        if not campaign:
            raise ValueError("Неизвестная кампания: выбери одну из доступных в каталоге")
        name = self._clean_text(campaign_name or campaign.get("title", "Куртка"), "Название кампании", 80)
        player = self._clean_text(player_name, "Имя игрока", 40)
        request_id = self._clean_text(request_id, "ID запроса", 80, required=False)
        opening = campaign.get("opening") if isinstance(campaign.get("opening"), dict) else {}
        start = campaign.get("start") if isinstance(campaign.get("start"), dict) else {}
        tracker = new_tracker()
        if isinstance(start.get("objective"), str) and start["objective"].strip():
            tracker["objective"] = start["objective"].strip()
        tracker["clues"] = [
            clue.strip() for clue in start.get("clues", []) if isinstance(clue, str) and clue.strip()
        ][:12]
        tracker["contacts"] = [
            {"name": contact["name"].strip(), "detail": str(contact.get("detail", "")).strip()}
            for contact in start.get("contacts", [])
            if isinstance(contact, dict) and isinstance(contact.get("name"), str) and contact["name"].strip()
        ][:8]
        points = campaign_map_points(campaign)
        opening_text = " ".join(
            str(opening.get(key) or "") for key in ("title", "location")
        ).casefold()
        initial_point = next(
            (
                point for point in points
                if point["name"].casefold() in opening_text
                or opening_text in point["name"].casefold()
            ),
            points[0] if points else None,
        )
        tracker["mapPoints"] = [dict(initial_point)] if initial_point else []
        state = {
            "id": uuid.uuid4().hex[:12],
            "schemaVersion": CAMPAIGN_STATE_VERSION,
            "campaignName": name,
            "scenario": campaign["id"],
            "epoch": str(campaign.get("era", "2045")),
            "playerName": player,
            "createdAt": now_iso(),
            "scene": {
                "title": str(opening.get("title") or "Сцена").strip(),
                "location": str(opening.get("location") or "").strip(),
                "description": str(opening.get("description") or "").strip(),
            },
            "character": None,
            "tracker": tracker,
            "lifecycle": new_campaign_lifecycle(),
            "memory": new_campaign_memory(),
            "combatLibrary": {"npcTemplates": [], "encounters": []},
            "events": [self._event("system", "Система", text="Кампания началась. Ты играешь за своего персонажа; ИИ-мастер ведёт мир и NPC.")],
        }
        if request_id:
            state["createRequestId"] = request_id
            state["createRequestPayload"] = request_payload or {
                "campaignName": name, "playerName": player, "scenario": scenario,
            }
        with self._lock:
            self._save(state)
            return json.loads(json.dumps(state, ensure_ascii=False))

    def reset_session(self) -> None:
        with self._lock:
            row = self._db.execute("SELECT payload FROM session WHERE singleton = 1").fetchone()
            if row:
                try:
                    active_id = json.loads(row[0]).get("id")
                except json.JSONDecodeError:
                    active_id = None
                if isinstance(active_id, str) and active_id:
                    self._db.execute("DELETE FROM campaigns WHERE id = ?", (active_id,))
            self._db.execute("DELETE FROM session WHERE singleton = 1")
            self._db.commit()

    def set_character(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Лист персонажа должен быть объектом")
        name = self._clean_text(payload.get("name"), "Имя персонажа", 48)
        role = self._clean_text(payload.get("role"), "Роль", 24)
        if role not in ROLE_NAMES:
            raise ValueError("Неизвестная роль Cyberpunk RED")
        hp = self._bounded_int(payload.get("hp", 35), "ПЗ", 0, 200)
        max_hp = self._bounded_int(payload.get("maxHp", hp), "Максимум ПЗ", 1, 200)
        stats_input = payload.get("stats") or {}
        if not isinstance(stats_input, dict):
            raise ValueError("Характеристики должны быть объектом")
        stats = {key: self._bounded_int(stats_input.get(key, 5), key, 0, 20) for key in STAT_NAMES}
        skills_input = payload.get("skills") or {}
        if not isinstance(skills_input, dict):
            raise ValueError("Навыки должны быть объектом")
        skills = {item["name"]: 0 for item in SKILL_CATALOG}
        for raw_name, raw_rank in skills_input.items():
            definition = find_skill(raw_name) if isinstance(raw_name, str) else None
            if definition is None:
                raise ValueError(f"Неизвестный навык: {raw_name}")
            skill_name = definition["name"]
            skills[skill_name] = self._bounded_int(raw_rank, f"Навык «{skill_name}»", 0, 10)
        character = {
            "name": name,
            "role": role,
            "hp": hp,
            "maxHp": max_hp,
            "humanity": self._bounded_int(payload.get("humanity", 60), "Человечность", 0, 100),
            "luck": self._bounded_int(payload.get("luck", 6), "Удача", 0, 10),
            "stats": stats,
            "skills": skills,
            "armor": {"body": {"current": 0, "max": 0}, "head": {"current": 0, "max": 0}},
            "gear": self._clean_text(payload.get("gear", ""), "Снаряжение", 2000, required=False),
            "cyberware": self._clean_text(payload.get("cyberware", ""), "Киберимпланты", 2000, required=False),
            "biography": self._clean_text(payload.get("biography", ""), "Биография", 4000, required=False),
            "notes": self._clean_text(payload.get("notes", ""), "Заметки", 2000, required=False),
        }
        if "armor" in payload:
            armor_input = payload["armor"]
            if not isinstance(armor_input, dict):
                raise ValueError("Броня должна быть объектом")
            normalized_armor = {}
            for zone, label in (("body", "тела"), ("head", "головы")):
                zone_input = armor_input.get(zone, {})
                if not isinstance(zone_input, dict):
                    raise ValueError(f"Броня {label} должна быть объектом")
                maximum = self._bounded_int(zone_input.get("max", 0), f"Максимальная ОС брони {label}", 0, 30)
                current = self._bounded_int(zone_input.get("current", maximum), f"Текущая ОС брони {label}", 0, maximum)
                normalized_armor[zone] = {"current": current, "max": maximum}
            character["armor"] = normalized_armor
        red_native = None
        if "redNative" in payload:
            raw_native = payload["redNative"]
            if not isinstance(raw_native, dict) or raw_native.get("system") != "red" or type(raw_native.get("version")) is not int or raw_native["version"] != 1:
                raise ValueError("Нативный лист должен быть объектом Cyberpunk RED версии 1")
            try:
                encoded_native = json.dumps(raw_native, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            except (TypeError, ValueError):
                raise ValueError("Нативный лист содержит неподдерживаемые данные") from None
            if len(encoded_native) > 600_000:
                raise ValueError("Нативный лист Cyberpunk RED слишком большой")
            red_native = json.loads(encoded_native.decode("utf-8"))
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            previous = state.get("character")
            previous_sheet = previous.get("sheet") if isinstance(previous, dict) else None
            if red_native is not None:
                character["redNative"] = red_native
            elif isinstance(previous, dict) and isinstance(previous.get("redNative"), dict):
                character["redNative"] = previous["redNative"]
            if isinstance(previous, dict):
                if "maxHp" not in payload:
                    character["maxHp"] = self._bounded_int(previous.get("maxHp", hp), "Максимум ПЗ", 1, 200)
                if "biography" not in payload:
                    character["biography"] = self._clean_text(previous.get("biography", ""), "Биография", 4000, required=False)
            if character["hp"] > character["maxHp"]:
                raise ValueError("Текущие ПЗ не могут превышать максимум")
            sheet_input = payload.get("sheet", previous_sheet)
            character["sheet"] = self._normalize_character_sheet(sheet_input, previous_sheet)
            if isinstance(previous, dict) and "armor" not in payload and isinstance(previous.get("armor"), dict):
                character["armor"] = previous["armor"]
            state["character"] = character
            state["events"].append(self._event("system", "Система", text=f"Лист персонажа обновлён: {name} ({role})."))
            self._save(state)
            return character

    def set_armor(self, body_sp: int, head_sp: int) -> dict:
        body_max = self._bounded_int(body_sp, "ОС брони тела", 0, 30)
        head_max = self._bounded_int(head_sp, "ОС брони головы", 0, 30)
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            character = state.get("character")
            if not isinstance(character, dict):
                raise ValueError("Сначала создай лист персонажа")
            character["armor"] = {
                "body": {"current": body_max, "max": body_max},
                "head": {"current": head_max, "max": head_max},
            }
            state["events"].append(self._event("combat", "Система", text=f"Броня обновлена: тело ОС {body_max}, голова ОС {head_max}."))
            self._save(state)
            return json.loads(json.dumps(state, ensure_ascii=False))

    def apply_damage(self, amount: int, zone: str = "body", ignore_armor: bool = False) -> dict:
        damage = self._bounded_int(amount, "Урон", 1, 200)
        if zone not in ("body", "head"):
            raise ValueError("Зона урона должна быть body или head")
        if not isinstance(ignore_armor, bool):
            raise ValueError("Игнорирование брони должно быть логическим значением")
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            character = state.get("character")
            if not isinstance(character, dict):
                raise ValueError("Сначала создай лист персонажа")
            armor = character.setdefault("armor", {
                "body": {"current": 0, "max": 0},
                "head": {"current": 0, "max": 0},
            })
            armor_zone = armor.setdefault(zone, {"current": 0, "max": 0})
            hp_before = int(character.get("hp", 0))
            armor_before = 0 if ignore_armor else int(armor_zone.get("current", 0))
            absorbed = min(damage, armor_before)
            hp_damage = damage - absorbed
            hp_after = max(0, hp_before - hp_damage)
            armor_ablated = hp_damage > 0 and armor_before > 0 and not ignore_armor
            character["hp"] = hp_after
            if armor_ablated:
                armor_zone["current"] = max(0, armor_before - 1)
            details = f"Урон {damage} по зоне «{'тело' if zone == 'body' else 'голова'}»: броня поглотила {absorbed}, ПЗ {hp_before}→{hp_after}."
            if armor_ablated:
                details += f" ОС брони снижена: {armor_before}→{armor_zone['current']}."
            state["events"].append(self._event("combat", "Система", text=details))
            self._save(state)
            return {
                "damage": {
                    "incoming": damage,
                    "zone": zone,
                    "armorAbsorbed": absorbed,
                    "hpDamage": hp_damage,
                    "hpLost": hp_before - hp_after,
                    "armorAblated": armor_ablated,
                    "hpBefore": hp_before,
                    "hpAfter": hp_after,
                    "woundState": wound_state(hp_after, int(character.get("maxHp", hp_after))),
                },
                "session": json.loads(json.dumps(state, ensure_ascii=False)),
            }

    def apply_healing(self, amount: int) -> dict:
        healing = self._bounded_int(amount, "Лечение", 1, 200)
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            character = state.get("character")
            if not isinstance(character, dict):
                raise ValueError("Сначала создай лист персонажа")
            hp_before = int(character.get("hp", 0))
            max_hp = int(character.get("maxHp", hp_before))
            hp_after = min(max_hp, hp_before + healing)
            actual_healing = hp_after - hp_before
            character["hp"] = hp_after
            state["events"].append(self._event(
                "combat", "Система",
                text=f"Восстановлено ПЗ: {actual_healing} (запрошено {healing}); теперь {hp_after}/{max_hp}.",
            ))
            self._save(state)
            return {
                "healing": {
                    "requested": healing,
                    "healed": actual_healing,
                    "hpBefore": hp_before,
                    "hpAfter": hp_after,
                    "woundState": wound_state(hp_after, max_hp),
                },
                "session": json.loads(json.dumps(state, ensure_ascii=False)),
            }

    def start_combat(self, npcs: list[dict]) -> dict:
        if not isinstance(npcs, list):
            raise ValueError("Участники боя должны быть списком")
        if len(npcs) > 20:
            raise ValueError("В MVP можно добавить не более 20 NPC")
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            character = state.get("character")
            if not isinstance(character, dict):
                raise ValueError("Сначала создай лист персонажа")
            combatants = [{
                "id": uuid.uuid4().hex[:12],
                "name": character["name"],
                "ref": self._bounded_int(character.get("stats", {}).get("REF", 5), "РЕФ персонажа", 0, 20),
                "initiative": 0,
                "isPlayer": True,
            }]
            names = {character["name"].casefold()}
            for npc in npcs:
                if not isinstance(npc, dict):
                    raise ValueError("Участник боя должен быть объектом")
                name = self._clean_text(npc.get("name"), "Имя NPC", 48)
                if name.casefold() in names:
                    raise ValueError("Имена участников боя должны различаться")
                names.add(name.casefold())
                max_hp = self._bounded_int(npc.get("maxHp", npc.get("hp", 20)), f"Максимум ПЗ NPC «{name}»", 1, 200)
                hp = self._bounded_int(npc.get("hp", max_hp), f"ПЗ NPC «{name}»", 0, max_hp)
                body_sp = self._bounded_int(npc.get("bodySp", 0), f"ОС тела NPC «{name}»", 0, 30)
                head_sp = self._bounded_int(npc.get("headSp", 0), f"ОС головы NPC «{name}»", 0, 30)
                combatants.append({
                    "id": uuid.uuid4().hex[:12],
                    "name": name,
                    "ref": self._bounded_int(npc.get("ref"), f"РЕФ NPC «{name}»", 0, 20),
                    "initiative": 0,
                    "isPlayer": False,
                    "hp": hp,
                    "maxHp": max_hp,
                    "notes": self._clean_text(npc.get("notes", ""), f"Заметки NPC «{name}»", 500, required=False),
                    "armor": {
                        "body": {"current": body_sp, "max": body_sp},
                        "head": {"current": head_sp, "max": head_sp},
                    },
                })
            for combatant in combatants:
                combatant["initiative"] = combatant["ref"] + secrets.randbelow(10) + 1
            tie_break_used = False
            for _ in range(8):
                tied_scores = {}
                for combatant in combatants:
                    tied_scores.setdefault(combatant["initiative"], []).append(combatant)
                tied = [group for group in tied_scores.values() if len(group) > 1]
                if not tied:
                    break
                for group in tied:
                    for combatant in group:
                        combatant["initiative"] = combatant["ref"] + secrets.randbelow(10) + 1
            else:
                final_scores = {}
                for combatant in combatants:
                    final_scores.setdefault(combatant["initiative"], []).append(combatant)
                tie_break_used = any(len(group) > 1 for group in final_scores.values())
            combatants.sort(key=lambda item: (-item["initiative"], item["name"].casefold()))
            state["combat"] = {"active": True, "round": 1, "turnIndex": 0, "combatants": combatants}
            text = "Бой начался. Порядок инициативы установлен."
            if tie_break_used:
                text += " Неустранённое равенство после 8 перебросов разрешено по алфавиту."
            state["events"].append(self._event("combat", "Система", text=text))
            self._save(state)
            return json.loads(json.dumps(state, ensure_ascii=False))

    def advance_combat(self) -> dict:
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            combat = state.get("combat")
            if not isinstance(combat, dict) or not combat.get("active") or not combat.get("combatants"):
                raise ValueError("Сейчас нет активного боя")
            next_index = int(combat.get("turnIndex", 0)) + 1
            if next_index >= len(combat["combatants"]):
                combat["turnIndex"] = 0
                combat["round"] = int(combat.get("round", 1)) + 1
            else:
                combat["turnIndex"] = next_index
            current = combat["combatants"][combat["turnIndex"]]
            state["events"].append(self._event(
                "combat", "Система", text=f"Раунд {combat['round']}: ходит {current['name']}.",
            ))
            self._save(state)
            return json.loads(json.dumps(state, ensure_ascii=False))

    def action_for_request_id(self, request_id: str) -> tuple[dict, dict | None] | None:
        request_id = self._clean_text(request_id, "ID запроса", 80, required=False)
        if not request_id:
            return None
        with self._lock:
            state = self._load()
            if state is None:
                return None
            action = next((event for event in state["events"] if event.get("kind") == "action" and event.get("requestId") == request_id), None)
            if action is None:
                return None
            reply = next((event for event in state["events"] if event.get("kind") == "gm" and event.get("replyTo") == action.get("id")), None)
            return json.loads(json.dumps(action, ensure_ascii=False)), (json.loads(json.dumps(reply, ensure_ascii=False)) if reply else None)

    def clean_request_id(self, payload: dict) -> str:
        return self._clean_text(payload.get("requestId", ""), "ID запроса", 80, required=False)

    def normalize_attack_request(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Данные атаки должны быть объектом")
        zone = str(payload.get("zone", "body")).strip().lower()
        if zone not in ("body", "head"):
            raise ValueError("Зона попадания должна быть body или head")
        return {
            "weaponIndex": self._bounded_int(payload.get("weaponIndex"), "Оружие", 0, 19),
            "target": self._bounded_int(payload.get("target"), "СЛ", 0, 40),
            "attackCount": self._bounded_int(payload.get("attackCount", 1), "Количество атак", 1, 2),
            "zone": zone,
            "targetName": self._clean_text(payload.get("targetName", ""), "Цель", 80, required=False),
            "targetCombatantId": self._clean_text(payload.get("targetCombatantId", ""), "Идентификатор цели", 32, required=False),
        }

    def normalize_roll_request(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Данные броска должны быть объектом")
        label = self._clean_text(payload.get("label"), "Проверка", 80)
        stat = self._bounded_int(payload.get("stat"), "Характеристика", 0, 20)
        skill = self._bounded_int(payload.get("skill"), "Навык", 0, 20)
        target = self._bounded_int(payload.get("target"), "СЛ", 0, 40)
        stat_name = str(payload.get("statName", "")).strip()
        if stat_name and stat_name not in STAT_NAMES:
            raise ValueError("Неизвестная характеристика для проверки")
        return {"label": label, "stat": stat, "statName": stat_name, "skill": skill, "target": target}

    def roll_for_request_id(self, request_id: str) -> dict | None:
        request_id = self._clean_text(request_id, "ID запроса", 80, required=False)
        if not request_id:
            return None
        with self._lock:
            state = self._load()
            if state is None:
                return None
            event = next((event for event in state["events"] if event.get("kind") == "roll" and event.get("requestId") == request_id), None)
            return json.loads(json.dumps(event, ensure_ascii=False)) if event else None

    def submit_action(self, text: str, request_id: str = "") -> dict:
        action = self._clean_text(text, "Действие", 1500)
        request_id = self._clean_text(request_id, "ID запроса", 80, required=False)
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            if state["character"] is None:
                raise ValueError("Сначала создай лист персонажа")
            lifecycle = state.get("lifecycle") or new_campaign_lifecycle()
            if lifecycle.get("status") == "completed":
                raise ValueError("Кампания завершена; создай новую кампанию для продолжения")
            if self.pending_roll_request() is not None:
                raise PendingGMReplyError("ИИ-мастер ждёт бросок; передай результат проверки, прежде чем описывать новое действие.")
            if self.pending_action_id() is not None:
                raise PendingGMReplyError("ИИ-мастер ещё не ответил на предыдущий ход; используй «Повторить последний ход».")
            event = self._event("action", state["playerName"], text=action, **({"requestId": request_id} if request_id else {}))
            state["events"].append(event)
            memory = state.get("memory") if isinstance(state.get("memory"), dict) else None
            if memory is None:
                memory = new_campaign_memory()
                state["memory"] = memory
            memory["turns"] = int(memory.get("turns") or 0) + 1
            self._save(state)
            return event

    def add_gm_reply(self, text: str, reply_to: str | None = None) -> dict:
        answer = self._clean_text(text, "Ответ ИИ-мастера", 8000)
        answer, roll_request = parse_roll_directive(answer)
        answer, state_proposal = parse_campaign_update(answer)
        answer, remembered = parse_remember_directives(answer)
        if not answer:
            raise ValueError("Ответ ИИ-мастера не может состоять только из служебной команды")
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            fields = {"text": answer, "replyTo": reply_to}
            if roll_request:
                fields["rollRequest"] = roll_request
            if state_proposal:
                fields["stateProposal"] = state_proposal
                fields["stateProposalStatus"] = "pending"
            if remembered:
                memory = state.get("memory") if isinstance(state.get("memory"), dict) else None
                if memory is None:
                    memory = new_campaign_memory()
                    state["memory"] = memory
                facts = memory.get("facts") if isinstance(memory.get("facts"), list) else []
                known = {str(fact).casefold() for fact in facts}
                added = []
                for fact in remembered:
                    key = fact.casefold()
                    if key in known:
                        continue
                    facts.append(fact)
                    known.add(key)
                    added.append(fact)
                if len(facts) > GM_MEMORY_FACT_LIMIT:
                    del facts[:len(facts) - GM_MEMORY_FACT_LIMIT]
                memory["facts"] = facts
                if added:
                    fields["remembered"] = added
            event = self._event("gm", "ИИ-мастер", **fields)
            state["events"].append(event)
            self._save(state)
            return event

    @staticmethod
    def _apply_tracker_map_points(state: dict, tracker: dict, proposal: dict) -> None:
        scenario = state.get("scenario")
        campaign = CAMPAIGN_CATALOG.get(scenario, {}) if isinstance(scenario, str) else {}
        points_by_id = {point["id"]: point for point in campaign_map_points(campaign)}
        current = tracker.get("mapPoints") if isinstance(tracker.get("mapPoints"), list) else []
        normalized = []
        seen = set()
        for raw_point in current[:12]:
            point_id = raw_point.get("id") if isinstance(raw_point, dict) else None
            point = points_by_id.get(point_id)
            if point is not None and point_id not in seen:
                normalized.append(dict(point))
                seen.add(point_id)
        for point_id in proposal.get("addPlaces", []):
            point = points_by_id.get(point_id)
            if point is not None and point_id not in seen:
                normalized.append(dict(point))
                seen.add(point_id)
        tracker["mapPoints"] = normalized[:12]

    def update_tracker(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Изменения трекера должны быть объектом")
        marker = f"[[STATE_UPDATE]]{json.dumps(payload, ensure_ascii=False)}[[/STATE_UPDATE]]"
        _, proposal = parse_campaign_update(marker)
        if not proposal:
            raise ValueError("Укажи цель, зацепку или контакт для трекера")
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            tracker = state.get("tracker")
            if not isinstance(tracker, dict):
                tracker = new_tracker()
                state["tracker"] = tracker
            tracker.setdefault("objective", "Найти памятную куртку")
            if not isinstance(tracker.get("clues"), list):
                tracker["clues"] = []
            if not isinstance(tracker.get("contacts"), list):
                tracker["contacts"] = []
            if not isinstance(tracker.get("mapPoints"), list):
                tracker["mapPoints"] = []
            if proposal.get("objective"):
                tracker["objective"] = proposal["objective"]
            existing_clues = {str(item).casefold() for item in tracker["clues"]}
            for clue in proposal.get("addClues", []):
                if clue.casefold() not in existing_clues:
                    tracker["clues"].append(clue)
                    existing_clues.add(clue.casefold())
            existing_contacts = {str(item.get("name", "")).casefold(): item for item in tracker["contacts"] if isinstance(item, dict)}
            for contact in proposal.get("addContacts", []):
                key = contact["name"].casefold()
                if key in existing_contacts:
                    if contact.get("detail"):
                        existing_contacts[key]["detail"] = contact["detail"]
                else:
                    tracker["contacts"].append(contact)
                    existing_contacts[key] = contact
            self._apply_tracker_map_points(state, tracker, proposal)
            state["events"].append(self._event("system", "Система", text="Трекер обновлён игроком."))
            self._save(state)
            return json.loads(json.dumps(state, ensure_ascii=False))

    def resolve_campaign_update(self, proposal_id: str, accept: bool) -> dict:
        proposal_id = self._clean_text(proposal_id, "ID предложения", 40)
        if not isinstance(accept, bool):
            raise ValueError("Решение должно быть подтверждением или отклонением")
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            event = next((item for item in state["events"] if item.get("id") == proposal_id), None)
            if not event or not isinstance(event.get("stateProposal"), dict):
                raise KeyError("Предложение не найдено")
            if event.get("stateProposalStatus") != "pending":
                raise ValueError("Это предложение уже обработано")
            proposal = event["stateProposal"]
            if accept:
                lifecycle = state.get("lifecycle") or new_campaign_lifecycle()
                if lifecycle.get("status") == "completed":
                    raise ValueError("Кампания уже завершена")
                tracker = state.get("tracker")
                if not isinstance(tracker, dict):
                    tracker = new_tracker()
                    state["tracker"] = tracker
                tracker.setdefault("objective", "Найти памятную куртку")
                if not isinstance(tracker.get("clues"), list):
                    tracker["clues"] = []
                if not isinstance(tracker.get("contacts"), list):
                    tracker["contacts"] = []
                if not isinstance(tracker.get("mapPoints"), list):
                    tracker["mapPoints"] = []
                if proposal.get("objective"):
                    tracker["objective"] = proposal["objective"]
                existing_clues = {str(item).casefold() for item in tracker["clues"]}
                for clue in proposal.get("addClues", []):
                    if clue.casefold() not in existing_clues:
                        tracker["clues"].append(clue)
                        existing_clues.add(clue.casefold())
                existing_contacts = {str(item.get("name", "")).casefold(): item for item in tracker["contacts"] if isinstance(item, dict)}
                for contact in proposal.get("addContacts", []):
                    key = contact["name"].casefold()
                    if key in existing_contacts:
                        if contact.get("detail"):
                            existing_contacts[key]["detail"] = contact["detail"]
                    else:
                        tracker["contacts"].append(contact)
                        existing_contacts[key] = contact
                self._apply_tracker_map_points(state, tracker, proposal)
                proposed_phase = proposal.get("phase")
                if proposed_phase:
                    current_phase = lifecycle.get("phase", "hook")
                    if CAMPAIGN_PHASE_ORDER.index(proposed_phase) < CAMPAIGN_PHASE_ORDER.index(current_phase):
                        raise ValueError("Фаза кампании не может вернуться назад")
                    lifecycle["phase"] = proposed_phase
                ending = proposal.get("ending")
                if ending:
                    if lifecycle.get("phase") != "resolution":
                        raise ValueError("Завершить кампанию можно только на фазе развязки")
                    lifecycle.update({"status": "completed", "completedAt": now_iso(), "endingSummary": ending})
                state["lifecycle"] = lifecycle
                event["stateProposalStatus"] = "accepted"
                memory = state.get("memory") if isinstance(state.get("memory"), dict) else None
                if memory is None:
                    memory = new_campaign_memory()
                    state["memory"] = memory
                memory["lastProgressTurn"] = int(memory.get("turns") or 0)
                if ending:
                    memory["recap"] = ending[:600]
                note = "Кампания завершена и сохранена в журнале." if ending else "Предложение ИИ-мастера принято; трекер обновлён."
            else:
                event["stateProposalStatus"] = "rejected"
                note = "Предложение ИИ-мастера отклонено игроком."
            state["events"].append(self._event("system", "Система", text=note))
            self._save(state)
            return json.loads(json.dumps(state, ensure_ascii=False))

    def pending_roll_request(self) -> dict | None:
        with self._lock:
            state = self._load()
            if state is None:
                return None
            for event in reversed(state["events"]):
                if event.get("kind") in ("action", "roll"):
                    return None
                if event.get("kind") == "gm":
                    request = event.get("rollRequest")
                    return dict(request) if isinstance(request, dict) else None
            return None

    def pending_action_id(self) -> str | None:
        with self._lock:
            state = self._load()
            if state is None:
                return None
            answered = {event.get("replyTo") for event in state["events"] if event["kind"] == "gm"}
            for event in reversed(state["events"]):
                if event["kind"] == "action" and event["id"] not in answered:
                    return event["id"]
            return None

    @staticmethod
    def _apply_npc_damage(combatant: dict, incoming: int, zone: str) -> dict | None:
        if "hp" not in combatant or "maxHp" not in combatant:
            return None
        armor = combatant.setdefault("armor", {})
        armor_zone = armor.setdefault(zone, {"current": 0, "max": 0})
        hp_before = int(combatant["hp"])
        armor_before = max(0, int(armor_zone.get("current", 0)))
        absorbed = min(incoming, armor_before)
        hp_damage = max(0, incoming - absorbed)
        hp_after = max(0, hp_before - hp_damage)
        armor_ablated = hp_damage > 0 and armor_before > 0
        if armor_ablated:
            armor_zone["current"] = armor_before - 1
        combatant["hp"] = hp_after
        combatant["defeated"] = hp_after == 0
        return {
            "targetId": combatant["id"],
            "targetName": combatant["name"],
            "zone": zone,
            "incoming": incoming,
            "armorAbsorbed": absorbed,
            "hpDamage": hp_damage,
            "hpLost": hp_before - hp_after,
            "hpBefore": hp_before,
            "hpAfter": hp_after,
            "armorBefore": armor_before,
            "armorAfter": int(armor_zone.get("current", 0)),
            "armorAblated": armor_ablated,
            "defeated": hp_after == 0,
        }

    @staticmethod
    def _sync_native_weapon_ammo(character: dict, weapon: dict) -> None:
        if weapon.get("source") != "kuznitsa":
            return
        native = character.get("redNative")
        if not isinstance(native, dict):
            return
        native_key = str(weapon.get("nativeKey", ""))
        if native_key.startswith("custom:"):
            custom_id = native_key.split(":", 1)[1]
            custom = native.get("custom")
            if isinstance(custom, list):
                for item in custom:
                    if isinstance(item, dict) and item.get("kind") == "weapon" and str(item.get("id")) == custom_id:
                        item["ammo"] = weapon.get("ammo", 0)
                        return
            return

        base_key, separator, raw_slot = native_key.rpartition(":")
        if not separator or not base_key or not raw_slot.isdigit() or int(raw_slot) < 1:
            return
        ammo_state = native.get("ammo")
        if not isinstance(ammo_state, dict):
            ammo_state = {}
            native["ammo"] = ammo_state
        active = ammo_state.get("active")
        magazines = ammo_state.get("mags")
        if not isinstance(active, dict):
            active = {}
            ammo_state["active"] = active
        if not isinstance(magazines, dict):
            magazines = {}
            ammo_state["mags"] = magazines
        active[base_key] = int(raw_slot)

        qty = int(weapon.get("ammo", 0))
        if native_key not in magazines:
            ammo_key = str(weapon.get("nativeAmmoKey", ""))
            if ammo_key:
                magazines[native_key] = {"key": ammo_key, "qty": qty}
            elif qty == 0:
                magazines[native_key] = {"key": "", "qty": 0}
            return
        magazine = magazines[native_key]
        if not isinstance(magazine, dict):
            return
        magazine["qty"] = qty
        if isinstance(magazine.get("mixed"), list):
            magazine["mixed"] = magazine["mixed"][:qty]
            if magazine["mixed"]:
                magazine["key"] = magazine["mixed"][0]

    def attack_weapon(self, payload: dict) -> dict:
        attack = self.normalize_attack_request(payload)
        request_id = self.clean_request_id(payload)
        weapon_index = attack["weaponIndex"]
        target = attack["target"]
        attack_count = attack["attackCount"]
        zone = attack["zone"]
        target_name = attack["targetName"]
        target_id = attack["targetCombatantId"]
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            character = state.get("character")
            if not isinstance(character, dict):
                raise ValueError("Сначала создай лист персонажа")
            if (state.get("lifecycle") or {}).get("status") == "completed":
                raise ValueError("Кампания завершена; создай новую кампанию для продолжения")
            if self.pending_action_id() is not None:
                raise PendingGMReplyError("ИИ-мастер ещё не ответил на предыдущий ход; сначала дождись ответа или нажми повтор.")
            latest = state["events"][-1] if state.get("events") else {}
            if latest.get("kind") == "gm" and isinstance(latest.get("rollRequest"), dict):
                raise ValueError("Сначала ответь на проверку ИИ-мастера")
            sheet = character.get("sheet") if isinstance(character.get("sheet"), dict) else {}
            weapons = sheet.get("weapons") if isinstance(sheet.get("weapons"), list) else []
            if weapon_index >= len(weapons):
                raise ValueError("Оружие не найдено в листе")
            weapon = weapons[weapon_index]
            definition = find_skill(weapon.get("skill", ""))
            if definition is None:
                raise ValueError("Для оружия нужно указать навык из каталога")
            rof = self._bounded_int(weapon.get("rof", 1), "СКОР оружия", 1, 10)
            attack_limit = min(rof, 2)
            if attack_count > attack_limit:
                raise ValueError(f"За одно действие можно сделать не более {attack_limit} атак (СКОР {rof})")
            capacity = int(weapon.get("capacity", 0))
            ammo = int(weapon.get("ammo", 0))
            if capacity > 0 and ammo < attack_count:
                if ammo <= 0:
                    raise ValueError("Патронов не осталось")
                raise ValueError(f"Для {attack_count} атак не хватает патронов")
            combat = state.get("combat") if isinstance(state.get("combat"), dict) else {}
            combatants = combat.get("combatants") if combat.get("active") and isinstance(combat.get("combatants"), list) else []
            tracked_target = None
            if target_id:
                tracked_target = next((item for item in combatants if item.get("id") == target_id and not item.get("isPlayer")), None)
                if tracked_target is None:
                    raise ValueError("NPC-цель не найдена в активном бою")
            elif target_name:
                tracked_target = next((item for item in combatants if not item.get("isPlayer") and str(item.get("name", "")).casefold() == target_name.casefold()), None)
            stat_name = definition["stat"]
            stat = int((character.get("stats") or {}).get(stat_name, 5))
            skill = int((character.get("skills") or {}).get(definition["name"], 0))
            if capacity > 0:
                weapon["ammo"] = ammo - attack_count
                self._sync_native_weapon_ammo(character, weapon)

            attack_results = []
            roll_events = []
            damage_error = None
            for number in range(1, attack_count + 1):
                first_die = secrets.randbelow(10) + 1
                extra_die = secrets.randbelow(10) + 1 if first_die in (1, 10) else None
                check = resolve_check(first_die, extra_die, stat, skill, target)
                label = f"Атака {number}/{attack_count}: {weapon['name']} · {definition['name']}"
                outcome = "успех" if check["success"] else "неудача"
                roll_event = self._event(
                    "roll", state["playerName"], label=label, statName=stat_name or None,
                    **check,
                    attackNumber=number,
                    attackCount=attack_count,
                    text=f"{label}: {check['total']} против СЛ {target} — {outcome}.",
                )
                roll_events.append(roll_event)
                damage_roll = None
                npc_damage = None
                if check["success"] and tracked_target is not None:
                    try:
                        damage_roll = roll_weapon_damage(weapon.get("damage", ""))
                    except ValueError as error:
                        damage_error = str(error)
                    else:
                        npc_damage = self._apply_npc_damage(tracked_target, damage_roll["total"], zone)
                attack_results.append({
                    "attackNumber": number,
                    "roll": roll_event,
                    "damageRoll": damage_roll,
                    "npcDamage": npc_damage,
                })

            state["events"].extend(roll_events)
            shot_lines = []
            for item in attack_results:
                check = item["roll"]
                line = f"{item['attackNumber']}) {'попадание' if check['success'] else 'промах'}: {check['total']} против СЛ {target}"
                if item["damageRoll"]:
                    damage_roll = item["damageRoll"]
                    line += f"; урон {damage_roll['formula']} [{', '.join(map(str, damage_roll['dice']))}]"
                    if damage_roll["modifier"]:
                        line += f" {'+' if damage_roll['modifier'] > 0 else '−'} {abs(damage_roll['modifier'])}"
                    line += f" = {damage_roll['total']}"
                npc_damage = item["npcDamage"]
                if npc_damage:
                    line += (
                        f" по цели «{npc_damage['targetName']}» ({'тело' if zone == 'body' else 'голова'}): ПЗ {npc_damage['hpBefore']}→{npc_damage['hpAfter']}, "
                        f"ОС {npc_damage['armorBefore']}→{npc_damage['armorAfter']}"
                    )
                shot_lines.append(line)
            action_text = (
                f"Атака {character['name']} оружием «{weapon['name']}» по цели «{target_name or (tracked_target['name'] if tracked_target else 'цель')}»; "
                f"СКОР {rof}, выполнено атак: {attack_count}. " + " | ".join(shot_lines)
            )
            if tracked_target is not None and damage_error:
                action_text += f" Автоматический урон не применён: {damage_error}."
            elif tracked_target is None:
                action_text += f" Урон по NPC не отслеживается; формула оружия: {weapon.get('damage') or 'не указана'}."
            elif "hp" not in tracked_target or "maxHp" not in tracked_target:
                action_text += " ПЗ и ОС цели не отслеживаются в этом старом боевом трекере; урон нужно внести вручную."
            if capacity > 0:
                action_text += f" В магазине осталось {weapon['ammo']} из {capacity} патронов."
            action_event = self._event(
                "action", state["playerName"], text=action_text,
                **({"requestId": request_id, "requestType": "combat_attack", "attackRequest": attack} if request_id else {}),
            )
            state["events"].append(action_event)
            self._save(state)
            return {
                "roll": roll_events[0],
                "rolls": roll_events,
                "attackResults": attack_results,
                "damageError": damage_error,
                "weapon": json.loads(json.dumps(weapon, ensure_ascii=False)),
                "targetCombatant": json.loads(json.dumps(tracked_target, ensure_ascii=False)) if tracked_target else None,
                "action": action_event,
                "session": json.loads(json.dumps(state, ensure_ascii=False)),
            }

    def add_roll(self, payload: dict) -> dict:
        normalized = self.normalize_roll_request(payload)
        request_id = self.clean_request_id(payload)
        request_payload = payload.get("requestPayload")
        if not isinstance(request_payload, dict):
            request_payload = normalized
        label = normalized["label"]
        stat = normalized["stat"]
        skill = normalized["skill"]
        target = normalized["target"]
        stat_name = normalized["statName"]
        with self._lock:
            state = self._load()
            if state is None:
                raise KeyError("Сначала начни кампанию")
            first_die = secrets.randbelow(10) + 1
            extra_die = secrets.randbelow(10) + 1 if first_die in (1, 10) else None
            result = resolve_check(first_die, extra_die, stat, skill, target)
            event = self._event(
                "roll", state["playerName"], label=label, statName=stat_name or None, **result,
                text=f"{label}: {result['total']} против СЛ {target} — {'успех' if result['success'] else 'неудача'}.",
                **({"requestId": request_id, "requestPayload": request_payload} if request_id else {}),
            )
            state["events"].append(event)
            self._save(state)
            return event


def _resolve_roll_turn_locked(store: GameStore, gm, payload: dict) -> dict:
    request_id = store.clean_request_id(payload)
    request_payload = store.normalize_roll_request(payload)
    if request_id:
        existing_roll = store.roll_for_request_id(request_id)
        if existing_roll:
            if existing_roll.get("requestPayload") != request_payload:
                raise IdempotencyConflictError("Этот ID уже использован для другого броска; выполни бросок заново.")
            return {
                "event": existing_roll, "session": store.get_state(), "continued": False,
                "replayed": True, "ai": gm.status(),
            }
    request = store.pending_roll_request()
    roll_payload = dict(payload) if isinstance(payload, dict) else payload
    if request_id:
        roll_payload["requestPayload"] = request_payload
    if request:
        state = store.get_state() or {}
        character = state.get("character") or {}
        stats = character.get("stats") or {}
        definition = find_skill(request["skill"])
        if definition:
            request = {**request, "skill": definition["name"], "stat": definition["stat"]}
        roll_stat = request["stat"]
        roll_payload.update({
            "label": request["skill"],
            "statName": roll_stat,
            "stat": stats.get(roll_stat, 5),
            "target": request["target"],
        })
        saved_skills = character.get("skills")
        if definition and isinstance(saved_skills, dict):
            roll_payload["skill"] = saved_skills.get(definition["name"], 0)
    event = store.add_roll(roll_payload)
    result = {"event": event, "session": store.get_state(), "continued": False, "ai": gm.status()}
    if not request:
        return result

    die_text = f"d10 {event['firstDie']}"
    if event["extraDie"] is not None:
        die_text += f" + доп. d10 {event['extraDie']}" if event["critical"] else f" − доп. d10 {event['extraDie']}"
    outcome = "успех" if event["success"] else "неудача"
    check_text = (
        f"Результат запрошенной проверки «{request['skill']}» ({request['stat']}): "
        f"{die_text} + характеристика {event['stat']} + навык {event['skill']} = {event['total']} "
        f"против СЛ {event['target']} — {outcome}."
    )
    action = store.submit_action(check_text)
    result["session"] = store.get_state()
    try:
        answer = gm.respond(store.get_state())
    except (AIConfigError, AIRequestError) as error:
        result.update({"error": error, "action": action, "session": store.get_state(), "ai": gm.status()})
        return result
    store.add_gm_reply(answer, reply_to=action["id"])
    result.update({"continued": True, "reply": answer, "session": store.get_state(), "ai": gm.status()})
    return result


def resolve_roll_turn(store: GameStore, gm, payload: dict) -> dict:
    with store.gm_turn():
        return _resolve_roll_turn_locked(store, gm, payload)
