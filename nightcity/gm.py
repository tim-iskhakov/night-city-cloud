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
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import (
    GM_CONTEXT_MAX_BYTES, GM_PROMPT_MAX_BYTES, GM_RESPONSE_MAX_BYTES,
    GM_CLI_OUTPUT_MAX_BYTES, GM_CLI_STDERR_MAX_BYTES, GM_CONTEXT_EVENT_LIMIT,
)
from .content import (
    CAMPAIGN_CATALOG, campaign_map_points, new_campaign_lifecycle, new_tracker, _clip_prompt_text, _bounded_prompt_value,
    _bounded_prompt_event, red_scene_systems_for_gm,
)
from .errors import AIConfigError, AIRequestError

LOGGER = logging.getLogger("nightcity.gm")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        LOGGER.warning("Переменная %s=%r не является целым числом; использую %s", name, raw, default)
        return default
    if value <= 0:
        LOGGER.warning("Переменная %s=%r должна быть положительной; использую %s", name, raw, default)
        return default
    return value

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
    map_points = campaign_map_points(campaign)
    brief = {
        "title": campaign.get("title", ""),
        "premise": gm.get("premise", ""),
        "tone": gm.get("tone", ""),
        "runbook": list(gm.get("runbook", []))[:8],
        "npcs": [
            {"name": npc.get("name", ""), "role": npc.get("role", ""), "brief": npc.get("brief", ""), "voice": npc.get("voice", "")}
            for npc in gm.get("npcs", [])[:8]
        ],
        "places": [
            {"id": point["id"], "name": point["name"], "brief": point["brief"]}
            for point in map_points
        ],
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
            timeout=_env_int("AI_TIMEOUT", 60),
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
            "В поле campaign_brief — бриф выбранной кампании для мастера: premise (вся правда сюжета), tone, runbook (как вести именно её), npcs, places (у каждого места есть стабильный id), secrets, текущая фаза phase (её цель, указания и признак перехода advance) и иногда next_phase. "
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
            "После повествования добавь скрытый маркер [[STATE_UPDATE]] с JSON-объектом: используй только нужные ключи objective, addClues, addContacts, addPlaces, phase и (только для настоящего финала) ending. addPlaces — массив только стабильных id из campaign_brief.places; добавляй место лишь когда оно реально открыто или посещено в текущей сцене, не выдумывай названия и координаты. phase — один из hook, investigation, climax, resolution; меняй её только при подтверждённом переходе вперёд. ending — краткий итог 1–2 предложениями и допустим только вместе с phase=resolution; игрок должен принять или отклонить каждое предложение. Если нового подтверждённого факта или перехода фазы нет, маркер не добавляй. Закрой маркер [[/STATE_UPDATE]]. "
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
        started = time.monotonic()
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw_result = response.read(GM_RESPONSE_MAX_BYTES + 1)
            if len(raw_result) > GM_RESPONSE_MAX_BYTES:
                raise AIRequestError("Ответ провайдера ИИ превысил безопасный лимит")
            result = json.loads(raw_result.decode("utf-8"))
        except HTTPError as error:
            detail = error.read(1200).decode("utf-8", "replace")
            LOGGER.warning("GM endpoint %s HTTP %s (%.1fs): %s", self.endpoint, error.code, time.monotonic() - started, detail[:300])
            raise AIRequestError(f"Провайдер ИИ вернул HTTP {error.code}: {detail}") from None
        except (URLError, TimeoutError, OSError) as error:
            LOGGER.warning("GM endpoint %s недоступен (%.1fs): %s", self.endpoint, time.monotonic() - started, error)
            raise AIRequestError(f"Не удалось связаться с провайдером ИИ: {error}") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            LOGGER.warning("GM endpoint %s вернул невалидный JSON (%.1fs)", self.endpoint, time.monotonic() - started)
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
        LOGGER.info("GM endpoint модель=%s ответ=%d симв. за %.1fs", self.model, len(answer), time.monotonic() - started)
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
            timeout=_env_int("AI_TIMEOUT", 90),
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
        started = time.monotonic()
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError:
            raise AIRequestError("Команда hermes недоступна на сервере игры") from None
        except OSError as error:
            raise AIRequestError(f"Не удалось запустить Hermes CLI: {error}") from None

        stdout_chunks = []
        stdout_size = 0
        output_too_large = threading.Event()
        stderr_chunks = []
        stderr_size = 0

        def collect(stream, sink, limit, on_overflow=None):
            nonlocal stdout_size, stderr_size
            if stream is None:
                return
            size = 0
            try:
                while True:
                    chunk = stream.read(8192)
                    if not chunk:
                        break
                    if size + len(chunk) > limit:
                        if on_overflow is not None:
                            on_overflow.set()
                            try:
                                process.kill()
                            except OSError:
                                pass
                        else:
                            keep = max(0, limit - size)
                            if keep:
                                sink.append(chunk[:keep])
                                size = limit
                            continue
                        break
                    sink.append(chunk)
                    size += len(chunk)
            finally:
                try:
                    stream.close()
                except OSError:
                    pass
                if sink is stdout_chunks:
                    stdout_size = size
                else:
                    stderr_size = size

        reader = threading.Thread(
            target=collect,
            args=(getattr(process, "stdout", None), stdout_chunks, GM_CLI_OUTPUT_MAX_BYTES, output_too_large),
            daemon=True,
        )
        stderr_reader = threading.Thread(
            target=collect,
            args=(getattr(process, "stderr", None), stderr_chunks, GM_CLI_STDERR_MAX_BYTES, None),
            daemon=True,
        )
        reader.start()
        stderr_reader.start()

        def stderr_tail() -> str:
            text = b"".join(stderr_chunks).decode("utf-8", "replace").strip()
            return text[-500:]

        try:
            return_code = process.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
            process.wait()
            reader.join(timeout=2)
            stderr_reader.join(timeout=2)
            LOGGER.warning("Hermes CLI таймаут %.0fс (модель=%s): %s", self.timeout, self.model, stderr_tail()[:300])
            raise AIRequestError(f"ИИ-мастер не ответил за {self.timeout} секунд") from None
        reader.join(timeout=2)
        stderr_reader.join(timeout=2)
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
            tail = stderr_tail()
            LOGGER.warning(
                "Hermes CLI ошибка (код=%s, модель=%s, %.1fs): %s | stderr: %s",
                return_code, self.model, time.monotonic() - started, str(detail)[:300], tail[:300],
            )
            suffix = f" · stderr: {tail[:300]}" if tail else ""
            raise AIRequestError(f"Ошибка Hermes: {str(detail)[:500]}{suffix}")
        answer = str(result_event.get("text", "")).strip()
        if not answer:
            raise AIRequestError("Hermes CLI вернул пустой ответ")
        if len(answer.encode("utf-8")) > GM_RESPONSE_MAX_BYTES:
            raise AIRequestError("Ответ Hermes CLI превысил безопасный лимит")
        LOGGER.info("Hermes GM модель=%s ответ=%d симв. за %.1fs", self.model, len(answer), time.monotonic() - started)
        return answer


def create_gm_from_env():
    backend = os.environ.get("AI_BACKEND", "openai-compatible").strip().lower()
    if backend == "hermes-cli":
        return HermesCLIGM.from_env()
    if backend == "openai-compatible":
        return OpenAICompatibleGM.from_env()
    raise ValueError(f"Неизвестный AI_BACKEND: {backend}")
