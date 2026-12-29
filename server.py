from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"
ROLE_NAMES = {
    "Рокербой", "Соло", "Нетраннер", "Техник", "Медтех", "Медиа",
    "Менеджер", "Законник", "Фиксер", "Кочевник",
}
STAT_NAMES = ("INT", "REF", "DEX", "TECH", "COOL", "WILL", "LUCK", "MOVE", "BODY", "EMP")
SKILL_CATALOG = json.loads((ROOT / "data" / "skill_catalog.json").read_text(encoding="utf-8"))
SKILL_BY_NAME = {item["name"].casefold(): item for item in SKILL_CATALOG}
CHARACTER_PRESETS = json.loads((ROOT / "data" / "character_presets.json").read_text(encoding="utf-8"))
ROLE_PRESETS = CHARACTER_PRESETS["roles"]
CAMPAIGNS_DIR = ROOT / "data" / "campaigns"
ROLL_DIRECTIVE_RE = re.compile(r"\[\[ROLL\|skill=([^|\]\n]{1,80})\|stat=(INT|REF|DEX|TECH|COOL|WILL|LUCK|MOVE|BODY|EMP)\|dv=(\d{1,2})\]\]")
STATE_UPDATE_RE = re.compile(r"\[\[STATE_UPDATE\]\](.*?)\[\[/STATE_UPDATE\]\]", re.DOTALL)
REMEMBER_RE = re.compile(r"\[\[REMEMBER\|(#|)([^\]]{0,240})\]\]")


def _campaign_problems(data) -> list[str]:
    """Light runtime guard for campaign templates; tools/validate_campaign.py is the full contract."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["корень не объект"]
    if data.get("schemaVersion") != 1:
        problems.append("schemaVersion != 1")
    campaign_id = data.get("id")
    if not isinstance(campaign_id, str) or not re.match(r"^[a-z0-9][a-z0-9-]{1,40}$", campaign_id):
        problems.append("некорректный id")
    for key in ("title", "subtitle", "source", "summary", "playerBrief", "tagline"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            problems.append(f"нет поля {key}")
    opening = data.get("opening")
    if not isinstance(opening, dict) or not all(isinstance(opening.get(key), str) and opening[key].strip()
                                               for key in ("title", "location", "description")):
        problems.append("некорректный opening")
    start = data.get("start")
    if not isinstance(start, dict) or not isinstance(start.get("objective"), str) or not start["objective"].strip():
        problems.append("нет start.objective")
    gm = data.get("gm")
    if not isinstance(gm, dict) or not isinstance(gm.get("premise"), str) or not gm["premise"].strip():
        problems.append("нет gm.premise")
    elif not isinstance(gm.get("runbook"), list) or not isinstance(gm.get("facts"), list):
        problems.append("нет gm.runbook/gm.facts")
    beats = data.get("beats")
    phases = [beat.get("phase") if isinstance(beat, dict) else None for beat in beats] if isinstance(beats, list) else []
    if phases != ["hook", "investigation", "climax", "resolution"]:
        problems.append("beats: нужны 4 фазы hook/investigation/climax/resolution")
    else:
        for index, beat in enumerate(beats):
            for key in ("title", "objective", "gm", "advance"):
                if not isinstance(beat.get(key), str) or not beat[key].strip():
                    problems.append(f"beats[{index}].{key} пуст")
    endings = data.get("endings")
    if not isinstance(endings, list) or len(endings) < 2:
        problems.append("нужно минимум 2 финала")
    else:
        for ending in endings:
            if not isinstance(ending, dict) or not all(isinstance(ending.get(key), str) and ending[key].strip()
                                                       for key in ("id", "title", "when", "summary")):
                problems.append("у финала не хватает полей")
    templates = data.get("npcTemplates", [])
    if not isinstance(templates, list):
        problems.append("npcTemplates должен быть списком")
    return problems


def _load_campaign_catalog(directory: Path | None = None) -> dict[str, dict]:
    catalog: dict[str, dict] = {}
    base = directory or CAMPAIGNS_DIR
    if not base.is_dir():
        return catalog
    for path in sorted(base.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            print(f"[campaigns] пропускаю {path.name}: {error}", flush=True)
            continue
        problems = _campaign_problems(data)
        if problems:
            print(f"[campaigns] пропускаю {path.name}: {'; '.join(problems)}", flush=True)
            continue
        catalog[data["id"]] = data
    return catalog


CAMPAIGN_CATALOG: dict[str, dict] = _load_campaign_catalog()


def _load_rules_digest() -> dict:
    path = ROOT / "data" / "rules_digest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schemaVersion": 1, "source": "", "sections": []}
    return data if isinstance(data, dict) else {"schemaVersion": 1, "source": "", "sections": []}


RULES_DIGEST: dict = _load_rules_digest()


def reload_campaign_catalog() -> dict[str, dict]:
    global CAMPAIGN_CATALOG
    CAMPAIGN_CATALOG = _load_campaign_catalog()
    return CAMPAIGN_CATALOG


def campaign_public_meta(campaign: dict) -> dict:
    """Player-visible card for the campaign picker (no GM spoilers)."""
    return {
        "id": campaign["id"],
        "title": campaign["title"],
        "subtitle": campaign.get("subtitle", ""),
        "source": campaign.get("source", ""),
        "era": campaign.get("era", "2045"),
        "difficulty": campaign.get("difficulty", "Средняя"),
        "lengthLabel": campaign.get("lengthLabel", ""),
        "tags": campaign.get("tags", []),
        "accent": campaign.get("accent") or "#fcee0a",
        "tagline": campaign.get("tagline", ""),
        "summary": campaign.get("summary", ""),
        "playerBrief": campaign.get("playerBrief", ""),
        "openingTitle": campaign.get("opening", {}).get("title", ""),
        "endingsCount": len(campaign.get("endings", [])),
    }


def campaign_catalog_public() -> list[dict]:
    return [campaign_public_meta(campaign) for campaign in CAMPAIGN_CATALOG.values()]


def normalize_skill_name(value: str) -> str:
    name = str(value or "").strip().casefold()
    return re.sub(r"\s*\(\s*[xх×]\s*2\s*\)\s*$", "", name, flags=re.IGNORECASE).strip()


def find_skill(value: str) -> dict | None:
    return SKILL_BY_NAME.get(normalize_skill_name(value))


def build_character_preset(role: str, roll: int) -> dict:
    if role not in ROLE_PRESETS:
        raise ValueError("Неизвестная роль Cyberpunk RED")
    if isinstance(roll, bool) or not isinstance(roll, int) or not 1 <= roll <= 10:
        raise ValueError("Вариант характеристик должен быть от 1 до 10")
    preset = ROLE_PRESETS[role]
    stats = dict(zip(STAT_NAMES, preset["stats"][roll - 1]))
    skills = {item["name"]: 0 for item in SKILL_CATALOG}
    for name, rank in preset["skills"].items():
        definition = find_skill(name)
        if definition is None:
            raise RuntimeError(f"Навык шаблона «{name}» отсутствует в каталоге")
        skills[definition["name"]] = rank
    max_hp = 10 + 5 * ((stats["BODY"] + stats["WILL"] + 1) // 2)
    return {
        "role": role,
        "variant": roll,
        "stats": stats,
        "skills": skills,
        "hp": max_hp,
        "maxHp": max_hp,
        "humanity": stats["EMP"] * 10,
        "luck": stats["LUCK"],
    }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_tracker() -> dict:
    return {"objective": "Найти памятную куртку", "clues": [], "contacts": []}


def red_scene_systems_for_gm(character: dict | None) -> dict:
    if not isinstance(character, dict):
        return {}
    native = character.get("redNative")
    if not isinstance(native, dict):
        return {}
    scene = {}
    chase = native.get("chase")
    rows = chase.get("rows") if isinstance(chase, dict) else None
    if isinstance(rows, list) and rows:
        vehicles = []
        logs = chase.get("log") if isinstance(chase.get("log"), list) else []
        for row in rows[:40]:
            if not isinstance(row, dict):
                continue
            vehicle = {key: row[key] for key in (
                "name", "skill", "base", "ref", "hero", "hp", "max", "speed", "nos", "pos",
                "init", "spent", "pit", "near", "move", "out", "pending",
            ) if key in row}
            crew = row.get("crew")
            if isinstance(crew, list):
                vehicle["crew"] = [
                    {key: member[key] for key in ("name", "ref", "init") if key in member}
                    for member in crew[:40] if isinstance(member, dict)
                ]
            vehicles.append(vehicle)
        scene["chase"] = {
            "phase": chase.get("phase"),
            "round": chase.get("round"),
            "log": [line[:400] for line in logs[-12:] if isinstance(line, str)],
            "vehicles": vehicles,
        }
    net = native.get("net")
    targets = net.get("targets") if isinstance(net, dict) else None
    if isinstance(net, dict) and (net.get("online") is True or targets or net.get("locked")):
        programs = []
        actions_spent = native.get("netSpent", 0)
        if type(actions_spent) is not int or actions_spent < 0:
            actions_spent = 0
        for source in ("loadout", "backup"):
            entries = net.get(source)
            if not isinstance(entries, list):
                continue
            for row in entries[:40]:
                if isinstance(row, dict):
                    program = {key: row[key] for key in ("id", "name", "kind", "active", "used", "rez", "attacked") if key in row}
                    program["source"] = source
                    programs.append(program)
        scene["net"] = {
            "online": net.get("online") is True,
            "slide": net.get("slide") is True,
            "actions_spent": actions_spent,
            "targets": [
                {key: row[key] for key in ("name", "ice", "left", "direct", "noticed") if key in row}
                for row in targets[:40] if isinstance(row, dict)
            ] if isinstance(targets, list) else [],
            "tried": [item[:60] for item in net.get("tried", [])[:40] if isinstance(item, str)] if isinstance(net.get("tried"), list) else [],
            "locked": [item[:60] for item in net.get("locked", [])[:40] if isinstance(item, str)] if isinstance(net.get("locked"), list) else [],
            "programs": programs,
        }
    return scene


def character_for_gm(character: dict | None) -> dict | None:
    if not isinstance(character, dict):
        return character
    safe = json.loads(json.dumps(character, ensure_ascii=False))
    native = safe.get("redNative")
    if isinstance(native, dict):
        native.pop("portrait", None)
    return safe


def roll_weapon_damage(expression: str) -> dict:
    """Roll a simple weapon damage formula such as 2d6 or 3d6+2."""
    if not isinstance(expression, str):
        raise ValueError("Неизвестная формула урона оружия")
    formula = re.sub(r"\s+", "", expression).lower()
    match = re.fullmatch(r"(?:(\d{1,2})d(\d{1,2})(?:([+-])(\d{1,3}))?|(\d{1,3}))", formula)
    if not match:
        raise ValueError("Неизвестная формула урона оружия")
    if match.group(5):
        dice = []
        modifier = int(match.group(5))
    else:
        count, sides = int(match.group(1)), int(match.group(2))
        if not 1 <= count <= 20 or not 2 <= sides <= 100:
            raise ValueError("Формула урона должна содержать 1–20 костей по 2–100 граней")
        modifier = int(match.group(4) or 0) * (-1 if match.group(3) == "-" else 1)
        dice = [secrets.randbelow(sides) + 1 for _ in range(count)]
    total = max(0, sum(dice) + modifier)
    return {"formula": formula, "dice": dice, "modifier": modifier, "total": total}


def resolve_check(first_die: int, extra_die: int | None, stat: int, skill: int, target: int) -> dict:
    """Resolve one RED-style skill check; a natural 10/1 uses one extra d10."""
    if not isinstance(first_die, int) or not 1 <= first_die <= 10:
        raise ValueError("Первый бросок должен быть от 1 до 10")
    if extra_die is not None and (not isinstance(extra_die, int) or not 1 <= extra_die <= 10):
        raise ValueError("Дополнительный бросок должен быть от 1 до 10")
    if first_die in (1, 10) and extra_die is None:
        raise ValueError("Для натуральной 1 или 10 нужен дополнительный бросок")
    if first_die not in (1, 10) and extra_die is not None:
        raise ValueError("Дополнительный бросок допустим только при натуральной 1 или 10")
    for value, label in ((stat, "Характеристика"), (skill, "Навык"), (target, "СЛ")):
        if not isinstance(value, int) or not 0 <= value <= 40:
            raise ValueError(f"{label}: ожидается целое число от 0 до 40")
    critical = first_die == 10
    fumble = first_die == 1
    total = first_die + stat + skill
    if critical:
        total += extra_die or 0
    elif fumble:
        total -= extra_die or 0
    return {
        "firstDie": first_die,
        "extraDie": extra_die,
        "stat": stat,
        "skill": skill,
        "total": total,
        "target": target,
        "success": total > target,
        "critical": critical,
        "fumble": fumble,
    }


def wound_state(hp: int, max_hp: int) -> str:
    if not isinstance(hp, int) or not isinstance(max_hp, int) or max_hp < 1 or hp < 0 or hp > max_hp:
        raise ValueError("ПЗ должны быть целыми числами в допустимом диапазоне")
    if hp == 0:
        return "Смертельное ранение"
    if hp == max_hp:
        return "Невредим"
    if hp < (max_hp + 1) // 2:
        return "Тяжёлое ранение"
    return "Лёгкое ранение"


def parse_roll_directive(text: str) -> tuple[str, dict | None]:
    match = ROLL_DIRECTIVE_RE.search(str(text or ""))
    if not match:
        return str(text or "").strip(), None
    target = int(match.group(3))
    skill = match.group(1).strip()
    if not skill or target > 40:
        clean = (text[:match.start()] + text[match.end():]).strip()
        return clean, None
    request = {"skill": skill, "stat": match.group(2), "target": target}
    clean = (text[:match.start()] + text[match.end():]).strip()
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    return clean, request


def parse_campaign_update(text: str) -> tuple[str, dict | None]:
    value = str(text or "")
    match = STATE_UPDATE_RE.search(value)
    if not match:
        return value.strip(), None
    clean = (value[:match.start()] + value[match.end():]).strip()
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    try:
        raw = json.loads(match.group(1).strip())
    except (json.JSONDecodeError, TypeError):
        return clean, None
    if not isinstance(raw, dict):
        return clean, None

    proposal = {}
    objective = raw.get("objective")
    if isinstance(objective, str):
        objective = objective.strip()
        if 0 < len(objective) <= 240:
            proposal["objective"] = objective

    clues = raw.get("addClues")
    if isinstance(clues, list):
        clean_clues = []
        for clue in clues[:12]:
            if not isinstance(clue, str):
                continue
            clue = clue.strip()
            if not clue or len(clue) > 220:
                continue
            if clue.casefold() not in {item.casefold() for item in clean_clues}:
                clean_clues.append(clue)
        if clean_clues:
            proposal["addClues"] = clean_clues

    contacts = raw.get("addContacts")
    if isinstance(contacts, list):
        clean_contacts = []
        for contact in contacts[:8]:
            if not isinstance(contact, dict):
                continue
            name = contact.get("name")
            detail = contact.get("detail", "")
            if not isinstance(name, str) or not isinstance(detail, str):
                continue
            name, detail = name.strip(), detail.strip()
            if not name or len(name) > 80 or len(detail) > 220:
                continue
            if name.casefold() not in {item["name"].casefold() for item in clean_contacts}:
                clean_contacts.append({"name": name, "detail": detail})
        if clean_contacts:
            proposal["addContacts"] = clean_contacts

    phase = raw.get("phase")
    valid_phase = isinstance(phase, str) and phase in CAMPAIGN_PHASES
    if valid_phase:
        proposal["phase"] = phase

    ending = raw.get("ending")
    if isinstance(ending, str) and ending.strip() and len(ending.strip()) <= 1200:
        # phase/ending are a coupled invariant: an ending is accepted only for a valid resolution phase.
        if valid_phase and phase == "resolution":
            proposal["ending"] = ending.strip()

    return clean, proposal or None


def parse_remember_directives(text: str) -> tuple[str, list[str]]:
    """Strip [[REMEMBER|...]] markers and return up to two durable GM memory facts."""
    value = str(text or "")
    facts: list[str] = []

    def replace(match: re.Match) -> str:
        fact = re.sub(r"\s+", " ", match.group(2)).strip()
        if 2 <= len(fact) <= 240:
            facts.append(fact)
        return ""

    cleaned = REMEMBER_RE.sub(replace, value)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, facts[:2]


class AIConfigError(RuntimeError):
    pass


class AIRequestError(RuntimeError):
    pass


class GMTurnBusyError(RuntimeError):
    pass


class PendingGMReplyError(ValueError):
    pass


class IdempotencyConflictError(RuntimeError):
    pass


class CampaignAlreadyExistsError(RuntimeError):
    pass


CAMPAIGN_PHASES = {
    "hook": "Завязка",
    "investigation": "Расследование",
    "climax": "Кульминация",
    "resolution": "Развязка",
}
CAMPAIGN_PHASE_ORDER = tuple(CAMPAIGN_PHASES)


def new_campaign_lifecycle() -> dict:
    return {"status": "active", "phase": "hook", "completedAt": None, "endingSummary": ""}


def new_campaign_memory() -> dict:
    return {"facts": [], "turns": 0, "lastProgressTurn": 0, "recap": ""}


GM_CONTEXT_MAX_BYTES = 28_672
GM_PROMPT_MAX_BYTES = 40_000
GM_RESPONSE_MAX_BYTES = 32_000
GM_CLI_OUTPUT_MAX_BYTES = 128_000
GM_CONTEXT_EVENT_LIMIT = 18
GM_MEMORY_FACT_LIMIT = 40


def _clip_prompt_text(value, limit: int) -> str:
    text = value if isinstance(value, str) else str(value or "")
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _bounded_prompt_value(value, *, depth: int = 0, max_depth: int = 4, max_items: int = 16, max_text: int = 240):
    if isinstance(value, str):
        return _clip_prompt_text(value, max_text)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= max_depth:
        return "[дальше не передано]"
    if isinstance(value, dict):
        bounded = {}
        for index, (raw_key, item) in enumerate(value.items()):
            if index >= max_items:
                break
            key = _clip_prompt_text(raw_key, 80)
            if key.casefold() in {"rednative", "portrait", "imagedata", "thumbnail"}:
                continue
            bounded[key] = _bounded_prompt_value(
                item, depth=depth + 1, max_depth=max_depth, max_items=max_items, max_text=max_text,
            )
        return bounded
    if isinstance(value, (list, tuple)):
        items = [
            _bounded_prompt_value(item, depth=depth + 1, max_depth=max_depth, max_items=max_items, max_text=max_text)
            for item in value[:max_items]
        ]
        if len(value) > max_items:
            items.append(f"[ещё {len(value) - max_items} записей не передано]")
        return items
    return _clip_prompt_text(value, max_text)


def _bounded_prompt_event(event: dict) -> dict:
    if not isinstance(event, dict):
        return {}
    result = {}
    for key in ("id", "at", "kind", "actor", "text", "replyTo", "rollRequest", "stateProposal", "stateProposalStatus",
                "label", "statName", "firstDie", "extraDie", "stat", "skill", "total", "target", "success", "critical", "fumble",
                "attackNumber", "attackCount"):
        if key not in event:
            continue
        limit = 900 if key == "text" else 240
        result[key] = _bounded_prompt_value(event[key], max_depth=3, max_items=8, max_text=limit)
    return result


def campaign_brief_for_gm(scenario: str, lifecycle: dict | None) -> dict:
    """GM-only campaign brief: premise, NPCs, secrets, current phase goals and endings."""
    campaign = CAMPAIGN_CATALOG.get(str(scenario or "")) or {}
    if not campaign:
        return {}
    gm = campaign.get("gm", {})
    beats = campaign.get("beats", [])
    phase = (lifecycle or {}).get("phase", "hook") if isinstance(lifecycle, dict) else "hook"
    current = next((beat for beat in beats if beat.get("phase") == phase), beats[0] if beats else {})
    after = None
    for index, beat in enumerate(beats):
        if beat.get("phase") == phase and index + 1 < len(beats):
            after = beats[index + 1]
    brief = {
        "title": campaign.get("title", ""),
        "premise": gm.get("premise", ""),
        "tone": gm.get("tone", ""),
        "runbook": list(gm.get("runbook", []))[:8],
        "npcs": [
            {"name": npc.get("name", ""), "role": npc.get("role", ""), "brief": npc.get("brief", ""), "voice": npc.get("voice", "")}
            for npc in gm.get("npcs", [])[:8]
        ],
        "places": [{"name": place.get("name", ""), "brief": place.get("brief", "")} for place in gm.get("places", [])[:8]],
        "secrets": list(gm.get("secrets", []))[:6],
        "phase": {
            "id": phase,
            "title": current.get("title", ""),
            "objective": current.get("objective", ""),
            "guide": current.get("gm", ""),
            "advance": current.get("advance", ""),
        },
    }
    if after:
        brief["next_phase"] = {"id": after.get("phase", ""), "title": after.get("title", "")}
    if phase == "resolution":
        brief["endings"] = [
            {"title": ending.get("title", ""), "when": ending.get("when", ""), "summary": ending.get("summary", "")}
            for ending in campaign.get("endings", [])[:4]
        ]
    return brief


def build_gm_context(state: dict) -> dict:
    """Build a small, provider-independent view; durable state/journal remain untouched."""
    character = state.get("character")
    safe_character = None
    if isinstance(character, dict):
        source = {key: value for key, value in character.items() if key != "redNative"}
        safe_character = _bounded_prompt_value(source, max_depth=5, max_items=24, max_text=320)
    events = state.get("events") if isinstance(state.get("events"), list) else []
    scenario = str(state.get("scenario", "jacket"))
    lifecycle = state.get("lifecycle") if isinstance(state.get("lifecycle"), dict) else new_campaign_lifecycle()
    memory = state.get("memory") if isinstance(state.get("memory"), dict) else {}
    facts = [fact for fact in memory.get("facts", []) if isinstance(fact, str) and fact.strip()][-12:]
    turns = memory.get("turns") if isinstance(memory.get("turns"), int) else 0
    last_progress = memory.get("lastProgressTurn") if isinstance(memory.get("lastProgressTurn"), int) else 0
    stalled = max(0, turns - last_progress)
    phase = lifecycle.get("phase", "hook")
    context = {
        "campaign": _clip_prompt_text(state.get("campaignName", ""), 120),
        "era": _clip_prompt_text(state.get("epoch", "2045"), 16),
        "scenario": _clip_prompt_text(scenario, 40),
        "lifecycle": _bounded_prompt_value(lifecycle, max_depth=2, max_items=8, max_text=240),
        "campaign_brief": _bounded_prompt_value(campaign_brief_for_gm(scenario, lifecycle), max_depth=5, max_items=16, max_text=700),
        "gm_memory": {
            "facts": [_clip_prompt_text(fact, 240) for fact in facts],
            "stalled_turns": stalled,
            "ending_reminder": phase == "resolution" and stalled >= 1,
        },
        "current_scene": _bounded_prompt_value(state.get("scene", {}), max_depth=3, max_items=12, max_text=700),
        "player": _clip_prompt_text(state.get("playerName", ""), 40),
        "character": safe_character,
        "combat": _bounded_prompt_value(state.get("combat", {}), max_depth=6, max_items=16, max_text=240),
        "specialized_scene": _bounded_prompt_value(red_scene_systems_for_gm(character), max_depth=5, max_items=16, max_text=240),
        "tracker": _bounded_prompt_value(state.get("tracker", new_tracker()), max_depth=4, max_items=16, max_text=240),
        "recent_events": [_bounded_prompt_event(event) for event in events[-GM_CONTEXT_EVENT_LIMIT:]],
    }

    def encoded_size() -> int:
        return len(json.dumps(context, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    size = encoded_size()
    while size > GM_CONTEXT_MAX_BYTES and context["recent_events"]:
        context["recent_events"].pop(0)
        size = encoded_size()
    if size > GM_CONTEXT_MAX_BYTES and isinstance(context.get("campaign_brief"), dict):
        for key in ("places", "secrets", "npcs", "runbook"):
            if key in context["campaign_brief"]:
                context["campaign_brief"].pop(key)
                size = encoded_size()
                if size <= GM_CONTEXT_MAX_BYTES:
                    break
    if size > GM_CONTEXT_MAX_BYTES:
        raise AIRequestError("Контекст кампании превышает безопасный лимит; сократи заметки или активные данные и повтори ход.")
    return context


class OpenAICompatibleGM:
    """Server-side adapter for OpenAI-compatible chat-completions endpoints."""

    def __init__(self, base_url: str = "", model: str = "", api_key: str = "", timeout: int = 60) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.api_key = api_key.strip()
        self.timeout = timeout

    @classmethod
    def from_env(cls):
        return cls(
            base_url=os.environ.get("AI_BASE_URL", ""),
            model=os.environ.get("AI_MODEL", ""),
            api_key=os.environ.get("AI_API_KEY", ""),
            timeout=int(os.environ.get("AI_TIMEOUT", "60")),
        )

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def status(self) -> dict:
        return {
            "configured": self.configured,
            "model": self.model if self.configured else None,
            "message": f"Модель {self.model} отвечает через OpenAI-совместимый endpoint." if self.configured else "ИИ-мастер не подключён: запусти игру через launch_with_hermes.py или укажи OpenAI-совместимый endpoint на сервере.",
        }

    @staticmethod
    def _system_prompt() -> str:
        return (
            "Ты — ИИ-мастер Cyberpunk RED в Найт-Сити 2045 для одного игрока. "
            "Отвечай по-русски и держи русскую терминологию книги правил: характеристики ИНТ/РЕФ/ЛОВ/ТЕХ/КРУТ/ВОЛЯ/УДЧ/СКО/ТЕЛО/ЭМП, "
            "СЛ (сложность), ПЗ (пункты здоровья), ОС (очки брони), СКОР (скорострельность), d10, эдди, Бегущий, Ведущий, НПС. "
            "Держи темп и давай игроку пространство самому решать за персонажа: описывай последствия действий и говори за НПС, но не выбирай действия персонажа за игрока. "
            "Для каждого ответа учитывай актуальный лист персонажа: роль и способность, характеристики и навыки, ПЗ, ранения, броню, снаряжение и киберимпланты, биографию и жизненный путь. "
            "Если бой активен, считай текущие ПЗ и ОС противников из активного боя источником истины; не возвращай уже потерянные ПЗ/ОС. "
            "Погони и NET-сцены считай частью текущей кампании: используй объект specialized_scene как состояние системы; не меняй состояние транспорта, целей, программ или раундов без действий игрока и подтверждённых результатов проверок. "
            "Используй только факты листа и кампании: не выдумывай персонажу предметы, связи, опыт или способности. "
            "Изменения персонажа и подтверждённые события кампании учитывай в следующих ответах. "
            "В поле campaign_brief — бриф выбранной кампании для мастера: premise (вся правда сюжета), tone, runbook (как вести именно её), npcs, places, secrets, текущая фаза phase (её цель, указания и признак перехода advance) и иногда next_phase. "
            "Следуй брифу буквально: не противоречь ему, не раскрывай secrets раньше времени и веди игрока к признаку advance текущей фазы. "
            "Веди историю как ограниченную арку из четырёх фаз: hook (завязка) → investigation (расследование) → climax (кульминация) → resolution (развязка). "
            "Необязательные сцены можно обходить; как только признак advance выполнен, не тяни — переходи к следующей фазе. "
            "Никогда не открывай бесконечную цепочку поручений и не зацикливайся: не повторяй прошлую сцену, вопрос или крючок. "
            "В gm_memory — твоя память: facts (факты, которые ты решил сохранить), stalled_turns (сколько ходов игрок не двигает сюжет) и ending_reminder. "
            "Если stalled_turns ≥ 3, игрок топчется: не повторяй прошлую сцену — дай новый конкретный сдвиг по брифу (зацепку, звонок, появление НПС или угрозу). "
            "Если ending_reminder=true — предложи финал: короткий эпилог по последствиям выбора и маркер [[STATE_UPDATE]] с phase=resolution и ending. "
            "Когда развязка отыграна, дай короткий эпилог по последствиям выбора и добавь [[STATE_UPDATE]] с phase=resolution и полем ending (краткий итог 1–2 предложениями по одному из финалов campaign_brief.endings). "
            "Этот маркер лишь предложение: кампания завершится только после подтверждения игроком. Не предлагай ending раньше развязки. "
            "Один ввод игрока — один ответ: не запускай новые сцены сам по себе и не продолжай ход, когда ждёшь бросок. "
            "Если для действия нужна проверка, назови навык, характеристику и СЛ, затем дождись результата броска. "
            "В конце ответа с запрошенной проверкой добавь отдельной строкой служебный маркер вида [[ROLL|skill=Восприятие|stat=INT|dv=15]]: укажи фактическое название навыка, код характеристики из INT/REF/DEX/TECH/COOL/WILL/LUCK/MOVE/BODY/EMP и число СЛ. "
            "Не добавляй эту строку, если не ждёшь бросок; за один ответ проси только одну проверку и после неё жди результат. "
            "Предлагай обновление трекера только когда сцена прямо установила новую цель, зацепку или контакт: не додумывай факты и не записывай предположения как подтверждённое. "
            "После повествования добавь скрытый маркер [[STATE_UPDATE]] с JSON-объектом: используй только нужные ключи objective, addClues, addContacts, phase и (только для настоящего финала) ending. phase — один из hook, investigation, climax, resolution; меняй её только при подтверждённом переходе вперёд. ending — краткий итог 1–2 предложениями и допустим только вместе с phase=resolution; игрок должен принять или отклонить каждое предложение. Если нового подтверждённого факта или перехода фазы нет, маркер не добавляй. Закрой маркер [[/STATE_UPDATE]]. "
            "Если в сцене появился важный факт, который нужно помнить через много ходов (имя, договорённость, долг, улика, смерть НПС, местонахождение), добавь отдельной строкой маркер [[REMEMBER|краткий факт до 200 знаков]]: не более двух маркеров за ответ и не дублируй то, что уже есть в gm_memory.facts. "
            "Не выдумывай точные правила, если не уверен: обозначь неопределённость и попроси свериться с книгой. "
            "Используй только краткую собственную формулировку; не цитируй и не воспроизводи длинные фрагменты книг или сценариев. "
            "Держи ответ в 1–4 абзацах и завершай понятным вопросом о следующем действии, если сцена этого требует."
        )

    def build_messages(self, state: dict) -> list[dict]:
        system_content, user_content = build_gm_prompt_parts(state)
        return [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

    def respond(self, state: dict) -> str:
        if not self.configured:
            raise AIConfigError(self.status()["message"])
        payload = json.dumps({
            "model": self.model,
            "messages": self.build_messages(state),
            "temperature": 0.75,
            "max_tokens": 650,
        }, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(self.endpoint, data=payload, headers=headers, method="POST")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw_result = response.read(GM_RESPONSE_MAX_BYTES + 1)
            if len(raw_result) > GM_RESPONSE_MAX_BYTES:
                raise AIRequestError("Ответ провайдера ИИ превысил безопасный лимит")
            result = json.loads(raw_result.decode("utf-8"))
        except HTTPError as error:
            detail = error.read(1200).decode("utf-8", "replace")
            raise AIRequestError(f"Провайдер ИИ вернул HTTP {error.code}: {detail}") from None
        except (URLError, TimeoutError, OSError) as error:
            raise AIRequestError(f"Не удалось связаться с провайдером ИИ: {error}") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise AIRequestError("Провайдер ИИ вернул невалидный JSON") from None
        try:
            content = result["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise AIRequestError("Ответ провайдера не содержит choices[0].message.content") from None
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        answer = str(content).strip()
        if not answer:
            raise AIRequestError("Провайдер вернул пустой ответ")
        if len(answer.encode("utf-8")) > GM_RESPONSE_MAX_BYTES:
            raise AIRequestError("Ответ провайдера ИИ превысил безопасный лимит")
        return answer


def build_gm_prompt_parts(state: dict) -> tuple[str, str]:
    system_content = OpenAICompatibleGM._system_prompt()
    context_json = json.dumps(build_gm_context(state), ensure_ascii=False, separators=(",", ":"))
    user_content = "Состояние кампании и последние действия:\n" + context_json
    total_bytes = len(system_content.encode("utf-8")) + len(user_content.encode("utf-8"))
    if total_bytes > GM_PROMPT_MAX_BYTES:
        raise AIRequestError("Подготовленный запрос ИИ-мастеру превышает безопасный лимит; сократи активные данные и повтори ход.")
    return system_content, user_content


class HermesCLIGM:
    """Use the user's current Hermes auth pool through the supported CLI."""

    def __init__(self, provider: str = "", model: str = "", timeout: int = 90) -> None:
        self.provider = provider.strip()
        self.model = model.strip()
        self.timeout = timeout

    @classmethod
    def from_env(cls):
        return cls(
            provider=os.environ.get("HERMES_GM_PROVIDER", ""),
            model=os.environ.get("HERMES_GM_MODEL", ""),
            timeout=int(os.environ.get("AI_TIMEOUT", "90")),
        )

    @property
    def configured(self) -> bool:
        return bool(self.provider and self.model)

    def status(self) -> dict:
        return {
            "configured": self.configured,
            "model": self.model if self.configured else None,
            "message": f"Модель {self.model} отвечает через Hermes CLI ({self.provider})." if self.configured else "ИИ-мастер не подключён: запусти игру через launch_with_hermes.py, чтобы выбрать модель Hermes.",
        }

    def respond(self, state: dict) -> str:
        if not self.configured:
            raise AIConfigError(self.status()["message"])
        system_content, user_content = build_gm_prompt_parts(state)
        prompt = system_content + "\n\n" + user_content
        command = [
            "hermes", "chat", "-Q", "-q", prompt,
            "--provider", self.provider,
            "--model", self.model,
            "--toolsets", "",
            "--source", "tool",
            "--format", "stream-json",
            "--ignore-rules",
        ]
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise AIRequestError("Команда hermes недоступна на сервере игры") from None
        except OSError as error:
            raise AIRequestError(f"Не удалось запустить Hermes CLI: {error}") from None

        stdout_chunks = []
        stdout_size = 0
        output_too_large = threading.Event()

        def collect_stdout():
            nonlocal stdout_size
            stream = process.stdout
            if stream is None:
                return
            try:
                while True:
                    chunk = stream.read(8192)
                    if not chunk:
                        break
                    if stdout_size + len(chunk) > GM_CLI_OUTPUT_MAX_BYTES:
                        output_too_large.set()
                        try:
                            process.kill()
                        except OSError:
                            pass
                        break
                    stdout_chunks.append(chunk)
                    stdout_size += len(chunk)
            finally:
                stream.close()

        reader = threading.Thread(target=collect_stdout, daemon=True)
        reader.start()
        try:
            return_code = process.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
            process.wait()
            reader.join(timeout=2)
            raise AIRequestError(f"ИИ-мастер не ответил за {self.timeout} секунд") from None
        reader.join(timeout=2)
        if reader.is_alive():
            try:
                process.kill()
            except OSError:
                pass
            raise AIRequestError("Не удалось ограничить поток вывода Hermes CLI")
        if output_too_large.is_set():
            raise AIRequestError("Вывод Hermes CLI превысил предел безопасного вывода; запрос остановлен")
        if return_code is None:
            return_code = process.returncode
        try:
            stdout = b"".join(stdout_chunks).decode("utf-8")
        except UnicodeDecodeError:
            raise AIRequestError("Hermes CLI вернул невалидный UTF-8 вывод") from None

        result_event = None
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                result_event = event
        if return_code != 0 or not result_event or result_event.get("exit_code") != 0:
            detail = (result_event or {}).get("error") or "Hermes CLI завершился без результата"
            raise AIRequestError(f"Ошибка Hermes: {str(detail)[:500]}")
        answer = str(result_event.get("text", "")).strip()
        if not answer:
            raise AIRequestError("Hermes CLI вернул пустой ответ")
        if len(answer.encode("utf-8")) > GM_RESPONSE_MAX_BYTES:
            raise AIRequestError("Ответ Hermes CLI превысил безопасный лимит")
        return answer


def create_gm_from_env():
    backend = os.environ.get("AI_BACKEND", "openai-compatible").strip().lower()
    if backend == "hermes-cli":
        return HermesCLIGM.from_env()
    if backend == "openai-compatible":
        return OpenAICompatibleGM.from_env()
    raise ValueError(f"Неизвестный AI_BACKEND: {backend}")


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
        self._migrate_campaigns_table()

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
        self._db.execute(
            "INSERT INTO campaigns(id, payload, created_at, updated_at) VALUES(?, ?, ?, ?)",
            (campaign_id, row[0], timestamp, now_iso()),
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

    def _save(self, state: dict) -> None:
        payload = self._encode_state(state)
        self._write_active(payload)
        campaign_id = state.get("id") if isinstance(state.get("id"), str) else ""
        if campaign_id:
            timestamp = now_iso()
            self._db.execute(
                "INSERT INTO campaigns(id, payload, created_at, updated_at) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
                (campaign_id, payload, str(state.get("createdAt") or timestamp), timestamp),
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
                "SELECT payload FROM campaigns WHERE payload LIKE ? ORDER BY updated_at DESC LIMIT 20",
                (f'%\"createRequestId\":\"{request_id}\"%',),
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
            if not isinstance(state.get("combatLibrary"), dict):
                state["combatLibrary"] = {"npcTemplates": [], "encounters": []}
                self._save(state)
            else:
                library = state["combatLibrary"]
                if not isinstance(library.get("npcTemplates"), list):
                    library["npcTemplates"] = []
                    self._save(state)
                if not isinstance(library.get("encounters"), list):
                    library["encounters"] = []
                    self._save(state)
            if not isinstance(state.get("tracker"), dict):
                state["tracker"] = new_tracker()
                self._save(state)
            if not isinstance(state.get("memory"), dict):
                state["memory"] = new_campaign_memory()
                self._save(state)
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
        if not isinstance(events, list) or len(events) > 10_000 or any(not isinstance(event, dict) for event in events):
            raise ValueError("Журнал кампании должен быть списком событий")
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
        restored.setdefault("tracker", new_tracker())
        restored.setdefault("lifecycle", new_campaign_lifecycle())
        restored.setdefault("memory", new_campaign_memory())
        restored.setdefault("combatLibrary", {"npcTemplates": [], "encounters": []})
        restored["combatLibrary"].setdefault("npcTemplates", [])
        restored["combatLibrary"].setdefault("encounters", [])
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
        state = {
            "id": uuid.uuid4().hex[:12],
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


class Handler(BaseHTTPRequestHandler):
    store: GameStore
    gm: OpenAICompatibleGM

    def log_message(self, format, *args):
        return

    def _json(self, status: int, value: dict) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self, max_bytes: int = 750_000) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length > max_bytes:
            raise ValueError("Запрос слишком большой")
        value = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Ожидался JSON-объект")
        return value

    def _handle_error(self, error: Exception) -> None:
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
            self.send_header("X-Content-Type-Options", "nosniff")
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
            self.end_headers()
            self.wfile.write(content)
        except OSError:
            self._json(500, {"error": "Файлы интерфейса не найдены"})

    def do_POST(self):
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


def serve(host: str = "127.0.0.1", port: int = 8765, db_path: str | None = None) -> None:
    database = db_path or os.environ.get("CYBERPUNK_DB", str(ROOT / "data" / "campaigns.sqlite3"))
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    store = GameStore(database)
    gm = create_gm_from_env()
    handler = type("AppHandler", (Handler,), {"store": store, "gm": gm})
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Night City solo session: http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Одиночная локальная игровая сессия Cyberpunk RED")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()
    serve(args.host, args.port, args.db)
