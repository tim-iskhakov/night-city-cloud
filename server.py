"""Night City Cloud — локальный сервер игры (точка входа).

Код разнесён по пакету ``nightcity``: контент (``content``), адаптеры ИИ-мастера (``gm``),
хранилище (``store``), HTTP-слой (``http``). Этот модуль только запускает сервер и
реэкспортирует публичные имена для тестов и внешних скриптов.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading

from nightcity.config import (  # noqa: F401  (re-exports for tests/tools)
    ROOT, WEB_ROOT, DATA_DIR, ROLE_NAMES, STAT_NAMES, SKILL_CATALOG, SKILL_BY_NAME,
    CHARACTER_PRESETS, ROLE_PRESETS, CAMPAIGNS_DIR, ROLL_DIRECTIVE_RE, STATE_UPDATE_RE,
    REMEMBER_RE, CAMPAIGN_PHASES, CAMPAIGN_PHASE_ORDER, GM_CONTEXT_MAX_BYTES,
    GM_PROMPT_MAX_BYTES, GM_RESPONSE_MAX_BYTES, GM_CLI_OUTPUT_MAX_BYTES, GM_CLI_STDERR_MAX_BYTES,
    GM_CONTEXT_EVENT_LIMIT, GM_MEMORY_FACT_LIMIT, CAMPAIGN_STATE_VERSION, MAX_EVENTS,
    MAX_RESTORE_EVENTS, MAX_RESTORE_ARCHIVED_EVENTS,
)
from nightcity.content import (  # noqa: F401
    CAMPAIGN_CATALOG, RULES_DIGEST, _campaign_problems, _load_campaign_catalog,
    _load_rules_digest, reload_campaign_catalog, campaign_public_meta, campaign_catalog_public,
    normalize_skill_name, find_skill, build_character_preset, now_iso, new_tracker,
    red_scene_systems_for_gm, character_for_gm, roll_weapon_damage, resolve_check, wound_state,
    parse_roll_directive, parse_campaign_update, parse_remember_directives,
    new_campaign_lifecycle, new_campaign_memory, _clip_prompt_text, _bounded_prompt_value,
    _bounded_prompt_event,
)
from nightcity.errors import (  # noqa: F401
    AIConfigError, AIRequestError, GMTurnBusyError, PendingGMReplyError,
    IdempotencyConflictError, CampaignAlreadyExistsError,
)
from nightcity.gm import (  # noqa: F401
    campaign_brief_for_gm, build_gm_context, build_gm_prompt_parts,
    OpenAICompatibleGM, HermesCLIGM, create_gm_from_env,
)
from nightcity.store import GameStore, resolve_roll_turn, _resolve_roll_turn_locked  # noqa: F401
from nightcity.http import Handler, serve  # noqa: F401


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Одиночная локальная игровая сессия Cyberpunk RED")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)
    serve(args.host, args.port, args.db)


if __name__ == "__main__":
    main()
