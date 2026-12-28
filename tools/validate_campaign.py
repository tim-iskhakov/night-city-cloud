#!/usr/bin/env python3
"""Validate Night City campaign JSON files (see data/campaigns/SCHEMA.md)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PHASES = ("hook", "investigation", "climax", "resolution")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


def _text(errors, label, value, limit, required=True):
    if not isinstance(value, str):
        errors.append(f"{label}: должен быть строкой")
        return
    value = value.strip()
    if required and not value:
        errors.append(f"{label}: пустое значение")
        return
    if len(value) > limit:
        errors.append(f"{label}: длиннее {limit} символов ({len(value)})")


def _list(errors, label, value, minimum, maximum):
    if not isinstance(value, list):
        errors.append(f"{label}: должен быть списком")
        return []
    if not minimum <= len(value) <= maximum:
        errors.append(f"{label}: элементов должно быть от {minimum} до {maximum} (сейчас {len(value)})")
    return value


def validate(campaign: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(campaign, dict):
        return ["корень: ожидался объект"]
    if campaign.get("schemaVersion") != 1:
        errors.append("schemaVersion: должно быть 1")
    cid = campaign.get("id")
    if not isinstance(cid, str) or not ID_RE.match(cid):
        errors.append("id: только латиница в нижнем регистре, цифры и дефис (2–41 символ)")

    for key, limit in (("title", 60), ("subtitle", 80), ("source", 160), ("era", 16), ("difficulty", 20),
                       ("lengthLabel", 60), ("tagline", 120), ("summary", 400), ("playerBrief", 400)):
        _text(errors, key, campaign.get(key), limit)
    if campaign.get("difficulty") not in ("Лёгкая", "Средняя", "Сложная"):
        errors.append("difficulty: одно из Лёгкая | Средняя | Сложная")
    accent = campaign.get("accent")
    if accent is not None and not (isinstance(accent, str) and re.match(r"^#[0-9a-fA-F]{6}$", accent)):
        errors.append("accent: ожидался цвет #RRGGBB")
    tags = _list(errors, "tags", campaign.get("tags"), 2, 4)
    for index, tag in enumerate(tags):
        _text(errors, f"tags[{index}]", tag, 24)

    opening = campaign.get("opening")
    if not isinstance(opening, dict):
        errors.append("opening: обязательный объект")
    else:
        for key, limit in (("title", 80), ("location", 80), ("description", 900)):
            _text(errors, f"opening.{key}", opening.get(key), limit)

    start = campaign.get("start")
    if not isinstance(start, dict):
        errors.append("start: обязательный объект")
    else:
        _text(errors, "start.objective", start.get("objective"), 240)
        clues = _list(errors, "start.clues", start.get("clues"), 0, 3)
        for index, clue in enumerate(clues):
            _text(errors, f"start.clues[{index}]", clue, 220)
        contacts = _list(errors, "start.contacts", start.get("contacts"), 0, 4)
        for index, contact in enumerate(contacts):
            if not isinstance(contact, dict):
                errors.append(f"start.contacts[{index}]: ожидался объект")
                continue
            _text(errors, f"start.contacts[{index}].name", contact.get("name"), 80)
            _text(errors, f"start.contacts[{index}].detail", contact.get("detail"), 220)

    gm = campaign.get("gm")
    if not isinstance(gm, dict):
        errors.append("gm: обязательный объект")
    else:
        _text(errors, "gm.premise", gm.get("premise"), 1000)
        _text(errors, "gm.tone", gm.get("tone"), 300)
        runbook = _list(errors, "gm.runbook", gm.get("runbook"), 3, 8)
        for index, rule in enumerate(runbook):
            _text(errors, f"gm.runbook[{index}]", rule, 300)
        npcs = _list(errors, "gm.npcs", gm.get("npcs"), 1, 10)
        for index, npc in enumerate(npcs):
            if not isinstance(npc, dict):
                errors.append(f"gm.npcs[{index}]: ожидался объект")
                continue
            _text(errors, f"gm.npcs[{index}].name", npc.get("name"), 80)
            _text(errors, f"gm.npcs[{index}].role", npc.get("role"), 60)
            _text(errors, f"gm.npcs[{index}].brief", npc.get("brief"), 320)
            _text(errors, f"gm.npcs[{index}].voice", npc.get("voice", ""), 160, required=False)
        places = _list(errors, "gm.places", gm.get("places"), 1, 10)
        for index, place in enumerate(places):
            if not isinstance(place, dict):
                errors.append(f"gm.places[{index}]: ожидался объект")
                continue
            _text(errors, f"gm.places[{index}].name", place.get("name"), 80)
            _text(errors, f"gm.places[{index}].brief", place.get("brief"), 240)
        facts = _list(errors, "gm.facts", gm.get("facts"), 5, 12)
        for index, fact in enumerate(facts):
            _text(errors, f"gm.facts[{index}]", fact, 240)
        secrets = _list(errors, "gm.secrets", gm.get("secrets"), 2, 6)
        for index, secret in enumerate(secrets):
            _text(errors, f"gm.secrets[{index}]", secret, 240)

    beats = _list(errors, "beats", campaign.get("beats"), 4, 4)
    phases = [beat.get("phase") if isinstance(beat, dict) else None for beat in beats]
    if phases != list(PHASES):
        errors.append(f"beats: фазы должны идти ровно в порядке {list(PHASES)} (сейчас {phases})")
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict):
            errors.append(f"beats[{index}]: ожидался объект")
            continue
        _text(errors, f"beats[{index}].title", beat.get("title"), 100)
        _text(errors, f"beats[{index}].objective", beat.get("objective"), 240)
        _text(errors, f"beats[{index}].gm", beat.get("gm"), 700)
        _text(errors, f"beats[{index}].advance", beat.get("advance"), 240)

    endings = _list(errors, "endings", campaign.get("endings"), 2, 4)
    seen_ids = set()
    for index, ending in enumerate(endings):
        if not isinstance(ending, dict):
            errors.append(f"endings[{index}]: ожидался объект")
            continue
        eid = ending.get("id")
        if not isinstance(eid, str) or not ID_RE.match(eid):
            errors.append(f"endings[{index}].id: slug в нижнем регистре")
        elif eid in seen_ids:
            errors.append(f"endings[{index}].id: повторяется ({eid})")
        else:
            seen_ids.add(eid)
        _text(errors, f"endings[{index}].title", ending.get("title"), 80)
        _text(errors, f"endings[{index}].when", ending.get("when"), 300)
        _text(errors, f"endings[{index}].summary", ending.get("summary"), 400)

    templates = _list(errors, "npcTemplates", campaign.get("npcTemplates", []), 0, 8)
    for index, template in enumerate(templates):
        if not isinstance(template, dict):
            errors.append(f"npcTemplates[{index}]: ожидался объект")
            continue
        _text(errors, f"npcTemplates[{index}].name", template.get("name"), 80)
        _text(errors, f"npcTemplates[{index}].role", template.get("role"), 60)
        _text(errors, f"npcTemplates[{index}].description", template.get("description"), 200)
        for number_key, low, high in (("ref", 0, 20), ("hp", 1, 200), ("armorBody", 0, 30), ("armorHead", 0, 30)):
            value = template.get(number_key)
            if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                errors.append(f"npcTemplates[{index}].{number_key}: целое от {low} до {high}")
        _text(errors, f"npcTemplates[{index}].notes", template.get("notes", ""), 240, required=False)

    return errors


def main(argv: list[str]) -> int:
    paths = [Path(arg) for arg in argv[1:]]
    if not paths:
        directory = Path(__file__).resolve().parent.parent / "data" / "campaigns"
        paths = sorted(p for p in directory.glob("*.json"))
    failed = False
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as error:  # noqa: BLE001
            print(f"FAIL {path.name}: не читается JSON: {error}")
            failed = True
            continue
        errors = validate(data)
        if errors:
            failed = True
            print(f"FAIL {path.name}:")
            for error in errors:
                print(f"  - {error}")
        else:
            print(f"OK {path.name} ({data.get('id')})")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
