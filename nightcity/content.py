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
    ROOT, WEB_ROOT, DATA_DIR, ROLE_NAMES, STAT_NAMES, SKILL_CATALOG, SKILL_BY_NAME,
    CHARACTER_PRESETS, ROLE_PRESETS, CAMPAIGNS_DIR, ROLL_DIRECTIVE_RE, STATE_UPDATE_RE,
    REMEMBER_RE, CAMPAIGN_PHASES, CAMPAIGN_PHASE_ORDER, GM_CONTEXT_MAX_BYTES,
    GM_PROMPT_MAX_BYTES, GM_RESPONSE_MAX_BYTES, GM_CLI_OUTPUT_MAX_BYTES,
    GM_CONTEXT_EVENT_LIMIT, GM_MEMORY_FACT_LIMIT,
)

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


# Stable map coordinates for campaign places. The map bundle uses a 6600 x
# 10200 coordinate space; campaign data owns the place names and briefs.
CAMPAIGN_MAP_LAYOUTS = {
    "jacket": [
        ("jacket-stans-warehouse", 4690.2, 5063.5),
        ("jacket-toms-diner", 3827.7, 6414.8),
        ("jacket-el-coyote", 3209.7, 3457.6),
        ("jacket-bridge-station", 3822.9, 5995.3),
        ("jacket-megabuilding-h4", 5200.0, 6200.0),
        ("jacket-abandoned-town", 1900.0, 7100.0),
        ("jacket-sunset-motel", 2500.0, 8300.0),
        ("jacket-steel-vaquero-camp", 4100.0, 8500.0),
        ("jacket-lizzies-bar", 3350.0, 4400.0),
        ("jacket-megabuilding-h5-garage", 5600.0, 7600.0),
    ],
    "karaoke-night": [
        ("karaoke-dancing-benny", 3300.0, 4500.0),
        ("karaoke-benny-office", 3400.0, 4600.0),
        ("karaoke-back-alley", 3500.0, 4700.0),
        ("karaoke-coronado-ranch", 4800.0, 6800.0),
    ],
    "nothing-to-wear": [
        ("nothing-tailor-torrell-chiang", 3000.0, 3800.0),
        ("nothing-coronado-night-market", 4700.0, 6800.0),
        ("nothing-haywood-industrial", 3600.0, 5600.0),
        ("nothing-dv-rambling-rose", 3800.0, 5700.0),
        ("nothing-command-center", 3900.0, 5800.0),
    ],
}


def campaign_map_points(campaign: dict) -> list[dict]:
    if not isinstance(campaign, dict):
        return []
    campaign_id = str(campaign.get("id") or "")
    gm = campaign.get("gm")
    places = gm.get("places", []) if isinstance(gm, dict) else []
    layout = CAMPAIGN_MAP_LAYOUTS.get(campaign_id, [])
    points = []
    for index, place in enumerate(places[:12]):
        if not isinstance(place, dict):
            continue
        name = place.get("name")
        brief = place.get("brief", "")
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(brief, str):
            brief = ""
        if index < len(layout):
            point_id, x, y = layout[index]
        else:
            point_id = f"{campaign_id}-place-{index + 1}"
            x = 900.0 + (index % 4) * 1300.0
            y = 1200.0 + (index // 4) * 1700.0
        points.append({
            "id": point_id,
            "name": name.strip(),
            "brief": brief.strip(),
            "x": float(x),
            "y": float(y),
        })
    return points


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
    return {"objective": "Найти памятную куртку", "clues": [], "contacts": [], "mapPoints": []}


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

    places = raw.get("addPlaces")
    if isinstance(places, list):
        clean_places = []
        for place_id in places[:12]:
            if not isinstance(place_id, str):
                continue
            place_id = place_id.strip()
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,80}", place_id):
                continue
            if place_id not in clean_places:
                clean_places.append(place_id)
        if clean_places:
            proposal["addPlaces"] = clean_places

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


def new_campaign_lifecycle() -> dict:
    return {"status": "active", "phase": "hook", "completedAt": None, "endingSummary": ""}


def new_campaign_memory() -> dict:
    return {"facts": [], "turns": 0, "lastProgressTurn": 0, "recap": ""}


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
