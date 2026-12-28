#!/usr/bin/env python3
"""Validate data/rules_digest.json (see data/rules_digest_SCHEMA.md)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REQUIRED = [
    "checks", "difficulty", "critical", "luck", "initiative", "actions", "ranged_attack",
    "melee_attack", "armor_and_wounds", "death_save", "healing", "netrunning", "roles",
    "humanity_empathy",
]


def validate(digest: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(digest, dict):
        return ["корень: ожидался объект"]
    if digest.get("schemaVersion") != 1:
        errors.append("schemaVersion: должно быть 1")
    if not isinstance(digest.get("source"), str) or not digest["source"].strip():
        errors.append("source: обязательная непустая строка")
    sections = digest.get("sections")
    if not isinstance(sections, list) or len(sections) != len(REQUIRED):
        errors.append(f"sections: должно быть ровно {len(REQUIRED)} секций")
        return errors
    ids = [s.get("id") if isinstance(s, dict) else None for s in sections]
    if ids != REQUIRED:
        errors.append(f"sections: id должны идти в порядке {REQUIRED} (сейчас {ids})")
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            errors.append(f"sections[{index}]: ожидался объект")
            continue
        label = f"sections[{index}]({section.get('id')})"
        for key, limit in (("title", 80), ("summary", 500), ("pages", 80)):
            value = section.get(key)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{label}.{key}: обязательная непустая строка")
            elif len(value.strip()) > limit:
                errors.append(f"{label}.{key}: длиннее {limit} ({len(value.strip())})")
        points = section.get("points")
        if not isinstance(points, list) or len(points) > 6:
            errors.append(f"{label}.points: список до 6 пунктов")
        else:
            for p_index, point in enumerate(points):
                if not isinstance(point, str) or not point.strip() or len(point.strip()) > 200:
                    errors.append(f"{label}.points[{p_index}]: строка до 200 символов")
    return errors


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "rules_digest.json"
    try:
        digest = json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:  # noqa: BLE001
        print(f"FAIL {path.name}: не читается JSON: {error}")
        return 1
    errors = validate(digest)
    if errors:
        print(f"FAIL {path.name}:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"OK {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
