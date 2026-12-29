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

ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = ROOT / "web"
DATA_DIR = ROOT / "data"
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

CAMPAIGN_PHASES = {
    "hook": "Завязка",
    "investigation": "Расследование",
    "climax": "Кульминация",
    "resolution": "Развязка",
}
CAMPAIGN_PHASE_ORDER = tuple(CAMPAIGN_PHASES)

GM_CONTEXT_MAX_BYTES = 28_672
GM_PROMPT_MAX_BYTES = 40_000
GM_RESPONSE_MAX_BYTES = 32_000
GM_CLI_OUTPUT_MAX_BYTES = 128_000
GM_CLI_STDERR_MAX_BYTES = 8_192
GM_CONTEXT_EVENT_LIMIT = 18
GM_MEMORY_FACT_LIMIT = 40

# --- Persistence / journal limits (added with the 2026-12-29 hardening pass) ---
CAMPAIGN_STATE_VERSION = 2
# Live journal keeps the latest MAX_EVENTS entries; older ones are counted in `archivedEvents`.
MAX_EVENTS = 2_000
# Restore still accepts older backups that carry more events, but not more than this.
MAX_RESTORE_EVENTS = 10_000
MAX_RESTORE_ARCHIVED_EVENTS = 1_000_000
