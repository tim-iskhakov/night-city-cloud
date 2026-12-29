/* Night City Cloud — статический адаптер для GitHub Pages.
 *
 * Перехватывает /api/* и выполняет ту же логику, что server.py, целиком в браузере:
 *   • кампании, персонаж, журнал, трекер, память мастера, бой — в localStorage;
 *   • каталог кампаний, навыки, пресеты и справочник правил — из ./data/*.json;
 *   • ИИ-мастер — прямой вызов OpenAI-совместимого endpoint из браузера
 *     (base URL, модель и ключ вводит сам игрок; ключ остаётся в localStorage).
 *
 * Файл подключается только в статической сборке (tools/build_pages.py).
 */
(() => {
  "use strict";
  if (window.__NC_STATIC_INSTALLED__) return;
  window.__NC_STATIC_INSTALLED__ = true;
  const originalFetch = window.fetch.bind(window);

  const STAT_NAMES = ["INT", "REF", "DEX", "TECH", "COOL", "WILL", "LUCK", "MOVE", "BODY", "EMP"];
  const ROLE_NAMES = new Set(["Рокербой", "Соло", "Нетраннер", "Техник", "Медтех", "Медиа", "Менеджер", "Законник", "Фиксер", "Кочевник"]);
  const PHASE_ORDER = ["hook", "investigation", "climax", "resolution"];
  const ROLL_DIRECTIVE_RE = /\[\[ROLL\|skill=([^|\]\n]{1,80})\|stat=(INT|REF|DEX|TECH|COOL|WILL|LUCK|MOVE|BODY|EMP)\|dv=(\d{1,2})\]\]/;
  const STATE_UPDATE_RE = /\[\[STATE_UPDATE\]\]([\s\S]*?)\[\[\/STATE_UPDATE\]\]/;
  const REMEMBER_RE = /\[\[REMEMBER\|#?([^\]]{0,240})\]\]/g;
  const STORE_KEY = "nightcity.static.v1";
  const GM_KEY = "nightcity.static.gm.v1";
  const CONTEXT_EVENT_LIMIT = 18;
  const MEMORY_FACT_LIMIT = 40;

  // ---------------------------------------------------------------- ошибки
  function fail(status, message, extra = {}) {
    const error = new Error(message);
    error.__apiError = true;
    error.status = status;
    error.body = { error: message, ...extra };
    throw error;
  }
  const badRequest = (message) => fail(400, message);

  // ---------------------------------------------------------------- утилиты
  const clone = (value) => (value === undefined ? value : JSON.parse(JSON.stringify(value)));
  function uid() {
    if (globalThis.crypto?.getRandomValues) {
      const bytes = new Uint8Array(6);
      globalThis.crypto.getRandomValues(bytes);
      return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
    }
    return Math.random().toString(16).slice(2, 14).padEnd(12, "0");
  }
  const nowIso = () => new Date().toISOString().replace(/\.\d+Z$/, "Z");
  const d10 = () => 1 + Math.floor(Math.random() * 10);
  const randBelow = (n) => Math.floor(Math.random() * n);

  function cleanText(value, label, limit, required = true) {
    const text = String(value ?? "").trim();
    if (required && !text) badRequest(`Поле «${label}» не должно быть пустым`);
    if (text.length > limit) badRequest(`Поле «${label}» слишком длинное (максимум ${limit} символов)`);
    return text;
  }
  function boundedInt(value, label, minimum, maximum) {
    const number = Number(value);
    if (!Number.isInteger(number)) badRequest(`${label}: нужно целое число`);
    if (number < minimum || number > maximum) badRequest(`${label}: допустимо от ${minimum} до ${maximum}`);
    return number;
  }

  // ---------------------------------------------------------------- данные
  let staticData = null;
  let dataPromise = null;
  function ensureData() {
    if (staticData) return Promise.resolve(staticData);
    if (!dataPromise) {
      dataPromise = (async () => {
        const getJson = (path) => originalFetch(new URL(path, location.href)).then((r) => {
          if (!r.ok) throw new Error(`Не удалось загрузить ${path}: HTTP ${r.status}`);
          return r.json();
        });
        const [campaigns, skillCatalog, characterPresets, rulesDigest, systemPrompt] = await Promise.all([
          getJson("./data/campaigns.json"),
          getJson("./data/skill_catalog.json"),
          getJson("./data/character_presets.json"),
          getJson("./data/rules_digest.json"),
          originalFetch(new URL("./static-system-prompt.txt", location.href)).then((r) => (r.ok ? r.text() : "")).catch(() => ""),
        ]);
        const catalog = {};
        for (const campaign of campaigns) catalog[campaign.id] = campaign;
        staticData = { campaigns, catalog, skillCatalog, characterPresets, rulesDigest, systemPrompt };
        return staticData;
      })();
    }
    return dataPromise;
  }
  const data = () => staticData;
  const skillByKey = new Map();
  function skillIndex() {
    if (skillByKey.size === 0 && staticData) {
      for (const item of staticData.skillCatalog) skillByKey.set(normalizeSkillName(item.name), item);
    }
    return skillByKey;
  }
  function normalizeSkillName(value) {
    return String(value || "").trim().toLocaleLowerCase("ru-RU").replace(/\s*\(\s*[xх×]\s*2\s*\)\s*$/iu, "").trim();
  }
  function findSkill(value) {
    return skillIndex().get(normalizeSkillName(value)) || null;
  }

  // ---------------------------------------------------------------- хранилище
  function emptyStore() { return { campaigns: {}, updatedAt: {}, activeId: null }; }
  function loadStore() {
    try {
      const raw = JSON.parse(localStorage.getItem(STORE_KEY) || "null");
      if (raw && typeof raw === "object" && raw.campaigns && typeof raw.campaigns === "object") {
        return { campaigns: raw.campaigns, updatedAt: raw.updatedAt || {}, activeId: raw.activeId || null };
      }
    } catch (error) { console.warn("night-city: не удалось прочитать localStorage", error); }
    return emptyStore();
  }
  function persistStore(store) {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(store)); }
    catch (error) { console.warn("night-city: не удалось сохранить localStorage", error); }
  }
  function activeState(store) {
    return store.activeId && store.campaigns[store.activeId] ? store.campaigns[store.activeId] : null;
  }
  function requireActive(store) {
    const state = activeState(store);
    if (!state) fail(404, "Сначала начни кампанию");
    return state;
  }
  function commit(store, state) {
    store.campaigns[state.id] = state;
    store.updatedAt[state.id] = nowIso();
    persistStore(store);
  }

  // ---------------------------------------------------------------- модели
  function makeEvent(kind, actor, fields = {}) {
    return { id: uid(), at: nowIso(), kind, actor, ...fields };
  }
  function newTracker() { return { objective: "Найти памятную куртку", clues: [], contacts: [] }; }
  function newLifecycle() { return { status: "active", phase: "hook", completedAt: null, endingSummary: "" }; }
  function newMemory() { return { facts: [], turns: 0, lastProgressTurn: 0, recap: "" }; }
  function defaultSheet() {
    return {
      identity: { alias: "", age: null },
      roleAbility: { name: "", rank: 0, notes: "" },
      improvementPoints: 0, reputation: 0, eddies: 0,
      housing: { type: "", lifestyle: "", monthlyCost: 0 },
      deathSaveAttempts: 0, criticalInjuries: [], addictions: [],
      weapons: [], gearItems: [], cyberwareItems: [],
      lifepath: { culture: "", personality: "", clothing: "", value: "", person: "", possession: "", family: "", childhood: "", crisis: "", goals: "", friends: "", romance: "", enemies: "" },
    };
  }
  function normalizeSheet(input, previous) {
    const defaults = defaultSheet();
    const base = previous && typeof previous === "object" ? previous : {};
    const incoming = input && typeof input === "object" ? input : {};
    const merged = { ...defaults, ...base, ...incoming };
    for (const key of ["identity", "roleAbility", "housing", "lifepath"]) {
      merged[key] = { ...(defaults[key] || {}), ...(base[key] || {}), ...(incoming[key] || {}) };
    }
    for (const key of ["criticalInjuries", "addictions", "weapons", "gearItems", "cyberwareItems"]) {
      if (!Array.isArray(merged[key])) merged[key] = Array.isArray(defaults[key]) ? [...defaults[key]] : [];
    }
    return merged;
  }

  // ---------------------------------------------------------------- кампании
  function campaignMeta(campaign) {
    return {
      id: campaign.id, title: campaign.title, subtitle: campaign.subtitle || "",
      source: campaign.source || "", era: campaign.era || "2045",
      difficulty: campaign.difficulty || "Средняя", lengthLabel: campaign.lengthLabel || "",
      tags: campaign.tags || [], accent: campaign.accent || "#fcee0a",
      tagline: campaign.tagline || "", summary: campaign.summary || "",
      playerBrief: campaign.playerBrief || "",
      openingTitle: campaign.opening?.title || "", endingsCount: (campaign.endings || []).length,
    };
  }
  function catalogPublic() { return data().campaigns.map(campaignMeta); }

  function normalizeSessionCreate(payload) {
    if (!payload || typeof payload !== "object") badRequest("Данные новой кампании должны быть объектом");
    const scenario = String(payload.scenario || "jacket").trim();
    const campaign = data().catalog[scenario];
    if (!campaign) badRequest("Неизвестная кампания: выбери одну из доступных в каталоге");
    const campaignName = cleanText(payload.campaignName || campaign.title || "Куртка", "Название кампании", 80);
    const playerName = cleanText(payload.playerName ?? "Игрок", "Имя игрока", 40);
    return { campaignName, playerName, scenario };
  }
  function buildSession(normalized, requestId, requestPayload) {
    const campaign = data().catalog[normalized.scenario];
    const opening = campaign.opening || {};
    const start = campaign.start || {};
    const tracker = newTracker();
    if (typeof start.objective === "string" && start.objective.trim()) tracker.objective = start.objective.trim();
    tracker.clues = (start.clues || []).filter((c) => typeof c === "string" && c.trim()).map((c) => c.trim()).slice(0, 12);
    tracker.contacts = (start.contacts || []).filter((c) => c && typeof c.name === "string" && c.name.trim())
      .map((c) => ({ name: c.name.trim(), detail: String(c.detail || "").trim() })).slice(0, 8);
    const state = {
      id: uid(), campaignName: normalized.campaignName, scenario: campaign.id,
      epoch: String(campaign.era || "2045"), playerName: normalized.playerName, createdAt: nowIso(),
      scene: { title: String(opening.title || "Сцена").trim(), location: String(opening.location || "").trim(), description: String(opening.description || "").trim() },
      character: null, tracker, lifecycle: newLifecycle(), memory: newMemory(),
      combatLibrary: { npcTemplates: [], encounters: [] },
      events: [makeEvent("system", "Система", { text: "Кампания началась. Ты играешь за своего персонажа; ИИ-мастер ведёт мир и NPC." })],
    };
    if (requestId) {
      state.createRequestId = requestId;
      state.createRequestPayload = requestPayload || normalized;
    }
    return state;
  }
  function findCampaignByRequestId(store, requestId) {
    if (!requestId) return null;
    for (const id of Object.keys(store.campaigns)) {
      if (store.campaigns[id]?.createRequestId === requestId) return store.campaigns[id];
    }
    return null;
  }
  function listCampaigns(store) {
    const items = Object.keys(store.campaigns).map((id) => {
      const state = store.campaigns[id];
      const lifecycle = state.lifecycle && typeof state.lifecycle === "object" ? state.lifecycle : {};
      const template = data().catalog[state.scenario] || {};
      const character = state.character && typeof state.character === "object" ? state.character : null;
      return {
        id: state.id, campaignName: state.campaignName || "", scenario: state.scenario || "",
        templateTitle: template.title || "", createdAt: state.createdAt || "",
        updatedAt: store.updatedAt[id] || state.createdAt || "",
        phase: lifecycle.phase || "hook", status: lifecycle.status || "active",
        endingSummary: lifecycle.status === "completed" ? (lifecycle.endingSummary || "") : "",
        hasCharacter: Boolean(character), characterName: character ? character.name || "" : "",
        eventCount: Array.isArray(state.events) ? state.events.length : 0,
        active: id === store.activeId,
      };
    });
    return items.sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)));
  }

  // ---------------------------------------------------------------- маркеры мастера
  function parseRollDirective(text) {
    const value = String(text || "");
    const match = ROLL_DIRECTIVE_RE.exec(value);
    if (!match) return { narration: value.trim(), request: null };
    const target = Number(match[3]);
    const skill = match[1].trim();
    let clean = (value.slice(0, match.index) + value.slice(match.index + match[0].length)).trim();
    clean = clean.replace(/\n{3,}/g, "\n\n");
    if (!skill || target > 40) return { narration: clean, request: null };
    return { narration: clean, request: { skill, stat: match[2], target } };
  }
  function parseRememberDirectives(text) {
    const value = String(text || "");
    const facts = [];
    const cleaned = value.replace(REMEMBER_RE, (_m, fact) => {
      const clean = String(fact || "").replace(/\s+/g, " ").trim();
      if (clean.length >= 2 && clean.length <= 240) facts.push(clean);
      return "";
    }).replace(/\n{3,}/g, "\n\n").trim();
    return { narration: cleaned, facts: facts.slice(0, 2) };
  }
  function parseCampaignUpdate(text) {
    const value = String(text || "");
    const match = STATE_UPDATE_RE.exec(value);
    if (!match) return { narration: value.trim(), proposal: null };
    let clean = (value.slice(0, match.index) + value.slice(match.index + match[0].length)).trim();
    clean = clean.replace(/\n{3,}/g, "\n\n");
    let raw;
    try { raw = JSON.parse(match[1].trim()); } catch { return { narration: clean, proposal: null }; }
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return { narration: clean, proposal: null };
    const proposal = {};
    if (typeof raw.objective === "string" && raw.objective.trim() && raw.objective.trim().length <= 240) {
      proposal.objective = raw.objective.trim();
    }
    if (Array.isArray(raw.addClues)) {
      const clues = [];
      for (const clue of raw.addClues.slice(0, 12)) {
        if (typeof clue !== "string") continue;
        const trimmed = clue.trim();
        if (!trimmed || trimmed.length > 220) continue;
        if (!clues.some((c) => c.toLocaleLowerCase("ru-RU") === trimmed.toLocaleLowerCase("ru-RU"))) clues.push(trimmed);
      }
      if (clues.length) proposal.addClues = clues;
    }
    if (Array.isArray(raw.addContacts)) {
      const contacts = [];
      for (const contact of raw.addContacts.slice(0, 8)) {
        if (!contact || typeof contact !== "object") continue;
        const name = contact.name; const detail = contact.detail ?? "";
        if (typeof name !== "string" || typeof detail !== "string") continue;
        const trimmedName = name.trim(); const trimmedDetail = detail.trim();
        if (!trimmedName || trimmedName.length > 80 || trimmedDetail.length > 220) continue;
        if (!contacts.some((c) => c.name.toLocaleLowerCase("ru-RU") === trimmedName.toLocaleLowerCase("ru-RU"))) {
          contacts.push({ name: trimmedName, detail: trimmedDetail });
        }
      }
      if (contacts.length) proposal.addContacts = contacts;
    }
    const validPhase = typeof raw.phase === "string" && PHASE_ORDER.includes(raw.phase);
    if (validPhase) proposal.phase = raw.phase;
    if (typeof raw.ending === "string" && raw.ending.trim() && raw.ending.trim().length <= 1200) {
      if (validPhase && raw.phase === "resolution") proposal.ending = raw.ending.trim();
    }
    return { narration: clean, proposal: Object.keys(proposal).length ? proposal : null };
  }

  // ---------------------------------------------------------------- броски и бой
  function resolveCheck(firstDie, extraDie, stat, skill, target) {
    const critical = firstDie === 10;
    const fumble = firstDie === 1;
    let total = firstDie + stat + skill;
    if (critical) total += extraDie || 0;
    else if (fumble) total -= extraDie || 0;
    return { firstDie, extraDie, stat, skill, total, target, success: total > target, critical, fumble };
  }
  function rollWeaponDamage(expression) {
    const formula = String(expression ?? "").replace(/\s+/g, "").toLowerCase();
    const match = /^(?:(\d{1,2})d(\d{1,2})(?:([+-])(\d{1,3}))?|(\d{1,3}))$/.exec(formula);
    if (!match) badRequest("Неизвестная формула урона оружия");
    let dice = []; let modifier;
    if (match[5]) { modifier = Number(match[5]); }
    else {
      const count = Number(match[1]); const sides = Number(match[2]);
      if (count < 1 || count > 20 || sides < 2 || sides > 100) badRequest("Формула урона должна содержать 1–20 костей по 2–100 граней");
      modifier = Number(match[4] || 0) * (match[3] === "-" ? -1 : 1);
      for (let i = 0; i < count; i += 1) dice.push(randBelow(sides) + 1);
    }
    return { formula, dice, modifier, total: Math.max(0, dice.reduce((a, b) => a + b, 0) + modifier) };
  }
  function woundState(hp, maxHp) {
    if (hp === 0) return "Смертельное ранение";
    if (hp === maxHp) return "Невредим";
    if (hp < Math.ceil(maxHp / 2)) return "Тяжёлое ранение";
    return "Лёгкое ранение";
  }

  // ---------------------------------------------------------------- операции состояния
  function pendingRollRequest(state) {
    const events = state.events || [];
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const event = events[i];
      if (event.kind === "action" || event.kind === "roll") return null;
      if (event.kind === "gm") return event.rollRequest && typeof event.rollRequest === "object" ? { ...event.rollRequest } : null;
    }
    return null;
  }
  function pendingActionId(state) {
    const events = state.events || [];
    const answered = new Set(events.filter((e) => e.kind === "gm").map((e) => e.replyTo));
    for (let i = events.length - 1; i >= 0; i -= 1) {
      if (events[i].kind === "action" && !answered.has(events[i].id)) return events[i].id;
    }
    return null;
  }
  function actionForRequestId(state, requestId) {
    if (!requestId) return null;
    const action = (state.events || []).find((e) => e.kind === "action" && e.requestId === requestId);
    if (!action) return null;
    const reply = (state.events || []).find((e) => e.kind === "gm" && e.replyTo === action.id) || null;
    return { action, reply };
  }
  function rollForRequestId(state, requestId) {
    if (!requestId) return null;
    return (state.events || []).find((e) => e.kind === "roll" && e.requestId === requestId) || null;
  }

  function addGmReply(state, text, replyTo) {
    const answer = cleanText(text, "Ответ ИИ-мастера", 8000);
    const roll = parseRollDirective(answer);
    const update = parseCampaignUpdate(roll.narration);
    const remember = parseRememberDirectives(update.narration);
    if (!remember.narration) badRequest("Ответ ИИ-мастера не может состоять только из служебной команды");
    const fields = { text: remember.narration, replyTo: replyTo || null };
    if (roll.request) fields.rollRequest = roll.request;
    if (update.proposal) { fields.stateProposal = update.proposal; fields.stateProposalStatus = "pending"; }
    if (remember.facts.length) {
      if (!state.memory || typeof state.memory !== "object") state.memory = newMemory();
      const facts = Array.isArray(state.memory.facts) ? state.memory.facts : [];
      const known = new Set(facts.map((f) => String(f).toLocaleLowerCase("ru-RU")));
      const added = [];
      for (const fact of remember.facts) {
        const key = fact.toLocaleLowerCase("ru-RU");
        if (known.has(key)) continue;
        facts.push(fact); known.add(key); added.push(fact);
      }
      if (facts.length > MEMORY_FACT_LIMIT) facts.splice(0, facts.length - MEMORY_FACT_LIMIT);
      state.memory.facts = facts;
      if (added.length) fields.remembered = added;
    }
    const event = makeEvent("gm", "ИИ-мастер", fields);
    state.events.push(event);
    return event;
  }

  function submitAction(state, text, requestId = "") {
    const actionText = cleanText(text, "Действие", 1500);
    const cleanId = cleanText(requestId, "ID запроса", 80, false);
    if (!state.character) badRequest("Сначала создай лист персонажа");
    const lifecycle = state.lifecycle || newLifecycle();
    if (lifecycle.status === "completed") badRequest("Кампания завершена; создай новую кампанию для продолжения");
    if (pendingRollRequest(state)) fail(409, "ИИ-мастер ждёт бросок; передай результат проверки, прежде чем описывать новое действие.", { session: clone(state), ai: gmStatus() });
    if (pendingActionId(state)) fail(409, "ИИ-мастер ещё не ответил на предыдущий ход; используй «Повторить последний ход».", { session: clone(state), ai: gmStatus() });
    const event = makeEvent("action", state.playerName, { text: actionText, ...(cleanId ? { requestId: cleanId } : {}) });
    state.events.push(event);
    if (!state.memory || typeof state.memory !== "object") state.memory = newMemory();
    state.memory.turns = (Number(state.memory.turns) || 0) + 1;
    return event;
  }

  function applyTrackerProposal(tracker, proposal) {
    if (proposal.objective) tracker.objective = proposal.objective;
    const clueKeys = new Set((tracker.clues || []).map((c) => String(c).toLocaleLowerCase("ru-RU")));
    for (const clue of proposal.addClues || []) {
      const key = clue.toLocaleLowerCase("ru-RU");
      if (!clueKeys.has(key)) { tracker.clues.push(clue); clueKeys.add(key); }
    }
    for (const contact of proposal.addContacts || []) {
      const key = contact.name.toLocaleLowerCase("ru-RU");
      const existing = (tracker.contacts || []).find((c) => String(c.name || "").toLocaleLowerCase("ru-RU") === key);
      if (existing) { if (contact.detail) existing.detail = contact.detail; }
      else tracker.contacts.push({ name: contact.name, detail: contact.detail || "" });
    }
  }
  function resolveProposal(state, proposalId, accept) {
    const id = cleanText(proposalId, "ID предложения", 40);
    const event = (state.events || []).find((e) => e.id === id);
    if (!event || !event.stateProposal) fail(404, "Предложение не найдено");
    if (event.stateProposalStatus !== "pending") badRequest("Это предложение уже обработано");
    const proposal = event.stateProposal;
    if (accept) {
      const lifecycle = state.lifecycle || newLifecycle();
      if (lifecycle.status === "completed") badRequest("Кампания уже завершена");
      const tracker = state.tracker || newTracker();
      tracker.clues = Array.isArray(tracker.clues) ? tracker.clues : [];
      tracker.contacts = Array.isArray(tracker.contacts) ? tracker.contacts : [];
      applyTrackerProposal(tracker, proposal);
      state.tracker = tracker;
      const proposedPhase = proposal.phase;
      if (proposedPhase) {
        const current = lifecycle.phase || "hook";
        if (PHASE_ORDER.indexOf(proposedPhase) < PHASE_ORDER.indexOf(current)) badRequest("Фаза кампании не может вернуться назад");
        lifecycle.phase = proposedPhase;
      }
      const ending = proposal.ending;
      if (ending) {
        if (lifecycle.phase !== "resolution") badRequest("Завершить кампанию можно только на фазе развязки");
        Object.assign(lifecycle, { status: "completed", completedAt: nowIso(), endingSummary: ending });
      }
      state.lifecycle = lifecycle;
      event.stateProposalStatus = "accepted";
      if (!state.memory || typeof state.memory !== "object") state.memory = newMemory();
      state.memory.lastProgressTurn = Number(state.memory.turns) || 0;
      if (ending) state.memory.recap = ending.slice(0, 600);
      state.events.push(makeEvent("system", "Система", { text: ending ? "Кампания завершена и сохранена в журнале." : "Предложение ИИ-мастера принято; трекер обновлён." }));
    } else {
      event.stateProposalStatus = "rejected";
      state.events.push(makeEvent("system", "Система", { text: "Предложение ИИ-мастера отклонено игроком." }));
    }
  }

  // ---------------------------------------------------------------- персонаж и бой
  function setCharacter(state, payload) {
    if (!payload || typeof payload !== "object") badRequest("Лист персонажа должен быть объектом");
    const name = cleanText(payload.name, "Имя персонажа", 48);
    const role = cleanText(payload.role, "Роль", 24);
    if (!ROLE_NAMES.has(role)) badRequest("Неизвестная роль Cyberpunk RED");
    const hp = boundedInt(payload.hp ?? 35, "ПЗ", 0, 200);
    const previous = state.character && typeof state.character === "object" ? state.character : null;
    const maxHp = boundedInt(payload.maxHp ?? (previous ? previous.maxHp ?? hp : hp), "Максимум ПЗ", 1, 200);
    if (hp > maxHp) badRequest("Текущие ПЗ не могут превышать максимум");
    const statsInput = payload.stats && typeof payload.stats === "object" ? payload.stats : {};
    const stats = {};
    for (const key of STAT_NAMES) stats[key] = boundedInt(statsInput[key] ?? 5, key, 0, 20);
    const skillsInput = payload.skills && typeof payload.skills === "object" ? payload.skills : {};
    const skills = {};
    for (const item of data().skillCatalog) skills[item.name] = 0;
    for (const [rawName, rawRank] of Object.entries(skillsInput)) {
      const definition = findSkill(rawName);
      if (!definition) continue; // старые листы могут содержать устаревшие названия навыков
      skills[definition.name] = boundedInt(rawRank, `Навык «${definition.name}»`, 0, 10);
    }
    const character = {
      name, role, hp, maxHp,
      humanity: boundedInt(payload.humanity ?? 60, "Человечность", 0, 100),
      luck: boundedInt(payload.luck ?? 6, "Удача", 0, 10),
      stats, skills,
      armor: { body: { current: 0, max: 0 }, head: { current: 0, max: 0 } },
      gear: cleanText(payload.gear ?? "", "Снаряжение", 2000, false),
      cyberware: cleanText(payload.cyberware ?? "", "Киберимпланты", 2000, false),
      biography: cleanText(payload.biography ?? (previous ? previous.biography ?? "" : ""), "Биография", 4000, false),
      notes: cleanText(payload.notes ?? "", "Заметки", 2000, false),
    };
    if (payload.armor && typeof payload.armor === "object") {
      for (const zone of ["body", "head"]) {
        const zoneInput = payload.armor[zone] && typeof payload.armor[zone] === "object" ? payload.armor[zone] : {};
        const maximum = boundedInt(zoneInput.max ?? 0, "Максимальная ОС брони", 0, 30);
        const current = boundedInt(zoneInput.current ?? maximum, "Текущая ОС брони", 0, maximum);
        character.armor[zone] = { current, max: maximum };
      }
    } else if (previous && previous.armor && typeof previous.armor === "object") {
      character.armor = clone(previous.armor);
    }
    if (payload.redNative && typeof payload.redNative === "object") character.redNative = clone(payload.redNative);
    else if (previous && previous.redNative) character.redNative = clone(previous.redNative);
    character.sheet = normalizeSheet(payload.sheet ?? (previous ? previous.sheet : undefined), previous ? previous.sheet : undefined);
    state.character = character;
    state.events.push(makeEvent("system", "Система", { text: `Лист персонажа обновлён: ${name} (${role}).` }));
    return character;
  }

  function setArmor(state, bodySp, headSp) {
    const body = boundedInt(bodySp, "ОС брони тела", 0, 30);
    const head = boundedInt(headSp, "ОС брони головы", 0, 30);
    const character = state.character;
    if (!character) badRequest("Сначала создай лист персонажа");
    character.armor = { body: { current: body, max: body }, head: { current: head, max: head } };
    state.events.push(makeEvent("combat", "Система", { text: `Броня обновлена: тело ОС ${body}, голова ОС ${head}.` }));
  }
  function applyDamage(state, amount, zone = "body", ignoreArmor = false) {
    const damage = boundedInt(amount, "Урон", 1, 200);
    if (zone !== "body" && zone !== "head") badRequest("Зона урона должна быть body или head");
    const character = state.character;
    if (!character) badRequest("Сначала создай лист персонажа");
    character.armor = character.armor || { body: { current: 0, max: 0 }, head: { current: 0, max: 0 } };
    const armorZone = character.armor[zone] = character.armor[zone] || { current: 0, max: 0 };
    const hpBefore = Number(character.hp) || 0;
    const armorBefore = ignoreArmor ? 0 : Math.max(0, Number(armorZone.current) || 0);
    const absorbed = Math.min(damage, armorBefore);
    const hpDamage = damage - absorbed;
    const hpAfter = Math.max(0, hpBefore - hpDamage);
    const armorAblated = hpDamage > 0 && armorBefore > 0 && !ignoreArmor;
    character.hp = hpAfter;
    if (armorAblated) armorZone.current = Math.max(0, armorBefore - 1);
    let details = `Урон ${damage} по зоне «${zone === "body" ? "тело" : "голова"}»: броня поглотила ${absorbed}, ПЗ ${hpBefore}→${hpAfter}.`;
    if (armorAblated) details += ` ОС брони снижена: ${armorBefore}→${armorZone.current}.`;
    state.events.push(makeEvent("combat", "Система", { text: details }));
    return {
      incoming: damage, zone, armorAbsorbed: absorbed, hpDamage,
      hpLost: hpBefore - hpAfter, armorAblated, hpBefore, hpAfter,
      woundState: woundState(hpAfter, Number(character.maxHp) || hpAfter),
    };
  }
  function applyHealing(state, amount) {
    const healing = boundedInt(amount, "Лечение", 1, 200);
    const character = state.character;
    if (!character) badRequest("Сначала создай лист персонажа");
    const hpBefore = Number(character.hp) || 0;
    const maxHp = Number(character.maxHp) || hpBefore;
    const hpAfter = Math.min(maxHp, hpBefore + healing);
    character.hp = hpAfter;
    state.events.push(makeEvent("combat", "Система", { text: `Восстановлено ПЗ: ${hpAfter - hpBefore} (запрошено ${healing}); теперь ${hpAfter}/${maxHp}.` }));
    return { requested: healing, healed: hpAfter - hpBefore, hpBefore, hpAfter, woundState: woundState(hpAfter, maxHp) };
  }
  function startCombat(state, npcs) {
    if (!Array.isArray(npcs)) badRequest("Участники боя должны быть списком");
    if (npcs.length > 20) badRequest("В MVP можно добавить не более 20 NPC");
    const character = state.character;
    if (!character) badRequest("Сначала создай лист персонажа");
    const combatants = [{
      id: uid(), name: character.name, ref: boundedInt(character.stats?.REF ?? 5, "РЕФ персонажа", 0, 20), initiative: 0, isPlayer: true,
    }];
    const names = new Set([character.name.toLocaleLowerCase("ru-RU")]);
    for (const npc of npcs) {
      if (!npc || typeof npc !== "object") badRequest("Участник боя должен быть объектом");
      const name = cleanText(npc.name, "Имя NPC", 48);
      if (names.has(name.toLocaleLowerCase("ru-RU"))) badRequest("Имена участников боя должны различаться");
      names.add(name.toLocaleLowerCase("ru-RU"));
      const maxHp = boundedInt(npc.maxHp ?? npc.hp ?? 20, `Максимум ПЗ NPC «${name}»`, 1, 200);
      const hp = boundedInt(npc.hp ?? maxHp, `ПЗ NPC «${name}»`, 0, maxHp);
      const bodySp = boundedInt(npc.bodySp ?? 0, `ОС тела NPC «${name}»`, 0, 30);
      const headSp = boundedInt(npc.headSp ?? 0, `ОС головы NPC «${name}»`, 0, 30);
      combatants.push({
        id: uid(), name, ref: boundedInt(npc.ref, `РЕФ NPC «${name}»`, 0, 20), initiative: 0, isPlayer: false,
        hp, maxHp, notes: cleanText(npc.notes ?? "", `Заметки NPC «${name}»`, 500, false),
        armor: { body: { current: bodySp, max: bodySp }, head: { current: headSp, max: headSp } },
      });
    }
    for (const combatant of combatants) combatant.initiative = combatant.ref + randBelow(10) + 1;
    let tieBreakUsed = false;
    for (let round = 0; round < 8; round += 1) {
      const groups = new Map();
      for (const combatant of combatants) {
        if (!groups.has(combatant.initiative)) groups.set(combatant.initiative, []);
        groups.get(combatant.initiative).push(combatant);
      }
      const tied = [...groups.values()].filter((group) => group.length > 1);
      if (!tied.length) break;
      for (const group of tied) for (const combatant of group) combatant.initiative = combatant.ref + randBelow(10) + 1;
      if (round === 7) {
        const finalGroups = new Map();
        for (const combatant of combatants) {
          if (!finalGroups.has(combatant.initiative)) finalGroups.set(combatant.initiative, []);
          finalGroups.get(combatant.initiative).push(combatant);
        }
        tieBreakUsed = [...finalGroups.values()].some((group) => group.length > 1);
      }
    }
    combatants.sort((a, b) => (b.initiative - a.initiative) || a.name.toLocaleLowerCase("ru-RU").localeCompare(b.name.toLocaleLowerCase("ru-RU")));
    state.combat = { active: true, round: 1, turnIndex: 0, combatants };
    let text = "Бой начался. Порядок инициативы установлен.";
    if (tieBreakUsed) text += " Неустранённое равенство после 8 перебросов разрешено по алфавиту.";
    state.events.push(makeEvent("combat", "Система", { text }));
  }
  function advanceCombat(state) {
    const combat = state.combat;
    if (!combat || !combat.active || !Array.isArray(combat.combatants) || !combat.combatants.length) badRequest("Сейчас нет активного боя");
    const nextIndex = (Number(combat.turnIndex) || 0) + 1;
    if (nextIndex >= combat.combatants.length) { combat.turnIndex = 0; combat.round = (Number(combat.round) || 1) + 1; }
    else combat.turnIndex = nextIndex;
    const current = combat.combatants[combat.turnIndex];
    state.events.push(makeEvent("combat", "Система", { text: `Раунд ${combat.round}: ходит ${current.name}.` }));
  }
  function saveNpcTemplate(state, payload) {
    if (!payload || typeof payload !== "object") badRequest("Шаблон NPC должен быть объектом");
    const name = cleanText(payload.name, "Название шаблона NPC", 48);
    const template = {
      id: uid(), name, ref: boundedInt(payload.ref, "РЕФ NPC", 0, 20),
      maxHp: boundedInt(payload.maxHp ?? 20, "Максимум ПЗ NPC", 1, 200),
      bodySp: boundedInt(payload.bodySp ?? 0, "ОС тела NPC", 0, 30),
      headSp: boundedInt(payload.headSp ?? 0, "ОС головы NPC", 0, 30),
      notes: cleanText(payload.notes ?? "", "Заметки NPC", 500, false),
    };
    const library = state.combatLibrary && typeof state.combatLibrary === "object" ? state.combatLibrary : { npcTemplates: [], encounters: [] };
    library.npcTemplates = Array.isArray(library.npcTemplates) ? library.npcTemplates : [];
    if (library.npcTemplates.length >= 100) badRequest("В библиотеке может быть не более 100 шаблонов NPC");
    if (library.npcTemplates.some((item) => String(item.name || "").toLocaleLowerCase("ru-RU") === name.toLocaleLowerCase("ru-RU"))) badRequest("Шаблон NPC с таким именем уже существует");
    library.npcTemplates.push(template);
    state.combatLibrary = library;
    return template;
  }
  function saveEncounterPreset(state, payload) {
    if (!payload || typeof payload !== "object") badRequest("Пресет встречи должен быть объектом");
    const name = cleanText(payload.name, "Название встречи", 60);
    const rows = payload.npcs;
    if (!Array.isArray(rows) || rows.length < 1 || rows.length > 20) badRequest("В пресете встречи должно быть от 1 до 20 NPC");
    const npcs = []; const names = new Set();
    for (const row of rows) {
      if (!row || typeof row !== "object") badRequest("NPC в пресете встречи должен быть объектом");
      const npcName = cleanText(row.name, "Имя NPC", 48);
      if (names.has(npcName.toLocaleLowerCase("ru-RU"))) badRequest("Имена NPC в пресете должны различаться");
      names.add(npcName.toLocaleLowerCase("ru-RU"));
      npcs.push({
        name: npcName, ref: boundedInt(row.ref, `РЕФ NPC «${npcName}»`, 0, 20),
        maxHp: boundedInt(row.maxHp ?? 20, `Максимум ПЗ NPC «${npcName}»`, 1, 200),
        bodySp: boundedInt(row.bodySp ?? 0, `ОС тела NPC «${npcName}»`, 0, 30),
        headSp: boundedInt(row.headSp ?? 0, `ОС головы NPC «${npcName}»`, 0, 30),
        notes: cleanText(row.notes ?? "", `Заметки NPC «${npcName}»`, 500, false),
      });
    }
    const preset = { id: uid(), name, npcs };
    const library = state.combatLibrary && typeof state.combatLibrary === "object" ? state.combatLibrary : { npcTemplates: [], encounters: [] };
    library.encounters = Array.isArray(library.encounters) ? library.encounters : [];
    if (library.encounters.length >= 50) badRequest("В библиотеке может быть не более 50 пресетов встреч");
    if (library.encounters.some((item) => String(item.name || "").toLocaleLowerCase("ru-RU") === name.toLocaleLowerCase("ru-RU"))) badRequest("Пресет встречи с таким именем уже существует");
    library.encounters.push(preset);
    state.combatLibrary = library;
    return preset;
  }
  function applyNpcDamage(combatant, incoming, zone) {
    if (!("hp" in combatant) || !("maxHp" in combatant)) return null;
    combatant.armor = combatant.armor || {};
    const armorZone = combatant.armor[zone] = combatant.armor[zone] || { current: 0, max: 0 };
    const hpBefore = Number(combatant.hp);
    const armorBefore = Math.max(0, Number(armorZone.current) || 0);
    const absorbed = Math.min(incoming, armorBefore);
    const hpDamage = Math.max(0, incoming - absorbed);
    const hpAfter = Math.max(0, hpBefore - hpDamage);
    const armorAblated = hpDamage > 0 && armorBefore > 0;
    if (armorAblated) armorZone.current = armorBefore - 1;
    combatant.hp = hpAfter;
    combatant.defeated = hpAfter === 0;
    return {
      targetId: combatant.id, targetName: combatant.name, zone, incoming, armorAbsorbed: absorbed,
      hpDamage, hpLost: hpBefore - hpAfter, hpBefore, hpAfter, armorBefore,
      armorAfter: Number(armorZone.current) || 0, armorAblated, defeated: hpAfter === 0,
    };
  }
  function attackWeapon(state, payload, requestId) {
    const zone = String(payload.zone ?? "body").trim().toLowerCase();
    if (zone !== "body" && zone !== "head") badRequest("Зона попадания должна быть body или head");
    const weaponIndex = boundedInt(payload.weaponIndex, "Оружие", 0, 19);
    const target = boundedInt(payload.target, "СЛ", 0, 40);
    const attackCount = boundedInt(payload.attackCount ?? 1, "Количество атак", 1, 2);
    const targetName = cleanText(payload.targetName ?? "", "Цель", 80, false);
    const targetCombatantId = cleanText(payload.targetCombatantId ?? "", "Идентификатор цели", 32, false);
    const character = state.character;
    if (!character) badRequest("Сначала создай лист персонажа");
    if ((state.lifecycle || {}).status === "completed") badRequest("Кампания завершена; создай новую кампанию для продолжения");
    if (pendingActionId(state)) fail(409, "ИИ-мастер ещё не ответил на предыдущий ход; сначала дождись ответа или нажми повтор.", { session: clone(state), ai: gmStatus() });
    const events = state.events || [];
    const latest = events[events.length - 1] || {};
    if (latest.kind === "gm" && latest.rollRequest && typeof latest.rollRequest === "object") badRequest("Сначала ответь на проверку ИИ-мастера");
    const sheet = character.sheet && typeof character.sheet === "object" ? character.sheet : {};
    const weapons = Array.isArray(sheet.weapons) ? sheet.weapons : [];
    if (weaponIndex >= weapons.length) badRequest("Оружие не найдено в листе");
    const weapon = weapons[weaponIndex];
    const definition = findSkill(weapon.skill || "");
    if (!definition) badRequest("Для оружия нужно указать навык из каталога");
    const rof = boundedInt(weapon.rof ?? 1, "СКОР оружия", 1, 10);
    const attackLimit = Math.min(rof, 2);
    if (attackCount > attackLimit) badRequest(`За одно действие можно сделать не более ${attackLimit} атак (СКОР ${rof})`);
    const capacity = Number(weapon.capacity) || 0;
    const ammo = Number(weapon.ammo) || 0;
    if (capacity > 0 && ammo < attackCount) {
      if (ammo <= 0) badRequest("Патронов не осталось");
      badRequest(`Для ${attackCount} атак не хватает патронов`);
    }
    const combat = state.combat && typeof state.combat === "object" ? state.combat : {};
    const combatants = combat.active && Array.isArray(combat.combatants) ? combat.combatants : [];
    let trackedTarget = null;
    if (targetCombatantId) {
      trackedTarget = combatants.find((item) => item.id === targetCombatantId && !item.isPlayer) || null;
      if (!trackedTarget) badRequest("NPC-цель не найдена в активном бою");
    } else if (targetName) {
      trackedTarget = combatants.find((item) => !item.isPlayer && String(item.name || "").toLocaleLowerCase("ru-RU") === targetName.toLocaleLowerCase("ru-RU")) || null;
    }
    const statName = definition.stat;
    const stat = Number(character.stats?.[statName] ?? 5);
    const skill = Number(character.skills?.[definition.name] ?? 0);
    if (capacity > 0) weapon.ammo = ammo - attackCount;
    const attackResults = []; const rollEvents = []; let damageError = null;
    for (let number = 1; number <= attackCount; number += 1) {
      const firstDie = d10();
      const extraDie = firstDie === 1 || firstDie === 10 ? d10() : null;
      const check = resolveCheck(firstDie, extraDie, stat, skill, target);
      const label = `Атака ${number}/${attackCount}: ${weapon.name} · ${definition.name}`;
      const outcome = check.success ? "успех" : "неудача";
      const rollEvent = makeEvent("roll", state.playerName, {
        label, statName, ...check, attackNumber: number, attackCount,
        text: `${label}: ${check.total} против СЛ ${target} — ${outcome}.`,
      });
      rollEvents.push(rollEvent);
      let damageRoll = null; let npcDamage = null;
      if (check.success && trackedTarget) {
        try { damageRoll = rollWeaponDamage(weapon.damage || ""); }
        catch (error) { damageError = error.message; }
        if (damageRoll) npcDamage = applyNpcDamage(trackedTarget, damageRoll.total, zone);
      }
      attackResults.push({ attackNumber: number, roll: rollEvent, damageRoll, npcDamage });
    }
    state.events.push(...rollEvents);
    const shotLines = attackResults.map((item) => {
      const check = item.roll;
      let line = `${item.attackNumber}) ${check.success ? "попадание" : "промах"}: ${check.total} против СЛ ${target}`;
      if (item.damageRoll) {
        line += `; урон ${item.damageRoll.formula} [${item.damageRoll.dice.join(", ")}]`;
        if (item.damageRoll.modifier) line += ` ${item.damageRoll.modifier > 0 ? "+" : "−"} ${Math.abs(item.damageRoll.modifier)}`;
        line += ` = ${item.damageRoll.total}`;
      }
      if (item.npcDamage) {
        line += ` по цели «${item.npcDamage.targetName}» (${zone === "body" ? "тело" : "голова"}): ПЗ ${item.npcDamage.hpBefore}→${item.npcDamage.hpAfter}, ОС ${item.npcDamage.armorBefore}→${item.npcDamage.armorAfter}`;
      }
      return line;
    });
    let actionText = `Атака ${character.name} оружием «${weapon.name}» по цели «${targetName || (trackedTarget ? trackedTarget.name : "цель")}»; СКОР ${rof}, выполнено атак: ${attackCount}. ${shotLines.join(" | ")}`;
    if (trackedTarget && damageError) actionText += ` Автоматический урон не применён: ${damageError}.`;
    else if (!trackedTarget) actionText += ` Урон по NPC не отслеживается; формула оружия: ${weapon.damage || "не указана"}.`;
    if (capacity > 0) actionText += ` В магазине осталось ${weapon.ammo} из ${capacity} патронов.`;
    const attackRequest = { weaponIndex, target, attackCount, zone, targetName, targetCombatantId };
    const actionEvent = makeEvent("action", state.playerName, {
      text: actionText,
      ...(requestId ? { requestId, requestType: "combat_attack", attackRequest } : {}),
    });
    state.events.push(actionEvent);
    return {
      roll: rollEvents[0], rolls: rollEvents, attackResults, damageError: damageError,
      weapon: clone(weapon), targetCombatant: trackedTarget ? clone(trackedTarget) : null,
      action: actionEvent,
    };
  }

  // ---------------------------------------------------------------- ИИ-мастер
  function gmConfig() {
    try {
      const raw = JSON.parse(localStorage.getItem(GM_KEY) || "null");
      if (raw && typeof raw === "object") {
        return { baseUrl: String(raw.baseUrl || "").trim(), model: String(raw.model || "").trim(), apiKey: String(raw.apiKey || "").trim() };
      }
    } catch { /* пусто */ }
    return { baseUrl: "", model: "", apiKey: "" };
  }
  function gmConfigured() { const c = gmConfig(); return Boolean(c.baseUrl && c.model); }
  function gmStatus() {
    const config = gmConfig();
    if (gmConfigured()) {
      return { configured: true, model: config.model, message: `Модель ${config.model} вызывается из браузера (статическая версия).` };
    }
    return { configured: false, model: null, message: "ИИ-мастер не подключён: открой «Настройка» и укажи OpenAI-совместимый endpoint, модель и ключ — они останутся в этом браузере." };
  }

  function clipText(value, limit) {
    const text = typeof value === "string" ? value : String(value ?? "");
    return text.length <= limit ? text : `${text.slice(0, limit).replace(/\s+$/, "")}…`;
  }
  function boundedValue(value, depth = 0, maxDepth = 4, maxItems = 16, maxText = 240) {
    if (typeof value === "string") return clipText(value, maxText);
    if (value === null || ["number", "boolean"].includes(typeof value)) return value;
    if (depth >= maxDepth) return "[дальше не передано]";
    if (Array.isArray(value)) {
      const items = value.slice(0, maxItems).map((item) => boundedValue(item, depth + 1, maxDepth, maxItems, maxText));
      if (value.length > maxItems) items.push(`[ещё ${value.length - maxItems} записей не передано]`);
      return items;
    }
    if (typeof value === "object") {
      const out = {};
      let index = 0;
      for (const [rawKey, item] of Object.entries(value)) {
        if (index >= maxItems) break;
        index += 1;
        const key = clipText(rawKey, 80);
        if (["rednative", "portrait", "imagedata", "thumbnail"].includes(key.toLowerCase())) continue;
        out[key] = boundedValue(item, depth + 1, maxDepth, maxItems, maxText);
      }
      return out;
    }
    return clipText(value, maxText);
  }
  function boundedEvent(event) {
    if (!event || typeof event !== "object") return {};
    const out = {};
    const keys = ["id", "at", "kind", "actor", "text", "replyTo", "rollRequest", "stateProposal", "stateProposalStatus", "label", "statName", "firstDie", "extraDie", "stat", "skill", "total", "target", "success", "critical", "fumble", "attackNumber", "attackCount"];
    for (const key of keys) {
      if (!(key in event)) continue;
      out[key] = boundedValue(event[key], 0, 3, 8, key === "text" ? 900 : 240);
    }
    return out;
  }
  function campaignBriefForGm(scenario, lifecycle) {
    const campaign = data().catalog[scenario];
    if (!campaign) return {};
    const gm = campaign.gm || {};
    const beats = campaign.beats || [];
    const phase = lifecycle?.phase || "hook";
    const index = beats.findIndex((beat) => beat.phase === phase);
    const current = index >= 0 ? beats[index] : (beats[0] || {});
    const after = index >= 0 && index + 1 < beats.length ? beats[index + 1] : null;
    const brief = {
      title: campaign.title || "",
      premise: gm.premise || "", tone: gm.tone || "",
      runbook: (gm.runbook || []).slice(0, 8),
      npcs: (gm.npcs || []).slice(0, 8).map((npc) => ({ name: npc.name || "", role: npc.role || "", brief: npc.brief || "", voice: npc.voice || "" })),
      places: (gm.places || []).slice(0, 8).map((place) => ({ name: place.name || "", brief: place.brief || "" })),
      secrets: (gm.secrets || []).slice(0, 6),
      phase: { id: phase, title: current.title || "", objective: current.objective || "", guide: current.gm || "", advance: current.advance || "" },
    };
    if (after) brief.next_phase = { id: after.phase || "", title: after.title || "" };
    if (phase === "resolution") {
      brief.endings = (campaign.endings || []).slice(0, 4).map((ending) => ({ title: ending.title || "", when: ending.when || "", summary: ending.summary || "" }));
    }
    return brief;
  }
  function redSceneSystemsForGm(character) {
    if (!character || typeof character !== "object") return {};
    const native = character.redNative;
    if (!native || typeof native !== "object") return {};
    const scene = {};
    const chase = native.chase;
    if (chase && typeof chase === "object" && Array.isArray(chase.rows) && chase.rows.length) {
      const logs = Array.isArray(chase.log) ? chase.log : [];
      const keys = ["name", "skill", "base", "ref", "hero", "hp", "max", "speed", "nos", "pos", "init", "spent", "pit", "near", "move", "out", "pending"];
      const vehicles = chase.rows.slice(0, 40).filter((row) => row && typeof row === "object").map((row) => {
        const vehicle = {};
        for (const key of keys) if (key in row) vehicle[key] = row[key];
        if (Array.isArray(row.crew)) vehicle.crew = row.crew.slice(0, 40).filter((m) => m && typeof m === "object").map((m) => ({ name: m.name, ref: m.ref, init: m.init }));
        return vehicle;
      });
      scene.chase = { phase: chase.phase, round: chase.round, log: logs.filter((l) => typeof l === "string").slice(-12).map((l) => l.slice(0, 400)), vehicles };
    }
    const net = native.net;
    if (net && typeof net === "object" && (net.online === true || net.targets || net.locked)) {
      const programs = [];
      let actionsSpent = native.netSpent ?? 0;
      if (!Number.isInteger(actionsSpent) || actionsSpent < 0) actionsSpent = 0;
      for (const source of ["loadout", "backup"]) {
        if (!Array.isArray(net[source])) continue;
        for (const row of net[source].slice(0, 40)) {
          if (!row || typeof row !== "object") continue;
          const program = {};
          for (const key of ["id", "name", "kind", "active", "used", "rez", "attacked"]) if (key in row) program[key] = row[key];
          program.source = source;
          programs.push(program);
        }
      }
      scene.net = {
        online: net.online === true, slide: net.slide === true, actions_spent: actionsSpent,
        targets: Array.isArray(net.targets) ? net.targets.slice(0, 40).filter((r) => r && typeof r === "object").map((row) => {
          const target = {};
          for (const key of ["name", "ice", "left", "direct", "noticed"]) if (key in row) target[key] = row[key];
          return target;
        }) : [],
        tried: Array.isArray(net.tried) ? net.tried.filter((i) => typeof i === "string").slice(0, 40).map((i) => i.slice(0, 60)) : [],
        locked: Array.isArray(net.locked) ? net.locked.filter((i) => typeof i === "string").slice(0, 40).map((i) => i.slice(0, 60)) : [],
        programs,
      };
    }
    return scene;
  }
  function buildGmContext(state) {
    let safeCharacter = null;
    if (state.character && typeof state.character === "object") {
      const copy = { ...state.character };
      delete copy.redNative;
      safeCharacter = boundedValue(copy, 0, 5, 24, 320);
    }
    const events = Array.isArray(state.events) ? state.events : [];
    const scenario = String(state.scenario || "jacket");
    const lifecycle = state.lifecycle && typeof state.lifecycle === "object" ? state.lifecycle : newLifecycle();
    const memory = state.memory && typeof state.memory === "object" ? state.memory : {};
    const facts = (Array.isArray(memory.facts) ? memory.facts : []).filter((f) => typeof f === "string" && f.trim()).slice(-12).map((f) => clipText(f, 240));
    const turns = Number.isInteger(memory.turns) ? memory.turns : 0;
    const lastProgress = Number.isInteger(memory.lastProgressTurn) ? memory.lastProgressTurn : 0;
    const stalled = Math.max(0, turns - lastProgress);
    const phase = lifecycle.phase || "hook";
    return {
      campaign: clipText(state.campaignName || "", 120),
      era: clipText(state.epoch || "2045", 16),
      scenario: clipText(scenario, 40),
      lifecycle: boundedValue(lifecycle, 0, 2, 8, 240),
      campaign_brief: boundedValue(campaignBriefForGm(scenario, lifecycle), 0, 5, 16, 700),
      gm_memory: { facts, stalled_turns: stalled, ending_reminder: phase === "resolution" && stalled >= 1 },
      current_scene: boundedValue(state.scene || {}, 0, 3, 12, 700),
      player: clipText(state.playerName || "", 40),
      character: safeCharacter,
      combat: boundedValue(state.combat || {}, 0, 6, 16, 240),
      specialized_scene: boundedValue(redSceneSystemsForGm(state.character), 0, 5, 16, 240),
      tracker: boundedValue(state.tracker || newTracker(), 0,4,16,240),
      recent_events: events.slice(-CONTEXT_EVENT_LIMIT).map(boundedEvent),
    };
  }
  function buildGmPrompt(state) {
    const system = data().systemPrompt || "Ты — ИИ-мастер Cyberpunk RED.";
    const context = JSON.stringify(buildGmContext(state));
    return [{ role: "system", content: system }, { role: "user", content: `Состояние кампании и последние действия:\n${context}` }];
  }
  async function gmRespond(state) {
    if (!gmConfigured()) fail(503, gmStatus().message, { ai: gmStatus() });
    const config = gmConfig();
    const endpoint = `${config.baseUrl.replace(/\/+$/, "")}/chat/completions`;
    const headers = { "Content-Type": "application/json", Accept: "application/json" };
    if (config.apiKey) headers.Authorization = `Bearer ${config.apiKey}`;
    let response;
    try {
      response = await originalFetch(endpoint, {
        method: "POST", headers,
        body: JSON.stringify({ model: config.model, messages: buildGmPrompt(state), temperature: 0.75, max_tokens: 650 }),
      });
    } catch (error) {
      fail(502, `Не удалось связаться с ИИ-провайдером из браузера (${error.message}). Проверь endpoint и CORS: например, OpenRouter работает из браузера.`, { ai: gmStatus() });
    }
    if (!response.ok) {
      let detail = "";
      try { detail = (await response.text()).slice(0, 300); } catch { /* пусто */ }
      fail(502, `Провайдер ИИ вернул HTTP ${response.status}: ${detail}`, { ai: gmStatus() });
    }
    let result;
    try { result = await response.json(); } catch { fail(502, "Провайдер ИИ вернул невалидный JSON", { ai: gmStatus() }); }
    let content = result?.choices?.[0]?.message?.content;
    if (Array.isArray(content)) content = content.map((part) => (part && typeof part === "object" ? part.text || "" : String(part || ""))).join("");
    const answer = String(content ?? "").trim();
    if (!answer) fail(502, "Провайдер вернул пустой ответ", { ai: gmStatus() });
    return answer;
  }

  // ---------------------------------------------------------------- маршрутизация
  async function route(method, pathname, payload) {
    await ensureData();
    const store = loadStore();
    const parts = pathname.split("/").filter(Boolean).map((part) => decodeURIComponent(part));
    const json = (body, status = 200) => ({ status, body });
    const post = method === "POST";

    // --- справочные GET
    if (method === "GET" && pathname === "/api/health") return json({ ok: true, service: "night-city-solo-session", mode: "static" });
    if (method === "GET" && pathname === "/api/rules") return json({ digest: data().rulesDigest });
    if (method === "GET" && pathname === "/api/campaigns/catalog") return json({ catalog: catalogPublic() });
    if (method === "GET" && pathname === "/api/campaigns") {
      const campaigns = listCampaigns(store);
      return json({ campaigns, activeCampaignId: store.activeId });
    }
    if (method === "GET" && pathname === "/api/session") {
      const campaigns = listCampaigns(store);
      return json({
        session: activeState(store) ? clone(activeState(store)) : null,
        ai: gmStatus(),
        skillCatalog: data().skillCatalog,
        characterPresets: data().characterPresets,
        campaigns, catalog: catalogPublic(),
        rulesDigest: data().rulesDigest,
        activeCampaignId: store.activeId,
      });
    }
    if (method === "GET" && pathname === "/api/session/backup") {
      const state = requireActive(store);
      return json({ format: "night-city-campaign", version: 1, exportedAt: nowIso(), session: clone(state) });
    }

    // --- кампании
    if (post && pathname === "/api/campaigns") {
      const normalized = normalizeSessionCreate(payload);
      const requestId = cleanText(payload.requestId ?? "", "ID запроса", 80, false);
      if (requestId) {
        const existing = findCampaignByRequestId(store, requestId);
        if (existing) {
          if (JSON.stringify(existing.createRequestPayload) !== JSON.stringify(normalized)) fail(409, "Этот ID уже использован для создания другой кампании.", { session: clone(existing), ai: gmStatus() });
          return json({ session: clone(existing), ai: gmStatus(), replayed: true, campaigns: listCampaigns(store) });
        }
      }
      const state = buildSession(normalized, requestId, normalized);
      store.activeId = state.id;
      commit(store, state);
      return json({ session: clone(state), ai: gmStatus(), campaigns: listCampaigns(store) }, 201);
    }
    if (post && pathname === "/api/session") {
      const normalized = normalizeSessionCreate(payload);
      const requestId = cleanText(payload.requestId ?? "", "ID запроса", 80, false);
      const current = activeState(store);
      if (requestId && current && current.createRequestId === requestId) {
        if (JSON.stringify(current.createRequestPayload) !== JSON.stringify(normalized)) fail(409, "Этот ID уже использован для создания другой кампании.", { session: clone(current), ai: gmStatus() });
        return json({ session: clone(current), ai: gmStatus(), replayed: true });
      }
      if (current) fail(409, "Кампания уже начата. Продолжи её или создай новую кампанию из каталога.", { session: clone(current), ai: gmStatus() });
      const state = buildSession(normalized, requestId, normalized);
      store.activeId = state.id;
      commit(store, state);
      return json({ session: clone(state), ai: gmStatus() }, 201);
    }
    if (post && parts[0] === "api" && parts[1] === "campaigns" && parts.length === 4 && parts[3] === "activate") {
      const id = parts[2];
      if (!store.campaigns[id]) fail(404, "Кампания не найдена");
      store.activeId = id;
      persistStore(store);
      return json({ session: clone(store.campaigns[id]), ai: gmStatus(), campaigns: listCampaigns(store) });
    }
    if (post && parts[0] === "api" && parts[1] === "campaigns" && parts.length === 4 && parts[3] === "delete") {
      const id = parts[2];
      if (!store.campaigns[id]) fail(404, "Кампания не найдена");
      delete store.campaigns[id]; delete store.updatedAt[id];
      if (store.activeId === id) store.activeId = null;
      persistStore(store);
      return json({ ok: true, session: activeState(store) ? clone(activeState(store)) : null, campaigns: listCampaigns(store) });
    }
    if (post && pathname === "/api/session/reset") {
      if (store.activeId) { delete store.campaigns[store.activeId]; delete store.updatedAt[store.activeId]; store.activeId = null; persistStore(store); }
      return json({ ok: true });
    }
    if (post && pathname === "/api/session/backup/restore") {
      const backup = payload;
      if (!backup || typeof backup !== "object" || backup.format !== "night-city-campaign") badRequest("Формат резервной копии кампании не распознан");
      if (backup.version !== 1) badRequest("Версия резервной копии кампании не поддерживается");
      const incoming = backup.session;
      if (!incoming || typeof incoming !== "object" || !incoming.id || !incoming.campaignName || !Array.isArray(incoming.events)) badRequest("В резервной копии нет объекта кампании");
      if (!data().catalog[incoming.scenario]) badRequest("Сценарий резервной копии не поддерживается");
      const state = clone(incoming);
      state.tracker = state.tracker && typeof state.tracker === "object" ? state.tracker : newTracker();
      state.lifecycle = state.lifecycle && typeof state.lifecycle === "object" ? state.lifecycle : newLifecycle();
      state.memory = state.memory && typeof state.memory === "object" ? state.memory : newMemory();
      state.combatLibrary = state.combatLibrary && typeof state.combatLibrary === "object" ? state.combatLibrary : { npcTemplates: [], encounters: [] };
      store.activeId = state.id;
      commit(store, state);
      return json({ session: clone(state), backupVersion: 1 });
    }

    // --- активная кампания: все остальные маршруты
    const state = requireActive(store);
    const activeJson = (extra, status = 200) => json({ ...extra, session: clone(state), ai: gmStatus() }, status);

    if (post && pathname === "/api/session/character") {
      const character = setCharacter(state, payload.character || {});
      commit(store, state);
      return json({ character: clone(character), session: clone(state) });
    }
    if (post && pathname === "/api/session/tracker") {
      if (!payload || typeof payload !== "object") badRequest("Изменения трекера должны быть объектом");
      const marker = `[[STATE_UPDATE]]${JSON.stringify(payload)}[[/STATE_UPDATE]]`;
      const { proposal } = parseCampaignUpdate(marker);
      if (!proposal) badRequest("Укажи цель, зацепку или контакт для трекера");
      const tracker = state.tracker && typeof state.tracker === "object" ? state.tracker : newTracker();
      tracker.clues = Array.isArray(tracker.clues) ? tracker.clues : [];
      tracker.contacts = Array.isArray(tracker.contacts) ? tracker.contacts : [];
      applyTrackerProposal(tracker, { objective: proposal.objective, addClues: proposal.addClues || [], addContacts: proposal.addContacts || [] });
      state.tracker = tracker;
      state.events.push(makeEvent("system", "Система", { text: "Трекер обновлён игроком." }));
      commit(store, state);
      return json({ session: clone(state) });
    }
    if (post && (pathname === "/api/session/state-proposals/accept" || pathname === "/api/session/state-proposals/reject")) {
      resolveProposal(state, payload.proposalId || "", pathname.endsWith("/accept"));
      commit(store, state);
      return json({ session: clone(state) });
    }
    if (post && pathname === "/api/session/turn") {
      const text = String(payload.text ?? "");
      const requestId = cleanText(payload.requestId ?? "", "ID запроса", 80, false);
      const existing = actionForRequestId(state, requestId);
      if (existing) {
        if (existing.action.text !== text.trim()) fail(409, "Этот ID уже использован для другого действия; отправь ход заново.", { session: clone(state), ai: gmStatus() });
        if (existing.reply) return json({ reply: existing.reply.text, session: clone(state), ai: gmStatus(), replayed: true });
        fail(409, "Этот ход уже сохранён и ждёт ответа ИИ-мастера; используй «Повторить последний ход».", { session: clone(state), ai: gmStatus() });
      }
      const action = submitAction(state, text, requestId);
      commit(store, state);
      let answer;
      try { answer = await gmRespond(state); }
      catch (error) {
        if (error && error.__apiError) fail(error.status, error.body.error, { ...error.body, action: clone(action), session: clone(state), ai: gmStatus() });
        throw error;
      }
      addGmReply(state, answer, action.id);
      commit(store, state);
      return json({ reply: answer, session: clone(state), ai: gmStatus() });
    }
    if (post && pathname === "/api/session/retry") {
      if ((state.lifecycle || {}).status === "completed") badRequest("Кампания завершена; создай новую кампанию для продолжения");
      const pendingAction = pendingActionId(state);
      if (!pendingAction) badRequest("Нет неотвеченного действия для повтора");
      let answer;
      try { answer = await gmRespond(state); }
      catch (error) {
        if (error && error.__apiError) fail(error.status, error.body.error, { ...error.body, session: clone(state), ai: gmStatus() });
        throw error;
      }
      addGmReply(state, answer, pendingAction);
      commit(store, state);
      return json({ reply: answer, session: clone(state), ai: gmStatus() });
    }
    if (post && pathname === "/api/session/roll") {
      const requestId = cleanText(payload.requestId ?? "", "ID запроса", 80, false);
      const normalized = {
        label: cleanText(payload.label, "Проверка", 80),
        stat: boundedInt(payload.stat, "Характеристика", 0, 20),
        skill: boundedInt(payload.skill, "Навык", 0, 20),
        target: boundedInt(payload.target, "СЛ", 0, 40),
        statName: String(payload.statName ?? "").trim(),
      };
      if (normalized.statName && !STAT_NAMES.includes(normalized.statName)) badRequest("Неизвестная характеристика для проверки");
      const requestPayload = { label: normalized.label, stat: normalized.stat, statName: normalized.statName, skill: normalized.skill, target: normalized.target };
      if (requestId) {
        const existingRoll = rollForRequestId(state, requestId);
        if (existingRoll) {
          if (JSON.stringify(existingRoll.requestPayload) !== JSON.stringify(requestPayload)) fail(409, "Этот ID уже использован для другого броска; выполни бросок заново.", { session: clone(state), ai: gmStatus() });
          return json({ event: clone(existingRoll), session: clone(state), continued: false, replayed: true, ai: gmStatus() });
        }
      }
      let pending = pendingRollRequest(state);
      const rollPayload = { ...normalized };
      if (pending) {
        const character = state.character || {};
        const stats = character.stats || {};
        const definition = findSkill(pending.skill);
        if (definition) pending = { ...pending, skill: definition.name, stat: definition.stat };
        rollPayload.label = pending.skill;
        rollPayload.statName = pending.stat;
        rollPayload.stat = Number(stats[pending.stat] ?? 5);
        rollPayload.target = pending.target;
        if (definition && character.skills && typeof character.skills === "object") rollPayload.skill = Number(character.skills[definition.name] ?? 0);
      }
      const firstDie = d10();
      const extraDie = firstDie === 1 || firstDie === 10 ? d10() : null;
      const result = resolveCheck(firstDie, extraDie, rollPayload.stat, rollPayload.skill, rollPayload.target);
      const label = rollPayload.label;
      const event = makeEvent("roll", state.playerName, {
        label, statName: rollPayload.statName || null, ...result,
        text: `${label}: ${result.total} против СЛ ${rollPayload.target} — ${result.success ? "успех" : "неудача"}.`,
        ...(requestId ? { requestId, requestPayload } : {}),
      });
      state.events.push(event);
      commit(store, state);
      if (!pending) return json({ event: clone(event), session: clone(state), continued: false, ai: gmStatus() });
      let dieText = `d10 ${event.firstDie}`;
      if (event.extraDie !== null) dieText += event.critical ? ` + доп. d10 ${event.extraDie}` : ` − доп. d10 ${event.extraDie}`;
      const outcome = event.success ? "успех" : "неудача";
      const checkText = `Результат запрошенной проверки «${pending.skill}» (${pending.stat}): ${dieText} + характеристика ${event.stat} + навык ${event.skill} = ${event.total} против СЛ ${event.target} — ${outcome}.`;
      const action = submitAction(state, checkText, "");
      commit(store, state);
      let answer;
      try { answer = await gmRespond(state); }
      catch (error) {
        if (error && error.__apiError) fail(error.status, error.body.error, { ...error.body, event: clone(event), action: clone(action), session: clone(state), ai: gmStatus() });
        throw error;
      }
      addGmReply(state, answer, action.id);
      commit(store, state);
      return json({ event: clone(event), session: clone(state), continued: true, reply: answer, ai: gmStatus() });
    }
    if (post && pathname === "/api/session/combat/armor") {
      setArmor(state, payload.bodySp, payload.headSp);
      commit(store, state);
      return json({ session: clone(state) });
    }
    if (post && pathname === "/api/session/combat/damage") {
      const damage = applyDamage(state, payload.amount, payload.zone ?? "body", Boolean(payload.ignoreArmor));
      commit(store, state);
      return json({ damage, session: clone(state) });
    }
    if (post && pathname === "/api/session/combat/heal") {
      const healing = applyHealing(state, payload.amount);
      commit(store, state);
      return json({ healing, session: clone(state) });
    }
    if (post && pathname === "/api/session/combat/initiative/start") {
      startCombat(state, payload.npcs || []);
      commit(store, state);
      return json({ session: clone(state) });
    }
    if (post && pathname === "/api/session/combat/initiative/next") {
      advanceCombat(state);
      commit(store, state);
      return json({ session: clone(state) });
    }
    if (post && pathname === "/api/session/combat/npc-template") {
      const template = saveNpcTemplate(state, payload);
      commit(store, state);
      return json({ template: clone(template), session: clone(state) }, 201);
    }
    if (post && pathname === "/api/session/combat/encounter-preset") {
      const preset = saveEncounterPreset(state, payload);
      commit(store, state);
      return json({ preset: clone(preset), session: clone(state) }, 201);
    }
    if (post && pathname === "/api/session/combat/attack") {
      const requestId = cleanText(payload.requestId ?? "", "ID запроса", 80, false);
      const existing = actionForRequestId(state, requestId);
      if (existing) {
        const prior = existing.action;
        const request = { weaponIndex: payload.weaponIndex, target: payload.target, attackCount: payload.attackCount ?? 1, zone: String(payload.zone ?? "body").trim().toLowerCase(), targetName: payload.targetName ?? "", targetCombatantId: payload.targetCombatantId ?? "" };
        if (prior.requestType !== "combat_attack" || JSON.stringify(prior.attackRequest) !== JSON.stringify(request)) fail(409, "Этот ID уже использован для другой атаки; отправь атаку заново.", { session: clone(state), ai: gmStatus() });
        fail(409, "Эта атака с тем же ID уже применена; повторная атака отменена. Смотри сохранённый бросок в журнале.", { session: clone(state), ai: gmStatus(), attackAlreadyApplied: true });
      }
      const result = attackWeapon(state, payload, requestId);
      commit(store, state);
      let answer;
      try { answer = await gmRespond(state); }
      catch (error) {
        if (error && error.__apiError) fail(error.status, error.body.error, { ...result, ...error.body, session: clone(state), ai: gmStatus() });
        throw error;
      }
      addGmReply(state, answer, result.action.id);
      commit(store, state);
      return json({ ...result, continued: true, reply: answer, session: clone(state), ai: gmStatus() }, 201);
    }
    fail(404, "Маршрут не найден");
  }

  // ---------------------------------------------------------------- перехват fetch
  window.fetch = async (input, init = {}) => {
    const rawUrl = typeof input === "string" ? input : (input && input.url) || "";
    let url;
    try { url = new URL(rawUrl, location.href); } catch { return originalFetch(input, init); }
    if (url.origin === location.origin && (url.pathname === "/api" || url.pathname.startsWith("/api/"))) {
      const method = String(init.method || "GET").toUpperCase();
      let payload = {};
      if (init.body) {
        try { payload = typeof init.body === "string" ? JSON.parse(init.body) : {}; } catch { payload = {}; }
      }
      try {
        const result = await route(method, url.pathname, payload);
        return new Response(JSON.stringify(result.body), { status: result.status, headers: { "Content-Type": "application/json; charset=utf-8" } });
      } catch (error) {
        if (error && error.__apiError) {
          return new Response(JSON.stringify(error.body), { status: error.status, headers: { "Content-Type": "application/json; charset=utf-8" } });
        }
        console.error("night-city static:", error);
        return new Response(JSON.stringify({ error: "Внутренняя ошибка статического клиента" }), { status: 500, headers: { "Content-Type": "application/json; charset=utf-8" } });
      }
    }
    return originalFetch(input, init);
  };

  // ---------------------------------------------------------------- настройка ИИ в браузере
  function enhanceAiDialog() {
    const dialog = document.getElementById("ai-dialog");
    if (!dialog) return;
    const config = gmConfig();
    const configList = dialog.querySelector(".ai-config-list");
    if (configList) {
      configList.innerHTML = `<code>Режим</code><span>GitHub Pages · статическая версия (всё в браузере)</span><code>Endpoint</code><span>${config.baseUrl ? escapeForHtml(config.baseUrl) : "не задан"}</span><code>Модель</code><span>${config.model ? escapeForHtml(config.model) : "не задана"}</span>`;
    }
    const note = dialog.querySelector(".panel-note");
    if (note) {
      note.textContent = "В статической версии ключ хранится только в этом браузере (localStorage) и отправляется напрямую выбранному OpenAI-совместимому провайдеру. Нужен endpoint, разрешающий запросы из браузера (CORS): например OpenRouter (https://openrouter.ai/api/v1) или ваш собственный прокси.";
    }
    if (dialog.querySelector("#static-ai-form")) return;
    const form = document.createElement("form");
    form.id = "static-ai-form";
    form.innerHTML = `
      <label>Base URL (OpenAI-совместимый, обычно с /v1)
        <input id="static-ai-base" type="url" placeholder="https://openrouter.ai/api/v1" autocomplete="off" value="${escapeForHtml(config.baseUrl)}">
      </label>
      <label>Модель
        <input id="static-ai-model" type="text" placeholder="например: deepseek/deepseek-chat-v3.1" autocomplete="off" value="${escapeForHtml(config.model)}">
      </label>
      <label>API-ключ
        <input id="static-ai-key" type="password" placeholder="sk-…" autocomplete="off" value="${escapeForHtml(config.apiKey)}">
      </label>
      <div class="dialog-actions">
        <button class="button button-quiet" type="button" id="static-ai-clear">Отключить ИИ</button>
        <button class="button button-primary" type="submit">Сохранить</button>
      </div>`;
    dialog.insertBefore(form, dialog.querySelector(".dialog-actions") || null);
    const existingActions = dialog.querySelector(".dialog-actions:not(#static-ai-form .dialog-actions)");
    if (existingActions) existingActions.hidden = true;
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const next = {
        baseUrl: document.getElementById("static-ai-base").value.trim(),
        model: document.getElementById("static-ai-model").value.trim(),
        apiKey: document.getElementById("static-ai-key").value.trim(),
      };
      try { localStorage.setItem(GM_KEY, JSON.stringify(next)); } catch (error) { console.warn(error); }
      location.reload();
    });
    form.querySelector("#static-ai-clear").addEventListener("click", () => {
      try { localStorage.removeItem(GM_KEY); } catch (error) { console.warn(error); }
      location.reload();
    });
  }
  function escapeForHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", enhanceAiDialog);
  else enhanceAiDialog();
})();
