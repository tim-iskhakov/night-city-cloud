const $ = (id) => document.getElementById(id);
const GM_REQUEST_TIMEOUT_MS = 100000;
const SESSION_REFRESH_TIMEOUT_MS = 12000;
const app = { session: null, ai: { configured: false }, busy: false, lastToast: 0, turnNotice: "", skillCatalog: [], characterPresets: null, catalog: [], campaigns: [], activeCampaignId: null, rulesDigest: null, selectedCampaignId: null, mapLoaded: false, activeView: null, characterPresetApplied: false, nativeCharacterId: null, nativeSaveTimer: 0, nativeSavePromise: Promise.resolve(), pendingTurnRequestId: null, pendingTurnFingerprint: null, pendingRollRequestId: null, pendingRollFingerprint: null, pendingAttackRequestId: null, pendingAttackFingerprint: null, pendingSessionRequestId: null, pendingSessionFingerprint: null };

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
}
function maxWeaponAttacks(rof) {
  const rate = Math.floor(Number(rof));
  return Number.isFinite(rate) ? Math.max(1, Math.min(rate, 2)) : 1;
}
const CAMPAIGN_PHASE_LABEL = { hook: "Завязка", investigation: "Расследование", climax: "Кульминация", resolution: "Развязка" };
const WEAPON_RANGE_DV = {
  pistol: [13, 15, 20, 25, 30, 30, null, null],
  smg: [15, 13, 15, 20, 25, 25, 30, null],
  "shotgun-slug": [13, 15, 20, 25, 30, 35, null, null],
  "shotgun-shells": [13, null, null, null, null, null, null, null],
  assault: [17, 16, 15, 13, 15, 20, 25, 30],
  sniper: [30, 25, 25, 20, 15, 16, 17, 20],
  bow: [15, 13, 15, 17, 20, 22, null, null],
  "auto-smg": [20, 17, 20, 25, 30, null, null, null],
  "auto-rifle": [22, 20, 17, 20, 25, null, null, null],
  "grenade-launcher": [16, 15, 15, 17, 20, 22, 25, null],
  "rocket-launcher": [17, 16, 15, 15, 20, 20, 25, 30],
};
const WEAPON_RANGE_MAX_METERS = [6, 12, 25, 50, 100, 200, 400, 800];
function weaponRangeCategory(weapon) {
  const known = Object.prototype.hasOwnProperty.call(WEAPON_RANGE_DV, String(weapon?.rangeCategory || "").toLowerCase());
  if (known) return String(weapon.rangeCategory).toLowerCase();
  const text = [weapon?.nativeKey, weapon?.nativeAmmoKey, weapon?.type, weapon?.name]
    .filter(Boolean).join(" ").toLocaleLowerCase("ru-RU");
  if (/rocket|ракетн/.test(text) && /launcher|гранатомет|гранатом[её]т/.test(text)) return "rocket-launcher";
  if (/grenade|гранат/.test(text) && /launcher|гранатомет|гранатом[её]т/.test(text)) return "grenade-launcher";
  if (/shotgun|дробовик|дробь|картеч/.test(text)) {
    if (/slug|пуля|пулевой/.test(text)) return "shotgun-slug";
    if (/shell|buckshot|pellet|дробовик|дробь|картеч/.test(text)) return "shotgun-shells";
    return "";
  }
  if (/auto[ ._-]*smg|smg[ ._-]*auto|автоматическ.*пистолет-пулемет/.test(text)) return "auto-smg";
  if (/auto[ ._-]*rifle|rifle[ ._-]*auto|автоматическ.*винтов/.test(text)) return "auto-rifle";
  if (/assault|штурмов.*винтов|автомат.*винтов/.test(text)) return "assault";
  if (/sniper|precision.*rifle|снайпер|марксман/.test(text)) return "sniper";
  if (/bow|лук/.test(text)) return "bow";
  if (/submachine|\bsmg\b|пистолет-пулемет|пистолет-пулемёт|пп\b/.test(text)) return "smg";
  if (/pistol|handgun|пистолет|револьвер/.test(text)) return "pistol";
  return "";
}
function rangeDv(category, distanceMeters) {
  const key = String(category || "").toLowerCase();
  const table = WEAPON_RANGE_DV[key];
  if (!table || distanceMeters === "" || distanceMeters === null || distanceMeters === undefined) return null;
  const distance = Number(distanceMeters);
  if (!Number.isFinite(distance) || distance < 0) return null;
  const band = WEAPON_RANGE_MAX_METERS.findIndex((maximum) => distance <= maximum);
  return band < 0 ? null : table[band];
}
function updateWeaponAttackDv() {
  const category = $("weapon-attack-range-category").value;
  const distance = $("weapon-attack-distance").value;
  const dv = rangeDv(category, distance);
  const note = $("weapon-attack-dv-note");
  if (dv !== null) {
    $("weapon-attack-dv").value = String(dv);
    note.textContent = `Табличная СЛ: ${dv}. Поле СЛ можно изменить вручную для ситуационных модификаторов.`;
  } else {
    $("weapon-attack-dv").value = "";
    note.textContent = category && distance ? "Цель вне диапазона выбранного оружия. Укажи СЛ вручную или измени категорию/дистанцию." : "Выбери категорию оружия и дистанцию для автоподстановки СЛ. Значение можно задать вручную.";
  }
}
function combatantStatusText(combatant) {
  if (!combatant || combatant.isPlayer) return "";
  if (combatant.hp === undefined || combatant.maxHp === undefined) return "ПЗ не отслеживаются · ОС не отслеживается";
  const armor = combatant.armor || {};
  return `ПЗ ${Number(combatant.hp)}/${Number(combatant.maxHp)} · ОС Т ${Number(armor.body?.current || 0)} · Г ${Number(armor.head?.current || 0)}`;
}
function npcTemplateValues(template) {
  const bounded = (value, minimum, maximum, fallback) => {
    const number = Number(value);
    return Number.isInteger(number) ? Math.max(minimum, Math.min(maximum, number)) : fallback;
  };
  return {
    name: String(template?.name || ""),
    ref: bounded(template?.ref, 0, 20, 5),
    maxHp: bounded(template?.maxHp, 1, 200, 20),
    bodySp: bounded(template?.bodySp, 0, 30, 0),
    headSp: bounded(template?.headSp, 0, 30, 0),
    notes: String(template?.notes || ""),
  };
}
const REFERENCE_NPC_TEMPLATES = [
  {
    id: "reference-danger-gal-judge",
    name: "Судья · 6-я улица",
    ref: 8,
    maxHp: 40,
    bodySp: 11,
    headSp: 7,
    notes: "Мини-босс · Законник: Подкрепление 4 · снайперская винтовка 5d6 · тяжёлый пистолет 3d6. Источник: Досье Danger Gal, «6-я улица», стр. 10.",
  },
  {
    id: "reference-danger-gal-coldfire",
    name: "Колдфаер · 6-я улица",
    ref: 8,
    maxHp: 45,
    bodySp: 13,
    headSp: 11,
    notes: "Передовой боец отряда · штурмовая винтовка 5d6 · тяжёлое холодное оружие 3d6. Источник: Досье Danger Gal, «6-я улица», стр. 11.",
  },
  {
    id: "reference-danger-gal-breacher",
    name: "Бричер · 6-я улица",
    ref: 4,
    maxHp: 40,
    bodySp: 11,
    headSp: 11,
    notes: "Полевой командир · тяжёлый пистолет 3d6 · тяжёлое холодное оружие 3d6. Источник: Досье Danger Gal, «6-я улица», стр. 12.",
  },
  {
    id: "reference-danger-gal-tuktuk",
    name: "Тук!Тук! · 6-я улица",
    ref: 5,
    maxHp: 40,
    bodySp: 7,
    headSp: 7,
    notes: "Ветеран отряда · дробовик 5d6 · тяжёлое холодное оружие 3d6. Источник: Досье Danger Gal, «6-я улица», стр. 13.",
  },
  {
    id: "reference-danger-gal-sryv",
    name: "Срыв · 6-я улица",
    ref: 4,
    maxHp: 30,
    bodySp: 7,
    headSp: 7,
    notes: "Участник Отряда Дэвиса · штурмовая винтовка 5d6. Источник: Досье Danger Gal, «6-я улица», стр. 14.",
  },
];
function availableNpcTemplates(campaignTemplates = []) {
  const savedTemplates = Array.isArray(campaignTemplates) ? campaignTemplates : [];
  return [...REFERENCE_NPC_TEMPLATES, ...savedTemplates];
}
const STAT_LABELS = { INT: "ИНТ", REF: "РЕФ", DEX: "ЛОВ", TECH: "ТЕХ", COOL: "КРУТ", WILL: "ВОЛЯ", LUCK: "УДЧ", MOVE: "СКО", BODY: "ТЕЛО", EMP: "ЭМП" };
function nativeSkillKey(value) {
  return String(value || "").replace(/\s*\(\s*[xх×]\s*2\s*\)\s*$/i, "").trim().toLocaleLowerCase("ru-RU");
}
function mergeNativeRedCharacter(existing, native, derived, roleDefinitions, skillCatalog) {
  const statMap = { INT: "ИНТ", REF: "РЕФ", DEX: "ЛВК", TECH: "ТЕХ", COOL: "КРУТ", WILL: "ВОЛЯ", LUCK: "УДЧ", MOVE: "СКО", BODY: "ТЕЛО", EMP: "ЭМП" };
  const role = roleDefinitions?.[native?.role];
  const roleName = role?.[0] || existing?.role || "Соло";
  const stats = { ...(existing?.stats || {}) };
  for (const [key, sourceKey] of Object.entries(statMap)) {
    const value = Number(native?.stats?.[sourceKey]);
    if (Number.isInteger(value)) stats[key] = Math.max(0, Math.min(20, value));
  }
  const nativeSkills = new Map(Object.entries(native?.skills || {}).map(([name, rank]) => [nativeSkillKey(name), rank]));
  const skills = Object.fromEntries((skillCatalog || []).map((skill) => [skill.name, 0]));
  Object.assign(skills, existing?.skills || {});
  for (const skill of skillCatalog || []) {
    const nativeRank = nativeSkills.get(nativeSkillKey(skill.name));
    if (nativeRank !== undefined && Number.isInteger(Number(nativeRank))) skills[skill.name] = Math.max(0, Math.min(10, Number(nativeRank)));
  }
  const oldSheet = characterSheetData(existing);
  const rank = Number(derived?.ranks?.[native?.role] ?? native?.rank ?? oldSheet.roleAbility.rank ?? 0);
  const armor = {};
  for (const zone of ["body", "head"]) {
    const maximum = Math.max(0, Math.min(30, Number(derived?.gear?.durability?.[zone]) || 0));
    const current = Math.max(0, Math.min(maximum, Number(derived?.gear?.sp?.[zone]) || 0));
    armor[zone] = { current, max: maximum };
  }
  const sheet = {
    ...oldSheet,
    roleAbility: { ...oldSheet.roleAbility, name: role?.[1] || oldSheet.roleAbility.name, rank: Math.max(0, Math.min(10, rank)) },
    improvementPoints: Math.max(0, Math.min(999999, Number(native?.ip) || 0)),
    reputation: Math.max(0, Math.min(9999, Number(native?.reputation) || 0)),
    eddies: Math.max(0, Math.min(99999999, Number(native?.money) || 0)),
  };
  const notes = [native?.notes, native?.path, native?.roots, native?.injuries].filter((value) => typeof value === "string" && value.trim()).join("\n\n");
  return {
    ...(existing || {}),
    name: String(native?.name || existing?.name || "Персонаж").trim().slice(0, 48),
    role: roleName,
    hp: Math.max(0, Number(derived?.current) || 0),
    maxHp: Math.max(1, Number(derived?.hp) || 1),
    humanity: Math.max(0, Math.min(100, Number(derived?.humanity) || 0)),
    luck: Math.max(0, Math.min(10, Number(derived?.luck) || 0)),
    stats,
    skills,
    armor,
    gear: String(native?.gear || "").slice(0, 2000),
    cyberware: String(native?.implants || "").slice(0, 2000),
    biography: String(native?.story || "").slice(0, 4000),
    notes: notes.slice(0, 2000),
    sheet,
    redNative: native,
  };
}
function findSkillDefinition(name) {
  const key = String(name || "").replace(/\s*\(\s*[xх×]\s*2\s*\)\s*$/i, "").trim().toLocaleLowerCase("ru-RU");
  return app.skillCatalog.find((item) => item.name.toLocaleLowerCase("ru-RU") === key) || null;
}
function renderRollSkillOptions() {
  const select = $("roll-skill-name");
  const previous = select.value;
  const grouped = new Map();
  for (const skill of app.skillCatalog) {
    if (!grouped.has(skill.stat)) grouped.set(skill.stat, []);
    grouped.get(skill.stat).push(skill);
  }
  select.innerHTML = [...grouped.entries()].map(([stat, skills]) =>
    `<optgroup label="${STAT_LABELS[stat] || escapeHtml(stat)}">${skills.map((skill) => `<option value="${escapeHtml(skill.name)}">${escapeHtml(skill.name)}${skill.rankCost > 1 ? " · ×2" : ""}</option>`).join("")}</optgroup>`
  ).join("");
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
  else select.value = app.skillCatalog[0]?.name || "";
  updateRollSkillPreview();
}
function updateRollSkillPreview() {
  const definition = findSkillDefinition($("roll-skill-name").value);
  if (!definition) return;
  const character = app.session?.character;
  const hasSavedRanks = Boolean(character?.skills && Object.prototype.hasOwnProperty.call(character.skills, definition.name));
  const rank = hasSavedRanks ? Number(character.skills[definition.name]) : Number($("roll-skill").value || 0);
  const statValue = character?.stats?.[definition.stat] ?? 5;
  $("roll-stat-key").value = definition.stat;
  $("roll-stat-key").disabled = true;
  $("roll-skill").value = rank;
  $("roll-skill").readOnly = hasSavedRanks;
  $("roll-stat-value").textContent = `Ранг навыка: ${rank} · ${STAT_LABELS[definition.stat] || definition.stat}: ${statValue}${hasSavedRanks ? " · из листа" : " · введи вручную"}`;
}

function showToast(message, isError = false) {
  const toast = $("toast");
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.classList.add("show");
  window.clearTimeout(app.lastToast);
  app.lastToast = window.setTimeout(() => toast.classList.remove("show"), 3000);
}
async function api(url, options = {}) {
  const timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : 15000;
  const controller = new AbortController();
  const externalSignal = options.signal;
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener("abort", () => controller.abort(), { once: true });
  }
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  const requestOptions = { ...options, signal: controller.signal, headers: { "Content-Type": "application/json", ...(options.headers || {}) } };
  delete requestOptions.timeoutMs;
  try {
    const response = await fetch(url, requestOptions);
    let body = {};
    try { body = await response.json(); } catch { /* an empty response is handled below */ }
    if (!response.ok) {
      const error = new Error(body.error || `Ошибка сервера (${response.status})`);
      error.body = body;
      error.status = response.status;
      throw error;
    }
    return body;
  } catch (error) {
    if (error?.body) throw error;
    const isGmRequest = /\/api\/session\/(?:turn|retry|roll|combat\/attack)$/.test(url);
    const message = error?.name === "AbortError"
      ? isGmRequest
        ? "ИИ-мастер отвечает дольше обычного. Не отправляй ход повторно — результат проверяется и сохранится автоматически."
        : "Сервер отвечает слишком долго. Проверь соединение и повтори действие."
      : isGmRequest
        ? "Соединение с сервером прервалось. Ход мог сохраниться — не отправляй его повторно, сначала обнови состояние игры."
        : "Не удалось связаться с сервером. Проверь, что игра запущена, и повтори действие.";
    const wrapped = new Error(message);
    wrapped.network = true;
    wrapped.cause = error;
    wrapped.status = 0;
    throw wrapped;
  } finally {
    window.clearTimeout(timer);
  }
}
function scrollSceneToLatest() {
  if (app.activeView !== "scene") return;
  const focusLatest = () => {
    const feed = $("scene-feed");
    if (feed) feed.scrollTop = feed.scrollHeight;
    const target = document.querySelector(".scene-dock") || feed || $("scene-section");
    target?.scrollIntoView?.({ block: "end", inline: "nearest", behavior: "instant" });
    if (feed) feed.scrollTop = feed.scrollHeight;
    const scroller = document.scrollingElement;
    if (scroller) {
      const maxTop = Math.max(0, scroller.scrollHeight - window.innerHeight);
      if (window.scrollY < maxTop) window.scrollTo({ top: maxTop, behavior: "instant" });
    }
  };
  focusLatest();
  window.requestAnimationFrame(focusLatest);
  window.setTimeout(focusLatest, 60);
}
function pendingActionInfo(session = app.session) {
  const events = Array.isArray(session?.events) ? session.events : [];
  const answered = new Set(events.filter((event) => event.kind === "gm").map((event) => event.replyTo).filter(Boolean));
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (event.kind !== "action" || answered.has(event.id)) continue;
    const previous = [...events.slice(0, index)].reverse().find((item) => ["action", "gm", "roll"].includes(item.kind));
    return {
      event,
      fromRoll: previous?.kind === "roll" && String(event.text || "").startsWith("Результат запрошенной проверки"),
    };
  }
  return null;
}
async function refreshSessionFromServer() {
  const result = await api("/api/session", { timeoutMs: SESSION_REFRESH_TIMEOUT_MS });
  app.ai = result.ai || app.ai;
  if (result.session) {
    app.session = result.session;
    renderSession();
  }
  return result;
}
async function recoverGmAfterNetworkIssue() {
  if (!app.session) return false;
  app.turnNotice = "Проверяю сохранённый ход…";
  renderSession();
  try {
    await refreshSessionFromServer();
    if (pendingActionInfo(app.session)) {
      app.turnNotice = "ИИ-мастер ещё готовит ответ. Нажми «Продолжить сцену», чтобы запросить его снова.";
      renderSession();
    }
    return true;
  } catch {
    app.turnNotice = "Ход мог сохраниться. Нажми «Продолжить сцену», чтобы проверить ответ ИИ-мастера.";
    renderSession();
    return false;
  }
}
function setActiveView(view) {
  const validViews = new Set(["scene", "character", "tracker", "journal", "roll"]);
  if (!validViews.has(view)) return;
  app.activeView = view;
  document.querySelectorAll("[data-page]").forEach((page) => { page.hidden = page.dataset.page !== view; });
  document.querySelectorAll("[data-view]").forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  const activeButton = document.querySelector(`[data-view="${view}"]`);
  const nav = activeButton?.closest(".nav-rail");
  if (nav && nav.scrollWidth > nav.clientWidth && window.matchMedia("(max-width: 700px)").matches) {
    const navRect = nav.getBoundingClientRect();
    const buttonRect = activeButton.getBoundingClientRect();
    nav.scrollLeft += buttonRect.left - navRect.left - (nav.clientWidth - buttonRect.width) / 2;
  }
  if (view === "scene") scrollSceneToLatest();
}
function showSession(session) {
  app.session = session;
  $("solo-start").hidden = true;
  $("solo-game").hidden = false;
  if (!app.activeView) setActiveView("scene");
  renderSession();
}
function showStart() {
  app.session = null;
  app.activeView = null;
  $("solo-game").hidden = true;
  $("solo-start").hidden = false;
}
function statusText(ai) {
  if (ai?.configured) return `ПОДКЛЮЧЁН · ${ai.model}`;
  return "НЕ НАСТРОЕН";
}
function renderAIStatus() {
  const ai = app.ai || { configured: false };
  $("start-ai-message").textContent = ai.message || "Провайдер не настроен.";
  $("start-ai-short").textContent = statusText(ai);
  $("provider-status").textContent = statusText(ai);
  $("provider-copy").textContent = ai.configured
    ? `Подключена модель ${ai.model}. Запросы к ведущему отправляются с сервера.`
    : "Ответы не имитируются. Запусти игру через launch_with_hermes.py, чтобы подключить модель Hermes.";
  $("start-ai-message").classList.toggle("is-ready", Boolean(ai.configured));
}
function timeLabel(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "--:--";
  return date.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}
function eventType(kind) {
  return ({ action: "ТВОЁ ДЕЙСТВИЕ", gm: "ИИ-МАСТЕР", roll: "БРОСОК", system: "СИСТЕМА", combat: "СОСТОЯНИЕ" })[kind] || "ЗАПИСЬ";
}
function renderEvents(events = []) {
  const list = $("event-list");
  $("event-count").textContent = String(events.length);
  if (!events.length) {
    list.innerHTML = '<div class="empty-events">Первая запись появится после начала игры.</div>';
    return;
  }
  list.innerHTML = [...events].slice(-100).reverse().map((event) => {
    const text = event.kind === "roll"
      ? `${escapeHtml(event.label)}: <b>${event.total}</b> против СЛ ${event.target} — ${event.success ? "успех" : "неудача"}. <span class="roll-badges"><b>d10 ${event.firstDie}${event.extraDie ? ` + ${event.extraDie}` : ""}</b><b>${event.stat}+${event.skill}</b></span>`
      : escapeHtml(event.text || "").replace(/\n/g, "<br>");
    return `<article class="event-row kind-${escapeHtml(event.kind)}"><time class="event-time">${timeLabel(event.at)}</time><div><span class="event-actor">${escapeHtml(event.actor)}</span><span class="event-type">${eventType(event.kind)}</span></div><div class="event-text">${text}</div></article>`;
  }).join("");
}
function renderSceneFeed(events = []) {
  const feed = $("scene-feed");
  const visible = events.filter((event) => ["action", "gm", "roll", "combat"].includes(event.kind)).slice(-12);
  if (!visible.length) {
    feed.innerHTML = '<div class="scene-empty">Здесь появятся твои действия, ответы ИИ-мастера и важные изменения сцены.</div>';
    scrollSceneToLatest();
    return;
  }
  feed.innerHTML = visible.map((event) => {
    const text = event.kind === "roll"
      ? `${escapeHtml(event.label)} · итог <b>${event.total}</b> против СЛ ${event.target} — ${event.success ? "успех" : "неудача"}`
      : escapeHtml(event.text || "").replace(/\n/g, "<br>");
    return `<article class="scene-entry scene-entry-${escapeHtml(event.kind)}"><div class="scene-entry-meta"><span>${eventType(event.kind)}</span><time>${timeLabel(event.at)}</time></div><div class="scene-entry-text">${text}</div></article>`;
  }).join("");
  feed.scrollTop = feed.scrollHeight;
  scrollSceneToLatest();
}
function pendingRollRequest(session = app.session) {
  for (const event of [...(session?.events || [])].reverse()) {
    if (event.kind === "action" || event.kind === "roll") return null;
    if (event.kind === "gm") return event.rollRequest || null;
  }
  return null;
}
function renderPendingRoll() {
  const request = pendingRollRequest();
  const banner = $("roll-pending");
  const button = $("roll-submit");
  const skillSelect = $("roll-skill-name");
  const statSelect = $("roll-stat-key");
  if (!request) {
    banner.hidden = true;
    banner.textContent = "";
    skillSelect.disabled = false;
    statSelect.disabled = false;
    $("roll-target").disabled = false;
    button.innerHTML = '<span aria-hidden="true">◈</span> Бросить и записать';
    updateRollSkillPreview();
    return;
  }
  const definition = findSkillDefinition(request.skill);
  const skillName = definition?.name || request.skill;
  if (![...skillSelect.options].some((option) => option.value === skillName)) {
    skillSelect.add(new Option(skillName, skillName));
  }
  skillSelect.value = skillName;
  statSelect.value = definition?.stat || request.stat;
  $("roll-target").value = request.target;
  if (definition) updateRollSkillPreview();
  else {
    $("roll-skill").readOnly = false;
    $("roll-stat-value").textContent = `Ранг навыка введи вручную · ${STAT_LABELS[request.stat] || request.stat}: ${app.session?.character?.stats?.[request.stat] ?? 5}`;
  }
  skillSelect.disabled = true;
  statSelect.disabled = true;
  $("roll-target").disabled = true;
  const hasSavedRanks = Boolean(definition && app.session?.character?.skills && Object.prototype.hasOwnProperty.call(app.session.character.skills, definition.name));
  const rankHint = hasSavedRanks ? "Ранг взят из листа." : "Ранг не сохранён в листе — проверь или введи его вручную.";
  banner.textContent = `ИИ-мастер ждёт проверку «${skillName}» · ${STAT_LABELS[statSelect.value] || statSelect.value} · СЛ ${request.target}. ${rankHint} После броска результат уйдёт ему автоматически.`;
  banner.hidden = false;
  button.textContent = "Бросить и передать ИИ-мастеру";
}
function woundStateInfo(hp, maxHp) {
  if (hp <= 0) return { label: "Смертельное ранение", className: "wound-mortal" };
  if (hp >= maxHp) return { label: "Невредим", className: "" };
  if (hp < Math.ceil(maxHp / 2)) return { label: "Тяжёлое ранение", className: "wound-heavy" };
  return { label: "Лёгкое ранение", className: "wound-light" };
}
function emptyCharacterSheet() {
  return {
    identity: { alias: "", age: null },
    roleAbility: { name: "", rank: 0, notes: "" },
    improvementPoints: 0,
    reputation: 0,
    eddies: 0,
    housing: { type: "", lifestyle: "", monthlyCost: 0 },
    deathSaveAttempts: 0,
    criticalInjuries: [],
    addictions: [],
    weapons: [],
    gearItems: [],
    cyberwareItems: [],
    lifepath: {
      culture: "", personality: "", clothing: "", value: "", person: "", possession: "",
      family: "", childhood: "", crisis: "", goals: "", friends: "", romance: "", enemies: "",
    },
  };
}
function characterSheetData(character) {
  const defaults = emptyCharacterSheet();
  const saved = character?.sheet || {};
  return {
    ...defaults,
    ...saved,
    identity: { ...defaults.identity, ...(saved.identity || {}) },
    roleAbility: { ...defaults.roleAbility, ...(saved.roleAbility || {}) },
    housing: { ...defaults.housing, ...(saved.housing || {}) },
    lifepath: { ...defaults.lifepath, ...(saved.lifepath || {}) },
    criticalInjuries: Array.isArray(saved.criticalInjuries) ? saved.criticalInjuries : [],
    addictions: Array.isArray(saved.addictions) ? saved.addictions : [],
    weapons: Array.isArray(saved.weapons) ? saved.weapons : [],
    gearItems: Array.isArray(saved.gearItems) ? saved.gearItems : [],
    cyberwareItems: Array.isArray(saved.cyberwareItems) ? saved.cyberwareItems : [],
  };
}
function exportCampaignPayload(session) {
  if (!session || typeof session !== "object" || Array.isArray(session)) {
    throw new Error("Нет данных кампании для экспорта");
  }
  return {
    format: "night-city-campaign",
    version: 1,
    exportedAt: new Date().toISOString(),
    session: JSON.parse(JSON.stringify(session)),
  };
}
function parseCampaignBackup(text) {
  let parsed;
  try { parsed = JSON.parse(String(text)); }
  catch { throw new Error("Файл резервной копии не содержит корректный JSON"); }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || parsed.format !== "night-city-campaign") {
    throw new Error("Формат резервной копии кампании не распознан");
  }
  if (parsed.version !== 1) throw new Error("Версия резервной копии кампании не поддерживается");
  const session = parsed.session;
  if (!session || typeof session !== "object" || Array.isArray(session)
      || typeof session.campaignName !== "string" || !session.campaignName.trim()
      || typeof session.playerName !== "string" || !session.playerName.trim()
      || !session.scene || typeof session.scene !== "object" || Array.isArray(session.scene)
      || !Array.isArray(session.events)) {
    throw new Error("В JSON нет корректного состояния кампании");
  }
  return JSON.parse(JSON.stringify(parsed));
}
function downloadCampaignBackup() {
  if (!app.session) return showToast("Сначала открой кампанию.", true);
  const payload = exportCampaignPayload(app.session);
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${String(app.session.campaignName || "night-city-campaign").replace(/[^\p{L}\p{N}_-]+/gu, "_")}.night-city-campaign.json`;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  showToast("Резервная копия кампании скачана.");
}
async function restoreCampaignBackup(file) {
  if (!file) return;
  try {
    const backup = parseCampaignBackup(await file.text());
    if (!window.confirm("Восстановление заменит кампанию с тем же ID целиком: персонажа, сцены, журнал, бой, трекер и библиотеку NPC (если ID совпадает — это замена, а не копия). Продолжить?")) return;
    const result = await api("/api/session/backup/restore", { method: "POST", body: JSON.stringify(backup) });
    app.session = result.session;
    renderSession();
    $("campaign-backup-dialog").close();
    showToast("Кампания восстановлена из резервной копии.");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    $("campaign-backup-file").value = "";
  }
}
function exportCharacterPayload(character) {
  if (!character || typeof character !== "object" || Array.isArray(character)) {
    throw new Error("В листе нет данных для экспорта");
  }
  return {
    format: "cyberpunk-red-character",
    version: 1,
    character: JSON.parse(JSON.stringify(character)),
  };
}
function parseCharacterImport(text) {
  let parsed;
  try { parsed = JSON.parse(String(text)); }
  catch { throw new Error("Файл не содержит корректный JSON"); }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Формат файла персонажа не распознан");
  }
  let character = parsed;
  if (Object.prototype.hasOwnProperty.call(parsed, "format")) {
    if (parsed.format !== "cyberpunk-red-character") throw new Error("Формат файла персонажа не распознан");
    if (parsed.version !== 1) throw new Error("Версия резервной копии не поддерживается");
    character = parsed.character;
  }
  if (!character || typeof character !== "object" || Array.isArray(character) || !String(character.name || "").trim() || !String(character.role || "").trim()) {
    throw new Error("В JSON нет корректного листа персонажа (имя и роль обязательны)");
  }
  return JSON.parse(JSON.stringify(character));
}
function downloadCharacterBackup() {
  if (!app.session?.character) return showToast("Сначала создай персонажа.", true);
  const payload = exportCharacterPayload(app.session.character);
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${String(app.session.character.name || "character").replace(/[^\p{L}\p{N}_-]+/gu, "_")}.cyberpunk-character.json`;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  showToast("Резервная копия персонажа скачана.");
}
async function importCharacterBackup(file) {
  if (!file) return;
  try {
    const imported = parseCharacterImport(await file.text());
    if (app.session?.character && !window.confirm("Заменить текущий лист данными из файла? Кампания и её события останутся без изменений.")) return;
    const result = await api("/api/session/character", { method: "POST", body: JSON.stringify({ character: imported }) });
    app.session = result.session;
    renderSession();
    showToast("Лист персонажа импортирован. История кампании сохранена.");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    $("character-import-file").value = "";
  }
}
function renderSheetList(items, emptyText, renderItem = (item) => `<li>${escapeHtml(item)}</li>`) {
  if (!items.length) return `<p class="sheet-empty">${escapeHtml(emptyText)}</p>`;
  return `<ul class="sheet-list">${items.map((item, index) => renderItem(item, index)).join("")}</ul>`;
}
function mountCharacterSheetLayout(sheet) {
  const panel = $("character-section");
  if (!panel || panel.querySelector(".character-record-layout")) return;
  const layout = document.createElement("div");
  layout.className = "character-record-layout";
  const dossier = document.createElement("aside");
  dossier.className = "character-dossier";
  dossier.setAttribute("aria-label", "Сводка и состояние персонажа");
  const details = document.createElement("div");
  details.className = "character-details";
  panel.querySelector(".panel-heading").insertAdjacentElement("afterend", layout);
  layout.append(dossier, details);
  [$("character-summary"), $("combat-state"), $("create-character"), $("edit-character"), panel.querySelector(":scope > .panel-note")]
    .filter(Boolean)
    .forEach((element) => dossier.appendChild(element));
  details.appendChild(sheet);
}
function ensureCharacterFullSheet() {
  let sheet = $("character-full-sheet");
  if (sheet) {
    mountCharacterSheetLayout(sheet);
    return sheet;
  }
  sheet = document.createElement("section");
  sheet.id = "character-full-sheet";
  sheet.className = "character-full-sheet";
  sheet.hidden = true;
  sheet.innerHTML = `<div class="sheet-section-head"><div><span class="panel-kicker">ПОЛНЫЙ ЛИСТ</span><h3>Карточка персонажа</h3></div><div class="sheet-head-actions"><button class="button button-quiet sheet-transfer-button" type="button" data-export-character>Экспорт JSON</button><button class="button button-quiet sheet-transfer-button" type="button" data-import-character>Импорт JSON</button><input id="character-import-file" type="file" accept="application/json,.json" hidden><button class="button button-primary sheet-edit-button" type="button" data-open-character-editor>Редактировать</button></div></div>
    <div class="sheet-tabs" role="tablist" aria-label="Разделы листа персонажа">
      <button type="button" role="tab" id="sheet-tab-overview" data-sheet-tab-button="overview" aria-selected="true" aria-controls="sheet-page-overview" tabindex="0">Обзор</button>
      <button type="button" role="tab" id="sheet-tab-skills" data-sheet-tab-button="skills" aria-selected="false" aria-controls="sheet-page-skills" tabindex="-1">Навыки</button>
      <button type="button" role="tab" id="sheet-tab-gear" data-sheet-tab-button="gear" aria-selected="false" aria-controls="sheet-page-gear" tabindex="-1">Снаряжение</button>
      <button type="button" role="tab" id="sheet-tab-story" data-sheet-tab-button="story" aria-selected="false" aria-controls="sheet-page-story" tabindex="-1">История</button>
    </div>
    <section class="sheet-page" id="sheet-page-overview" role="tabpanel" aria-labelledby="sheet-tab-overview" tabindex="0" data-sheet-page="overview">
      <div id="character-sheet-overview" class="character-sheet-overview"></div>
      <div id="character-sheet-condition" class="sheet-condition"></div>
      <div class="sheet-two-columns"><section class="character-sheet-block"><h3>Критические травмы</h3><div id="character-sheet-injuries"></div></section><section class="character-sheet-block"><h3>Зависимости</h3><div id="character-sheet-addictions"></div></section></div>
    </section>
    <section class="sheet-page" id="sheet-page-skills" role="tabpanel" aria-labelledby="sheet-tab-skills" tabindex="0" data-sheet-page="skills" hidden>
      <div class="sheet-page-heading"><div><span class="panel-kicker">ПРОВЕРКИ</span><h3>Навыки <span id="sheet-skill-count" class="sheet-count"></span></h3></div><span>Нажми навык, чтобы перейти к броску</span></div>
      <label class="sheet-skill-search-label" for="sheet-skill-filter">Поиск навыка</label><input id="sheet-skill-filter" type="search" placeholder="Например, Скрытность"><div id="character-skills-sheet" class="character-skills-sheet"></div>
    </section>
    <section class="sheet-page" id="sheet-page-gear" role="tabpanel" aria-labelledby="sheet-tab-gear" tabindex="0" data-sheet-page="gear" hidden><div id="character-sheet-equipment"></div></section>
    <section class="sheet-page" id="sheet-page-story" role="tabpanel" aria-labelledby="sheet-tab-story" tabindex="0" data-sheet-page="story" hidden><div id="character-sheet-story"></div></section>`;
  mountCharacterSheetLayout(sheet);
  $("sheet-skill-filter").addEventListener("input", filterCharacterSheetSkills);
  $("character-import-file").addEventListener("change", (event) => importCharacterBackup(event.target.files?.[0]));
  sheet.addEventListener("keydown", handleCharacterSheetTabKeys);
  sheet.addEventListener("click", (event) => {
    const tab = event.target.closest("[data-sheet-tab-button]");
    if (tab) {
      selectCharacterSheetTab(sheet, tab.dataset.sheetTabButton);
      return;
    }
    if (event.target.closest("[data-export-character]")) {
      downloadCharacterBackup();
      return;
    }
    if (event.target.closest("[data-import-character]")) {
      $("character-import-file").click();
      return;
    }
    if (event.target.closest("[data-open-character-editor]")) {
      openCharacterDialog();
      return;
    }
    if (event.target.closest("[data-open-armor]")) {
      openArmorDialog();
      return;
    }
    const fireButton = event.target.closest("[data-fire-weapon]");
    if (fireButton) {
      openWeaponAttack(Number(fireButton.dataset.fireWeapon));
      return;
    }
    const button = event.target.closest("[data-sheet-skill]");
    if (!button) return;
    $("roll-skill-name").value = button.dataset.sheetSkill;
    $("roll-skill-name").dispatchEvent(new Event("change", { bubbles: true }));
    setActiveView("roll");
  });
  return sheet;
}
function selectCharacterSheetTab(sheet, tab, { focus = false } = {}) {
  const tabs = ["overview", "skills", "gear", "story"];
  if (!tabs.includes(tab)) return;
  sheet.dataset.activeSheetTab = tab;
  sheet.querySelectorAll("[data-sheet-tab-button]").forEach((button) => {
    const selected = button.dataset.sheetTabButton === tab;
    button.setAttribute("aria-selected", String(selected));
    button.setAttribute("tabindex", selected ? "0" : "-1");
    if (selected && focus) button.focus();
  });
  sheet.querySelectorAll("[data-sheet-page]").forEach((page) => {
    page.hidden = page.dataset.sheetPage !== tab;
  });
}
function handleCharacterSheetTabKeys(event) {
  const tab = event.target.closest("[data-sheet-tab-button]");
  if (!tab) return;
  const order = ["overview", "skills", "gear", "story"];
  const index = order.indexOf(tab.dataset.sheetTabButton);
  if (index < 0) return;
  let next = null;
  if (event.key === "ArrowRight") next = order[(index + 1) % order.length];
  else if (event.key === "ArrowLeft") next = order[(index - 1 + order.length) % order.length];
  else if (event.key === "Home") next = order[0];
  else if (event.key === "End") next = order[order.length - 1];
  if (!next) return;
  event.preventDefault();
  selectCharacterSheetTab(event.currentTarget, next, { focus: true });
}
function filterCharacterSheetSkills() {
  const query = $("sheet-skill-filter")?.value.trim().toLocaleLowerCase("ru-RU") || "";
  let visible = 0;
  document.querySelectorAll(".sheet-skill-row").forEach((row) => {
    const show = row.dataset.skillSearch.includes(query);
    row.hidden = !show;
    if (show) visible += 1;
  });
  const counter = $("sheet-skill-count");
  if (counter) counter.textContent = query ? `${visible} из ${app.skillCatalog.length}` : `${app.skillCatalog.length} навыков`;
}
function renderCharacterFullSheet(character) {
  const sheet = ensureCharacterFullSheet();
  sheet.hidden = !character;
  if (!character) return;
  const data = characterSheetData(character);
  $("character-skills-sheet").innerHTML = app.skillCatalog.map((skill) => {
    const rank = Number(character.skills?.[skill.name] || 0);
    const stat = Number(character.stats?.[skill.stat] ?? 5);
    return `<button type="button" class="sheet-skill-row" data-skill-search="${escapeHtml(skill.name.toLocaleLowerCase("ru-RU"))}" data-sheet-skill="${escapeHtml(skill.name)}"><span class="sheet-skill-name">${escapeHtml(skill.name)}${skill.rankCost > 1 ? '<small class="skill-cost">×2</small>' : ""}<small>${STAT_LABELS[skill.stat] || escapeHtml(skill.stat)} ${stat} + навык ${rank}</small></span><b class="sheet-skill-rank">${stat + rank}</b><span class="sheet-skill-action">Бросок →</span></button>`;
  }).join("");
  $("sheet-skill-count").textContent = `${app.skillCatalog.length} навыков`;
  $("sheet-skill-filter").value = "";
  filterCharacterSheetSkills();
  const identity = data.identity;
  const roleAbility = data.roleAbility;
  const housing = data.housing;
  const armor = character.armor || { body: { current: 0, max: 0 }, head: { current: 0, max: 0 } };
  const wound = woundStateInfo(Number(character.hp), Number(character.maxHp));
  $("character-sheet-overview").innerHTML = `<div class="sheet-profile"><div><span>ПЕРСОНАЖ / ПСЕВДОНИМ</span><b>${escapeHtml(character.name)}${identity.alias ? ` · ${escapeHtml(identity.alias)}` : ""}</b></div><div><span>ВОЗРАСТ</span><b>${identity.age ? `${escapeHtml(identity.age)} лет` : "—"}</b></div><div><span>РОЛЬ / СПОСОБНОСТЬ</span><b>${escapeHtml(character.role)} · ${escapeHtml(roleAbility.name || "Не указана")} · ранг ${escapeHtml(roleAbility.rank)}</b></div></div><div class="sheet-ledger"><div><span>ЭДДИ</span><b>${escapeHtml(data.eddies)}</b></div><div><span>РЕПУТАЦИЯ</span><b>${escapeHtml(data.reputation)}</b></div><div><span>ОУ</span><b>${escapeHtml(data.improvementPoints)}</b></div><div><span>СПАСБРОСКИ</span><b>${escapeHtml(data.deathSaveAttempts)} / 10</b></div></div>${roleAbility.notes ? `<p class="sheet-role-notes">${escapeHtml(roleAbility.notes)}</p>` : ""}`;
  $("character-sheet-condition").innerHTML = `<div class="sheet-condition-head"><div><span class="panel-kicker">СОСТОЯНИЕ</span><strong class="wound-badge ${wound.className}">${wound.label}</strong></div><button class="button button-quiet" type="button" data-open-armor>ОС брони</button></div><div class="sheet-condition-grid"><div><span>ПЗ</span><b>${escapeHtml(character.hp)} / ${escapeHtml(character.maxHp)}</b><small>Порог тяжёлого ранения: ниже ${Math.ceil(Number(character.maxHp) / 2)} ПЗ</small></div><div><span>ЧЕЛ</span><b>${escapeHtml(character.humanity)}</b><small>Удача ${escapeHtml(character.luck)} · спасбросок ТЕЛО ${escapeHtml(character.stats?.BODY ?? 5)}</small></div><div><span>БРОНЯ ТЕЛА</span><b>${escapeHtml(armor.body?.current ?? 0)} / ${escapeHtml(armor.body?.max ?? 0)} ОС</b><small>Текущая / максимальная</small></div><div><span>БРОНЯ ГОЛОВЫ</span><b>${escapeHtml(armor.head?.current ?? 0)} / ${escapeHtml(armor.head?.max ?? 0)} ОС</b><small>Текущая / максимальная</small></div><div><span>ЖИЛЬЁ</span><b>${escapeHtml(housing.type || "Не указано")}</b><small>${escapeHtml(housing.lifestyle || "Образ жизни не указан")} · ${escapeHtml(housing.monthlyCost)} эдди / месяц</small></div></div>`;
  $("character-sheet-injuries").innerHTML = renderSheetList(data.criticalInjuries, "Травмы пока не отмечены.");
  $("character-sheet-addictions").innerHTML = renderSheetList(data.addictions, "Зависимости пока не отмечены.");
  const weaponRows = renderSheetList(data.weapons, "Оружие пока не записано.", (item, index) => {
    const definition = findSkillDefinition(item.skill);
    const check = definition ? `<button type="button" class="text-action" data-sheet-skill="${escapeHtml(definition.name)}">Проверка навыка →</button><button type="button" class="button button-quiet weapon-attack-button" data-fire-weapon="${index}">Атака по СЛ…</button>` : "";
    return `<li class="sheet-item-row"><div><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.type || "Оружие")} · ${escapeHtml(item.skill || "Навык не указан")}</small></div><span>${escapeHtml(item.damage || "—")}</span><span>${escapeHtml(item.ammo ?? 0)} / ${escapeHtml(item.capacity ?? 0)} патр.</span><small>ROF ${escapeHtml(item.rof ?? 1)} · ${escapeHtml(item.hands ?? 1)} рука</small>${check}${item.notes ? `<p>${escapeHtml(item.notes)}</p>` : ""}</li>`;
  });
  const gearRows = renderSheetList(data.gearItems, "Предметы пока не записаны.", (item) => `<li class="sheet-item-row"><div><b>${escapeHtml(item.name)}</b><small>Количество: ${escapeHtml(item.quantity ?? 1)}</small></div>${item.notes ? `<p>${escapeHtml(item.notes)}</p>` : ""}</li>`);
  const cyberwareRows = renderSheetList(data.cyberwareItems, "Импланты пока не записаны.", (item) => `<li class="sheet-item-row"><div><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.slot || "Слот не указан")} · ${escapeHtml(item.category || "Категория не указана")}</small></div><span>ЧЕЛ: ${escapeHtml(item.humanityCost || "—")}</span>${item.notes ? `<p>${escapeHtml(item.notes)}</p>` : ""}</li>`);
  const lifePathLabels = {
    culture: "Культурные корни", personality: "Личность", clothing: "Стиль одежды", value: "Главная ценность",
    person: "Самый важный человек", possession: "Самая ценная вещь", family: "Семья", childhood: "Детство",
    crisis: "Семейный кризис", goals: "Цели", friends: "Друзья", romance: "Трагическая любовь", enemies: "Враги",
  };
  const lifePathRows = Object.entries(lifePathLabels).map(([key, label]) => `<div class="lifepath-entry"><span>${label}</span><b>${escapeHtml(data.lifepath[key] || "—")}</b></div>`).join("");
  $("character-sheet-equipment").innerHTML = `<details class="sheet-details" open><summary>Оружие</summary>${weaponRows}</details><details class="sheet-details" open><summary>Снаряжение</summary>${gearRows}${character.gear ? `<p class="sheet-legacy-note"><b>Старые заметки:</b> ${escapeHtml(character.gear)}</p>` : ""}</details><details class="sheet-details" open><summary>Киберимпланты</summary>${cyberwareRows}${character.cyberware ? `<p class="sheet-legacy-note"><b>Старые заметки:</b> ${escapeHtml(character.cyberware)}</p>` : ""}</details>`;
  $("character-sheet-story").innerHTML = `<details class="sheet-details" open><summary>Биография</summary><p class="character-sheet-copy">${escapeHtml(character.biography || "Биография пока не заполнена.")}</p></details><details class="sheet-details" open><summary>Жизненный путь</summary><div class="lifepath-grid">${lifePathRows}</div></details><details class="sheet-details" open><summary>Заметки</summary><p class="character-sheet-copy">${escapeHtml(character.notes || "Заметок пока нет.")}</p></details>`;
  selectCharacterSheetTab(sheet, sheet.dataset.activeSheetTab || "overview");
}
function renderCharacter(character) {
  const summary = $("character-summary");
  const hasCharacter = Boolean(character);
  $("combat-state").hidden = !hasCharacter;
  $("create-character").hidden = hasCharacter;
  $("edit-character").hidden = !hasCharacter;
  $("no-character-hint").hidden = hasCharacter;
  $("action-text").disabled = !hasCharacter || app.busy;
  $("send-turn").disabled = !hasCharacter || app.busy;
  $("roll-form").querySelectorAll("input,select,button").forEach((control) => { control.disabled = !hasCharacter || app.busy; });
  $("combat-state").querySelectorAll("input,select,button").forEach((control) => { control.disabled = !hasCharacter || app.busy; });
  if (!hasCharacter) {
    summary.innerHTML = '<div class="character-empty"><span class="empty-mark">—</span><b>Лист ещё не создан</b><small>Без персонажа ИИ-мастер не начнёт сцену.</small></div>';
    renderCharacterFullSheet(null);
    return;
  }
  const statLabels = STAT_LABELS;
  const stats = Object.entries(character.stats || {}).map(([key, value]) => `<div class="character-stat"><span>${statLabels[key] || escapeHtml(key)}</span><b>${escapeHtml(value)}</b></div>`).join("");
  const trainedSkills = app.skillCatalog.filter((skill) => Number(character.skills?.[skill.name] || 0) > 0);
  const skillList = trainedSkills.slice(0, 7).map((skill) => `${escapeHtml(skill.name)} ${escapeHtml(character.skills[skill.name])}`).join(" · ");
  const moreSkills = Math.max(0, trainedSkills.length - 7);
  const skillText = trainedSkills.length
    ? `${skillList}${moreSkills ? ` · +${moreSkills}` : ""}`
    : character.skills ? "Ранги не распределены — открой редактор листа." : "Ранги старого листа не сохранены — проверь перед броском.";
  const hp = Math.max(0, Math.min(100, Math.round((character.hp / Math.max(character.maxHp, 1)) * 100)));
  const humanity = Math.max(0, Math.min(100, Math.round(character.humanity)));
  summary.innerHTML = `<div class="solo-character-name">${escapeHtml(character.name)}</div><div class="solo-character-role">${escapeHtml(character.role)} <span>·</span> ${escapeHtml(app.session.playerName)}</div><div class="character-meters"><div><span>ПЗ ${escapeHtml(character.hp)}/${escapeHtml(character.maxHp)}</span><div class="bar-track"><i style="width:${escapeHtml(hp)}%"></i></div></div><div><span>ЧЕЛ ${escapeHtml(character.humanity)}</span><div class="bar-track"><i style="width:${escapeHtml(humanity)}%;background:#66c4c6"></i></div></div></div><div class="character-stats">${stats}</div><div class="character-foot">УДАЧА <b>${escapeHtml(character.luck)}</b></div><div class="character-skill-summary"><span>НАВЫКИ · ${escapeHtml(trainedSkills.length)}/${escapeHtml(app.skillCatalog.length)}</span><p>${escapeHtml(skillText)}</p></div>`;
  renderCharacterFullSheet(character);
  const wound = woundStateInfo(Number(character.hp), Number(character.maxHp));
  const woundBadge = $("combat-wound-state");
  woundBadge.textContent = wound.label;
  woundBadge.className = `wound-badge ${wound.className}`.trim();
  const armor = character.armor || { body: { current: 0, max: 0 }, head: { current: 0, max: 0 } };
  $("armor-body-status").textContent = `${armor.body?.current ?? 0} / ${armor.body?.max ?? 0}`;
  $("armor-head-status").textContent = `${armor.head?.current ?? 0} / ${armor.head?.max ?? 0}`;
  updateRollSkillPreview();
}
function renderPhaseTrack(lifecycle = app.session?.lifecycle) {
  const container = $("phase-track");
  if (!container) return;
  const order = ["hook", "investigation", "climax", "resolution"];
  const current = order.indexOf(lifecycle?.phase || "hook");
  container.innerHTML = order.map((phase, index) => {
    const cls = index < current ? "is-done" : index === current ? "is-current" : "";
    return `<span class="phase-step ${cls}">${CAMPAIGN_PHASE_LABEL[phase]}</span>`;
  }).join("");
}
function renderGmMemory(session = app.session) {
  const list = $("gm-memory-list");
  const empty = $("gm-memory-empty");
  if (!list || !empty) return;
  const facts = Array.isArray(session?.memory?.facts) ? session.memory.facts : [];
  list.innerHTML = facts.map((fact) => `<li>${escapeHtml(fact)}</li>`).join("");
  list.hidden = facts.length === 0;
  empty.hidden = facts.length > 0;
}
function renderRulesDigest() {
  const body = $("rules-body");
  if (!body) return;
  const sections = app.rulesDigest?.sections || [];
  if (!sections.length) { body.innerHTML = '<p class="panel-note">Справочник пока пуст.</p>'; return; }
  body.innerHTML = sections.map((section, index) => `<section><span class="rule-number">${String(index + 1).padStart(2, "0")}</span><div><h3>${escapeHtml(section.title)}</h3><p>${escapeHtml(section.summary)}</p>${Array.isArray(section.points) && section.points.length ? `<ul>${section.points.map((point) => `<li>${escapeHtml(point)}</li>`).join("")}</ul>` : ""}<small>${escapeHtml(section.pages || "")}</small></div></section>`).join("") + '<div class="rules-caveat">Справочник — краткая выжимка правил. Полные формулировки смотри в «Основной книге правил Cyberpunk RED v1.3».</div>';
}
function campaignMapPoints(session = app.session) {
  const points = session?.tracker?.mapPoints;
  return Array.isArray(points) ? points.filter((point) => point && point.id) : [];
}
function syncCampaignMap() {
  const frame = $("map-frame");
  if (!frame?.contentWindow) return;
  frame.contentWindow.postMessage({
    type: "night-city-campaign-points",
    points: campaignMapPoints().map((point) => ({
      id: point.id,
      name: point.name,
      brief: point.brief || "",
      x: point.x,
      y: point.y,
    })),
  }, window.location.origin);
}
function openMapDialog() {
  const frame = $("map-frame");
  if (frame && !app.mapLoaded) {
    frame.addEventListener("load", syncCampaignMap, { once: true });
    frame.src = "./map/index.html?campaign=1";
    app.mapLoaded = true;
  }
  $("map-dialog").showModal();
  window.setTimeout(syncCampaignMap, 0);
}
function renderTracker(session = app.session) {
  const tracker = session?.tracker || { objective: "Найти памятную куртку", clues: [], contacts: [], mapPoints: [] };
  const lifecycle = session?.lifecycle || { status: "active", phase: "hook", endingSummary: "" };
  const phaseLabel = CAMPAIGN_PHASE_LABEL[lifecycle.phase] || CAMPAIGN_PHASE_LABEL.hook;
  $("tracker-lifecycle").textContent = lifecycle.status === "completed" ? `Завершена · ${phaseLabel}` : `${phaseLabel} · кампания продолжается`;
  $("tracker-ending").textContent = lifecycle.endingSummary ? `Итог: ${lifecycle.endingSummary}` : "";
  $("tracker-ending").hidden = !lifecycle.endingSummary;
  $("tracker-objective").textContent = tracker.objective || "Цель пока не задана.";
  const clues = Array.isArray(tracker.clues) ? tracker.clues : [];
  $("tracker-clues").innerHTML = clues.length
    ? clues.map((clue) => `<li>${escapeHtml(clue)}</li>`).join("")
    : '<li class="tracker-empty">Зацепок пока нет.</li>';
  const contacts = Array.isArray(tracker.contacts) ? tracker.contacts : [];
  $("tracker-contacts").innerHTML = contacts.length
    ? contacts.map((contact) => `<li><span class="tracker-contact-name">${escapeHtml(contact?.name || "Контакт")}</span>${contact?.detail ? ` <span class="tracker-contact-detail">— ${escapeHtml(contact.detail)}</span>` : ""}</li>`).join("")
    : '<li class="tracker-empty">Контактов пока нет.</li>';
  const mapPoints = campaignMapPoints(session);
  $("tracker-map-points").innerHTML = mapPoints.length
    ? mapPoints.map((point) => `<li><span class="tracker-contact-name">${escapeHtml(point.name)}</span>${point.brief ? ` <span class="tracker-contact-detail">— ${escapeHtml(point.brief)}</span>` : ""}</li>`).join("")
    : '<li class="tracker-empty">Места ещё не открыты.</li>';
  renderPhaseTrack(lifecycle);
  renderGmMemory(session);
  const proposals = (session?.events || []).filter((event) => event.kind === "gm" && event.stateProposalStatus === "pending" && event.stateProposal);
  const container = $("tracker-proposals");
  container.hidden = proposals.length === 0;
  if (!proposals.length) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML = `<div class="tracker-proposals-head">НА ПОДТВЕРЖДЕНИЕ · ${proposals.length}</div>${proposals.map((event) => {
    const proposal = event.stateProposal;
    const details = [];
    if (proposal.objective) details.push(`Цель: ${proposal.objective}`);
    if (proposal.addClues?.length) details.push(`Зацепки: ${proposal.addClues.join("; ")}`);
    if (proposal.addContacts?.length) details.push(`Контакты: ${proposal.addContacts.map((contact) => contact.name).join(", ")}`);
    if (proposal.addPlaces?.length) details.push(`Места на карте: ${proposal.addPlaces.join(", ")}`);
    if (proposal.phase) details.push(`Фаза: ${CAMPAIGN_PHASE_LABEL[proposal.phase] || proposal.phase}`);
    if (proposal.ending) details.push(`Финал: ${proposal.ending}`);
    const acceptLabel = proposal.ending ? "Подтвердить финал" : "Принять";
    return `<article class="tracker-proposal"><p>${escapeHtml(details.join(" · ") || "Обновление трекера")}</p><div class="tracker-proposal-actions"><button class="button button-primary" type="button" data-proposal-action="accept" data-proposal-id="${escapeHtml(event.id)}">${acceptLabel}</button><button class="button button-quiet" type="button" data-proposal-action="reject" data-proposal-id="${escapeHtml(event.id)}">Отклонить</button></div></article>`;
  }).join("")}`;
}
function renderInitiative(combat = app.session?.combat) {
  const active = Boolean(combat?.active && Array.isArray(combat.combatants) && combat.combatants.length);
  $("initiative-empty").hidden = active;
  $("initiative-active").hidden = !active;
  $("initiative-open").textContent = active ? "Новая очередь" : "Начать бой";
  if (!active) return;
  const index = Math.max(0, Math.min(Number(combat.turnIndex) || 0, combat.combatants.length - 1));
  const current = combat.combatants[index];
  $("initiative-round").textContent = `РАУНД ${combat.round}`;
  $("initiative-current").textContent = `Сейчас ходит: ${current.name}`;
  $("initiative-order").innerHTML = combat.combatants.map((item, position) => {
    const status = combatantStatusText(item);
    return `<li class="${position === index ? "is-current" : ""}"${position === index ? ' aria-current="step"' : ""}><span class="initiative-number">${position + 1}</span><span class="initiative-name-block"><span>${escapeHtml(item.name)}${item.isPlayer ? ' <small class="initiative-player">ТЫ</small>' : ""}</span>${status ? `<small class="initiative-condition">${escapeHtml(status)}</small>` : ""}</span><span class="initiative-ref">РЕФ ${escapeHtml(item.ref)}</span><strong class="initiative-score">${escapeHtml(item.initiative)}</strong></li>`;
  }).join("");
}
function renderNpcTemplateOptions() {
  const select = $("initiative-template-select");
  const templates = availableNpcTemplates(app.session?.combatLibrary?.npcTemplates);
  select.innerHTML = `<option value="">Выбрать шаблон NPC…</option>${templates.map((template) => `<option value="${escapeHtml(template.id)}">${escapeHtml(template.name)} · РЕФ ${escapeHtml(template.ref)} · ПЗ ${escapeHtml(template.maxHp)}</option>`).join("")}`;
  $("initiative-add-template").disabled = templates.length === 0;
}
function renderEncounterPresetOptions() {
  const select = $("initiative-encounter-select");
  const encounters = app.session?.combatLibrary?.encounters || [];
  select.innerHTML = `<option value="">Выбрать состав…</option>${encounters.map((preset) => `<option value="${escapeHtml(preset.id)}">${escapeHtml(preset.name)} · NPC ${preset.npcs.length}</option>`).join("")}`;
  $("initiative-load-encounter").disabled = encounters.length === 0;
}
function initiativeNpcValuesFromRows() {
  return [...document.querySelectorAll(".initiative-npc-row")].map((row) => ({
    name: row.querySelector(".initiative-npc-name").value.trim(),
    ref: Number(row.querySelector(".initiative-npc-ref").value),
    maxHp: Number(row.querySelector(".initiative-npc-hp").value),
    bodySp: Number(row.querySelector(".initiative-npc-body-sp").value),
    headSp: Number(row.querySelector(".initiative-npc-head-sp").value),
    notes: row.querySelector(".initiative-npc-notes").value.trim(),
  }));
}
function loadEncounterPreset() {
  const presetId = $("initiative-encounter-select").value;
  const preset = (app.session?.combatLibrary?.encounters || []).find((item) => item.id === presetId);
  if (!preset) {
    showToast("Выбери сохранённый состав NPC.", true);
    return;
  }
  const list = $("initiative-npc-list");
  list.innerHTML = "";
  preset.npcs.forEach((npc) => addInitiativeNpc(npc));
  showToast(`Состав «${preset.name}» загружен. Проверь NPC и бросай инициативу.`);
}
async function saveEncounterPreset() {
  const name = $("initiative-encounter-name").value.trim();
  const npcs = initiativeNpcValuesFromRows();
  if (!name) {
    showToast("Укажи название встречи.", true);
    return;
  }
  if (!npcs.length) {
    showToast("Добавь хотя бы одного NPC для встречи.", true);
    return;
  }
  try {
    const result = await api("/api/session/combat/encounter-preset", { method: "POST", body: JSON.stringify({ name, npcs }) });
    app.session = result.session;
    renderEncounterPresetOptions();
    $("initiative-encounter-select").value = result.preset.id;
    $("initiative-encounter-name").value = "";
    showToast(`Встреча «${result.preset.name}» сохранена в кампании.`);
  } catch (error) {
    showToast(error.message, true);
  }
}
function addInitiativeNpc(template = null) {
  const values = npcTemplateValues(template);
  const list = $("initiative-npc-list");
  const row = document.createElement("div");
  row.className = "initiative-npc-row";
  row.innerHTML = '<label class="initiative-npc-name-field">ИМЯ NPC<input class="initiative-npc-name" type="text" maxlength="48" placeholder="Охранник" required></label><div class="initiative-npc-stats"><label>РЕФ<input class="initiative-npc-ref" type="number" min="0" max="20" required></label><label>МАКС ПЗ<input class="initiative-npc-hp" type="number" min="1" max="200" required></label><label>ОС Т<input class="initiative-npc-body-sp" type="number" min="0" max="30" required></label><label>ОС Г<input class="initiative-npc-head-sp" type="number" min="0" max="30" required></label></div><label class="initiative-npc-notes-field">ЗАМЕТКИ ДЛЯ ИИ<input class="initiative-npc-notes" type="text" maxlength="500" placeholder="Необязательно"></label><button class="initiative-npc-save" type="button" data-save-initiative-template>Сохранить как шаблон</button><button class="initiative-npc-remove" type="button" data-remove-initiative-npc aria-label="Убрать NPC">×</button>';
  row.querySelector(".initiative-npc-name").value = values.name;
  row.querySelector(".initiative-npc-ref").value = values.ref;
  row.querySelector(".initiative-npc-hp").value = values.maxHp;
  row.querySelector(".initiative-npc-body-sp").value = values.bodySp;
  row.querySelector(".initiative-npc-head-sp").value = values.headSp;
  row.querySelector(".initiative-npc-notes").value = values.notes;
  list.appendChild(row);
}
function addNpcFromTemplate() {
  const templateId = $("initiative-template-select").value;
  const template = availableNpcTemplates(app.session?.combatLibrary?.npcTemplates).find((item) => item.id === templateId);
  if (!template) {
    showToast("Выбери шаблон NPC.", true);
    return;
  }
  addInitiativeNpc(template);
}
async function saveNpcTemplate(button) {
  const row = button.closest(".initiative-npc-row");
  const payload = {
    name: row.querySelector(".initiative-npc-name").value.trim(),
    ref: Number(row.querySelector(".initiative-npc-ref").value),
    maxHp: Number(row.querySelector(".initiative-npc-hp").value),
    bodySp: Number(row.querySelector(".initiative-npc-body-sp").value),
    headSp: Number(row.querySelector(".initiative-npc-head-sp").value),
    notes: row.querySelector(".initiative-npc-notes").value.trim(),
  };
  try {
    const result = await api("/api/session/combat/npc-template", { method: "POST", body: JSON.stringify(payload) });
    app.session = result.session;
    renderNpcTemplateOptions();
    $("initiative-template-select").value = result.template.id;
    showToast(`Шаблон «${result.template.name}» сохранён в кампании.`);
  } catch (error) {
    showToast(error.message, true);
  }
}
function openInitiativeDialog() {
  if (app.session?.combat?.active && !window.confirm("Начать новую очередь и заменить текущий бой?")) return;
  $("initiative-npc-list").innerHTML = "";
  renderNpcTemplateOptions();
  renderEncounterPresetOptions();
  addInitiativeNpc();
  $("initiative-dialog").showModal();
}
async function startCombat(event) {
  event.preventDefault();
  const npcs = initiativeNpcValuesFromRows();
  const result = await sendCombatRequest("/api/session/combat/initiative/start", { npcs }, (payload) => {
    const first = payload.session.combat.combatants[0];
    return `Инициатива бросена. Раунд 1 — первым ходит ${first.name}.`;
  });
  if (result) $("initiative-dialog").close();
}
function advanceCombat() {
  return sendCombatRequest("/api/session/combat/initiative/next", {}, (payload) => {
    const combat = payload.session.combat;
    return `Раунд ${combat.round}: ходит ${combat.combatants[combat.turnIndex].name}.`;
  });
}
function renderSession() {
  if (!app.session) return;
  $("campaign-title").textContent = app.session.campaignName;
  $("scene-title").textContent = app.session.scene?.title || "Сцена";
  $("scene-description").textContent = app.session.scene?.description || "";
  const lifecycle = app.session.lifecycle || { status: "active", phase: "hook" };
  const completed = lifecycle.status === "completed";
  const phaseLabel = CAMPAIGN_PHASE_LABEL[lifecycle.phase] || CAMPAIGN_PHASE_LABEL.hook;
  $("scene-state").innerHTML = `<i></i> ${completed ? "АРКА ЗАВЕРШЕНА" : phaseLabel.toLocaleUpperCase("ru-RU")}`;
  $("scene-state").classList.toggle("is-complete", completed);
  $("nav-name").textContent = app.session.playerName;
  $("nav-campaign-title").textContent = (app.session.campaignName || "").toUpperCase();
  const campaignTemplate = (app.catalog || []).find((item) => item.id === app.session.scenario);
  $("nav-campaign-meta").textContent = campaignTemplate
    ? `${campaignTemplate.difficulty} · ${campaignTemplate.lengthLabel}`.toUpperCase()
    : String(app.session.scenario || "").toUpperCase();
  $("nav-avatar").textContent = app.session.playerName.slice(0, 2).toUpperCase();
  renderCharacter(app.session.character);
  renderInitiative(app.session.combat);
  renderTracker(app.session);
  syncCampaignMap();
  renderEvents(app.session.events || []);
  renderSceneFeed(app.session.events || []);
  renderPendingRoll();
  renderAIStatus();
  const pendingActionState = pendingActionInfo(app.session);
  const pendingAction = pendingActionState?.event || null;
  const laterReply = Boolean(pendingAction);
  const hasHero = Boolean(app.session.character);
  $("retry-ai").hidden = !pendingAction || !app.ai?.configured || completed;
  $("retry-ai").textContent = pendingActionState?.fromRoll ? "Продолжить после броска →" : "Продолжить сцену →";
  $("action-text").disabled = !hasHero || completed || laterReply || Boolean(pendingRollRequest(app.session)) || app.busy;
  $("send-turn").disabled = !hasHero || completed || laterReply || Boolean(pendingRollRequest(app.session)) || app.busy;
  $("action-hint").textContent = !hasHero
    ? "Сначала создай лист персонажа — без него ход не отправить."
    : completed
      ? "Кампания завершена. Итог сохранён в журнале; начни новую кампанию для новой истории."
      : pendingAction
        ? (app.turnNotice || (pendingActionState.fromRoll
          ? "Результат броска сохранён. Нажми «Продолжить после броска», чтобы ИИ-мастер продолжил сцену."
          : "ИИ-мастер не ответил на последний ход. Нажми «Продолжить сцену», чтобы повторить запрос без нового действия."))
        : pendingRollRequest(app.session)
          ? "ИИ-мастер ждёт результат проверки — передай бросок в разделе «Бросок d10»."
          : (app.ai?.configured ? "Ответ появится здесь и сохранится в журнале." : "Действие сохранится; ответ появится после настройки модели.");
  $("sync-status").innerHTML = '<span class="pulse"></span> ЛОКАЛЬНО СОХРАНЕНО';
  if (!pendingAction) app.turnNotice = "";
  if (app.activeView === "scene") scrollSceneToLatest();
}
async function loadState() {
  const result = await api("/api/session");
  app.skillCatalog = Array.isArray(result.skillCatalog) ? result.skillCatalog : [];
  app.characterPresets = result.characterPresets || null;
  app.catalog = Array.isArray(result.catalog) ? result.catalog : [];
  app.campaigns = Array.isArray(result.campaigns) ? result.campaigns : [];
  app.activeCampaignId = result.activeCampaignId || null;
  app.rulesDigest = result.rulesDigest || null;
  if (!app.selectedCampaignId && app.catalog.length) app.selectedCampaignId = app.catalog[0].id;
  renderRollSkillOptions();
  renderRulesDigest();
  app.ai = result.ai || { configured: false };
  renderAIStatus();
  renderCampaignPicker();
  renderSavedCampaigns();
  if (result.session) showSession(result.session);
  else showStart();
}
function selectedCampaign() {
  return app.catalog.find((item) => item.id === app.selectedCampaignId) || app.catalog[0] || null;
}
function renderCampaignPicker() {
  const grid = $("campaign-grid");
  if (!grid) return;
  const catalog = app.catalog || [];
  $("campaign-count").textContent = catalog.length ? `${catalog.length} ${catalog.length === 1 ? "кампания" : "кампании"}` : "";
  if (!catalog.length) {
    grid.innerHTML = '<p class="panel-note">Каталог кампаний пуст. Проверь папку data/campaigns на сервере.</p>';
    $("campaign-selected").hidden = true;
    return;
  }
  if (!app.selectedCampaignId || !catalog.some((item) => item.id === app.selectedCampaignId)) {
    app.selectedCampaignId = catalog[0].id;
  }
  grid.innerHTML = catalog.map((item) => {
    const active = item.id === app.selectedCampaignId;
    return `<button type="button" class="campaign-card" data-campaign-select="${escapeHtml(item.id)}" aria-pressed="${active}" style="--campaign-accent:${escapeHtml(item.accent)}"><span class="campaign-card-sub">${escapeHtml(item.subtitle)}</span><span class="campaign-card-title">${escapeHtml(item.title)}</span><span class="campaign-card-tagline">${escapeHtml(item.tagline)}</span><span class="campaign-meta-row"><span class="campaign-tag campaign-tag-difficulty">${escapeHtml(item.difficulty)}</span><span class="campaign-tag">${escapeHtml(item.lengthLabel)}</span>${(item.tags || []).map((tag) => `<span class="campaign-tag">${escapeHtml(tag)}</span>`).join("")}</span></button>`;
  }).join("");
  const campaign = selectedCampaign();
  const summary = $("campaign-selected");
  if (campaign) {
    summary.hidden = false;
    summary.innerHTML = `<h3>${escapeHtml(campaign.title)}</h3><p class="panel-note">${escapeHtml(campaign.summary)}</p><p class="panel-note">${escapeHtml(campaign.playerBrief)}</p><p class="panel-note">Стартовая сцена: «${escapeHtml(campaign.openingTitle)}» · финалов: ${escapeHtml(campaign.endingsCount)} · ${escapeHtml(campaign.source)}</p>`;
  }
  const nameInput = $("solo-campaign-name");
  if (campaign && nameInput && !nameInput.dataset.touched) nameInput.value = campaign.title;
}
function selectCampaign(campaignId) {
  if (!app.catalog.some((item) => item.id === campaignId)) return;
  app.selectedCampaignId = campaignId;
  const nameInput = $("solo-campaign-name");
  if (nameInput && !nameInput.dataset.touched) nameInput.value = selectedCampaign()?.title || nameInput.value;
  renderCampaignPicker();
}
function renderSavedCampaigns() {
  const section = $("saved-campaigns-section");
  const list = $("saved-campaigns");
  if (!section || !list) return;
  const campaigns = app.campaigns || [];
  section.hidden = campaigns.length === 0;
  list.innerHTML = campaigns.map((item) => {
    const phase = CAMPAIGN_PHASE_LABEL[item.phase] || item.phase;
    const status = item.status === "completed" ? '<span class="saved-badge done">ЗАВЕРШЕНА</span>' : "";
    const active = item.active ? '<span class="saved-badge">АКТИВНАЯ</span>' : "";
    const meta = [item.templateTitle || item.scenario, item.characterName ? `герой: ${item.characterName}` : "без персонажа", phase, `${item.eventCount} записей`].join(" · ");
    return `<article class="saved-campaign${item.active ? " is-active" : ""}" data-saved-campaign="${escapeHtml(item.id)}"><div class="saved-campaign-top"><span class="saved-campaign-title">${escapeHtml(item.campaignName)}</span><span>${active}${status}</span></div><div class="saved-campaign-meta">${escapeHtml(meta)}</div><div class="saved-campaign-actions"><button class="button button-primary" type="button" data-activate-campaign="${escapeHtml(item.id)}">${item.active ? "Открыть" : "Продолжить"}</button><button class="button button-quiet" type="button" data-delete-campaign="${escapeHtml(item.id)}">Удалить</button></div></article>`;
  }).join("");
}
async function refreshCampaigns() {
  const data = await api("/api/campaigns");
  app.campaigns = Array.isArray(data.campaigns) ? data.campaigns : [];
  app.activeCampaignId = data.activeCampaignId || null;
  renderSavedCampaigns();
}
async function activateCampaign(campaignId) {
  try {
    const result = await api(`/api/campaigns/${encodeURIComponent(campaignId)}/activate`, { method: "POST", body: "{}" });
    app.campaigns = result.campaigns || app.campaigns;
    app.activeCampaignId = result.session?.id || campaignId;
    app.ai = result.ai || app.ai;
    app.activeView = null;
    showSession(result.session);
    showToast("Кампания открыта. Играем.");
  } catch (error) { showToast(error.message, true); }
}
async function deleteCampaign(campaignId) {
  const item = (app.campaigns || []).find((entry) => entry.id === campaignId);
  const label = item?.campaignName ? `«${item.campaignName}»` : "эту кампанию";
  if (!window.confirm(`Удалить ${label}? Журнал и персонаж этой кампании будут потеряны.`)) return;
  try {
    const result = await api(`/api/campaigns/${encodeURIComponent(campaignId)}/delete`, { method: "POST", body: "{}" });
    app.campaigns = result.campaigns || [];
    if (result.session) { app.ai = result.ai || app.ai; showSession(result.session); }
    else { showStart(); await refreshCampaigns().catch(() => {}); }
    renderSavedCampaigns();
    showToast("Кампания удалена.");
  } catch (error) { showToast(error.message, true); }
}
async function startSession(event) {
  event.preventDefault();
  const button = event.submitter || $("solo-start-submit");
  const campaign = selectedCampaign();
  if (!campaign) { showToast("В каталоге нет доступных кампаний.", true); return; }
  const createPayload = {
    playerName: $("solo-player-name").value.trim() || "Игрок",
    campaignName: $("solo-campaign-name").value.trim() || campaign.title,
    scenario: campaign.id,
  };
  const fingerprint = JSON.stringify(createPayload);
  if (app.pendingSessionFingerprint !== fingerprint) {
    app.pendingSessionFingerprint = fingerprint;
    app.pendingSessionRequestId = makeTurnRequestId();
  }
  button.disabled = true;
  try {
    const result = await api("/api/campaigns", { method: "POST", body: JSON.stringify({ ...createPayload, requestId: app.pendingSessionRequestId }) });
    app.pendingSessionRequestId = null;
    app.pendingSessionFingerprint = null;
    app.pendingTurnRequestId = null;
    app.pendingTurnFingerprint = null;
    app.ai = result.ai || { configured: false };
    app.campaigns = result.campaigns || app.campaigns;
    app.activeCampaignId = result.session?.id || null;
    showSession(result.session);
    showToast(result.replayed ? "Запрос уже обработан — кампания восстановлена." : "Кампания начата. Создай персонажа, чтобы сделать первый ход.");
  } catch (error) {
    if (error.body?.session) {
      app.pendingSessionRequestId = null;
      app.pendingSessionFingerprint = null;
    }
    showToast(error.message, true);
  } finally { button.disabled = false; }
}
function generateUuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
  else for (let index = 0; index < 16; index += 1) bytes[index] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
function makeTurnRequestId() {
  return globalThis.crypto?.randomUUID?.() || `turn-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}
async function submitTurn(event) {
  event.preventDefault();
  const text = $("action-text").value.trim();
  if (!text || app.busy) return;
  if (app.pendingTurnFingerprint !== text) {
    app.pendingTurnFingerprint = text;
    app.pendingTurnRequestId = makeTurnRequestId();
  }
  const requestId = app.pendingTurnRequestId;
  app.busy = true;
  $("send-turn").disabled = true;
  $("send-turn").textContent = "ИИ-мастер отвечает…";
  $("action-hint").textContent = "Сцену обрабатывает сервер. Не отправляй ход повторно.";
  try {
    const result = await api("/api/session/turn", { method: "POST", body: JSON.stringify({ text, requestId }), timeoutMs: GM_REQUEST_TIMEOUT_MS });
    app.session = result.session;
    app.ai = result.ai || app.ai;
    app.pendingTurnRequestId = null;
    app.pendingTurnFingerprint = null;
    app.turnNotice = "";
    $("action-text").value = "";
    renderSession();
  } catch (error) {
    if (error.body?.action) {
      app.pendingTurnRequestId = null;
      app.pendingTurnFingerprint = null;
    }
    if (error.body?.session) {
      app.session = error.body.session;
      app.ai = error.body.ai || app.ai;
      if (error.status !== 409) $("action-text").value = "";
      renderSession();
    }
    if (error.network) await recoverGmAfterNetworkIssue();
    else if (error.body?.action) app.turnNotice = "Ход сохранён, но ИИ-мастер не ответил. Нажми «Продолжить сцену».";
    showToast(error.message, true);
  } finally {
    app.busy = false;
    $("send-turn").innerHTML = 'Передать ход <span aria-hidden="true">→</span>';
    renderSession();
  }
}
function filterSkillEditor() {
  const query = $("skill-filter")?.value.trim().toLocaleLowerCase("ru-RU") || "";
  document.querySelectorAll(".skill-row").forEach((row) => {
    row.hidden = !row.dataset.skillSearch.includes(query);
  });
}
function renderSkillEditor(character) {
  let editor = $("skill-editor");
  if (!editor) {
    editor = document.createElement("section");
    editor.id = "skill-editor";
    editor.className = "skill-editor-block";
    editor.innerHTML = '<div class="skill-editor-head"><b>Навыки</b><span>Ранг 0–10 · ×2 — стоимость повышения</span></div><label class="skill-search-label" for="skill-filter">Найти навык</label><input id="skill-filter" type="search" placeholder="Например, Скрытность"><div id="skill-list" class="skill-list" aria-label="Ранги навыков"></div>';
    $("character-form").querySelector(".stat-box").insertAdjacentElement("afterend", editor);
    $("skill-filter").addEventListener("input", filterSkillEditor);
  }
  $("skill-filter").value = "";
  $("skill-list").innerHTML = app.skillCatalog.map((skill) => {
    const rank = Number(character?.skills?.[skill.name] ?? 0);
    return `<label class="skill-row" data-skill-search="${escapeHtml(skill.name.toLocaleLowerCase("ru-RU"))}"><span class="skill-row-name">${escapeHtml(skill.name)}${skill.rankCost > 1 ? '<b class="skill-cost">×2</b>' : ""}<small>${STAT_LABELS[skill.stat] || escapeHtml(skill.stat)}</small></span><input data-skill-input data-skill-name="${escapeHtml(skill.name)}" type="number" min="0" max="10" value="${rank}" aria-label="Ранг: ${escapeHtml(skill.name)}"></label>`;
  }).join("");
  filterSkillEditor();
}
function ensureCharacterExtraFields(character) {
  let fields = $("character-extra-fields");
  if (!fields) {
    fields = document.createElement("section");
    fields.id = "character-extra-fields";
    fields.className = "character-extra-fields";
    fields.innerHTML = '<div class="skill-editor-head"><b>Совместимость со старым листом</b><span>Текстовые поля сохраняются</span></div><label for="character-gear">Снаряжение / заметки<textarea id="character-gear" maxlength="2000" rows="3" placeholder="Старые записи об оружии и предметах"></textarea></label><label for="character-cyberware">Киберимпланты / заметки<textarea id="character-cyberware" maxlength="2000" rows="3" placeholder="Старые записи об имплантах"></textarea></label><label for="character-biography">Биография<textarea id="character-biography" maxlength="4000" rows="5" placeholder="Прошлое персонажа, ключевые события и мотивация"></textarea></label><label for="character-notes">Заметки<textarea id="character-notes" maxlength="2000" rows="4" placeholder="Предыстория, долги, цели, состояние"></textarea></label>';
    $("skill-editor").insertAdjacentElement("afterend", fields);
  }
  $("character-gear").value = character?.gear || "";
  $("character-cyberware").value = character?.cyberware || "";
  $("character-biography").value = character?.biography || "";
  $("character-notes").value = character?.notes || "";
  ensureCharacterSheetEditor(character);
}
function sheetValueAt(source, path) {
  return path.split(".").reduce((value, key) => value?.[key], source);
}
function characterSheetEditorValue(value) {
  return Array.isArray(value) ? value.join("\n") : (value ?? "");
}
function sheetInput(path, label, type = "text", maxLength = 180, min = null, max = null) {
  const value = `data-sheet-path="${path}"`;
  const constraints = type === "number" ? ` min="${min}" max="${max}" step="1"` : ` maxlength="${maxLength}"`;
  return `<label>${label}<input ${value} type="${type}"${constraints}></label>`;
}
function sheetTextarea(path, label, rows = 2, maxLength = 500) {
  return `<label>${label}<textarea data-sheet-path="${path}" rows="${rows}" maxlength="${maxLength}"></textarea></label>`;
}
function sheetRowField(key, label, item, type = "text", min = null, max = null) {
  const value = escapeHtml(item?.[key] ?? "");
  const constraints = type === "number" ? ` min="${min}" max="${max}" step="1"` : "";
  return `<label>${label}<input data-row-field="${key}" type="${type}" value="${value}"${constraints}></label>`;
}
function makeSheetEditRow(type, item = {}) {
  const row = document.createElement("div");
  row.className = "sheet-edit-row";
  row.dataset.sheetRow = type;
  const labels = {
    weapons: ["Оружие", [
      sheetRowField("name", "Название", item), sheetRowField("type", "Тип", item),
      sheetRowField("skill", "Навык", item), sheetRowField("damage", "Урон", item),
      sheetRowField("ammo", "Патроны", item, "number", 0, 9999), sheetRowField("capacity", "Ёмкость", item, "number", 0, 9999),
      sheetRowField("rof", "ROF", { rof: item.rof ?? 1 }, "number", 1, 10), sheetRowField("hands", "Руки", { hands: item.hands ?? 1 }, "number", 1, 2),
      sheetRowField("concealment", "Скрытность", item), sheetRowField("range", "Дальность", item), sheetRowField("notes", "Заметки", item),
    ]],
    gearItems: ["Предмет", [sheetRowField("name", "Название", item), sheetRowField("quantity", "Количество", { quantity: item.quantity ?? 1 }, "number", 1, 9999), sheetRowField("notes", "Заметки", item)]],
    cyberwareItems: ["Имплант", [sheetRowField("name", "Название", item), sheetRowField("slot", "Слот", item), sheetRowField("category", "Категория", item), sheetRowField("humanityCost", "Потеря ЧЕЛ", item), sheetRowField("notes", "Заметки", item)]],
  };
  const [title, fields] = labels[type];
  row.innerHTML = `<div class="sheet-edit-row-head"><b>${title}</b><button class="button button-quiet" type="button" data-remove-sheet-row aria-label="Удалить запись: ${title}">Убрать</button></div><div class="sheet-edit-row-fields">${fields.join("")}</div>`;
  return row;
}
function ensureCharacterSheetEditor(character) {
  let editor = $("character-sheet-editor");
  if (!editor) {
    editor = document.createElement("section");
    editor.id = "character-sheet-editor";
    editor.className = "character-sheet-editor";
    editor.innerHTML = `<details class="sheet-edit-group" open><summary>Личность и развитие</summary><div class="form-grid two-col">${sheetInput("identity.alias", "Псевдоним", "text", 48)}${sheetInput("identity.age", "Возраст", "number", 0, 1, 120)}${sheetInput("roleAbility.name", "Ролевая способность", "text", 80)}${sheetInput("roleAbility.rank", "Ранг способности", "number", 0, 0, 10)}${sheetInput("improvementPoints", "Очки улучшения", "number", 0, 0, 999999)}${sheetInput("reputation", "Репутация", "number", 0, 0, 9999)}${sheetInput("eddies", "Эдди", "number", 0, 0, 99999999)}${sheetInput("deathSaveAttempts", "Попытки спасброска от смерти", "number", 0, 0, 10)}${sheetInput("housing.type", "Жильё", "text", 120)}${sheetInput("housing.lifestyle", "Образ жизни", "text", 120)}${sheetInput("housing.monthlyCost", "Плата за месяц · эдди", "number", 0, 0, 999999)}${sheetTextarea("roleAbility.notes", "Описание и заметки способности", 3, 500)}</div></details><details class="sheet-edit-group"><summary>Здоровье: травмы и зависимости</summary><div class="form-grid two-col">${sheetTextarea("criticalInjuries", "Критические травмы · одна запись на строку", 4, 3600)}${sheetTextarea("addictions", "Зависимости · одна запись на строку", 3, 3600)}</div></details><details class="sheet-edit-group"><summary>Оружие</summary><div id="sheet-weapons-editor" class="sheet-edit-rows"></div><button class="button button-quiet" type="button" data-add-sheet-row="weapons">+ Добавить оружие</button></details><details class="sheet-edit-group"><summary>Снаряжение</summary><div id="sheet-gearItems-editor" class="sheet-edit-rows"></div><button class="button button-quiet" type="button" data-add-sheet-row="gearItems">+ Добавить предмет</button></details><details class="sheet-edit-group"><summary>Киберимпланты</summary><div id="sheet-cyberwareItems-editor" class="sheet-edit-rows"></div><button class="button button-quiet" type="button" data-add-sheet-row="cyberwareItems">+ Добавить имплант</button></details><details class="sheet-edit-group"><summary>Жизненный путь</summary><div class="form-grid two-col">${sheetTextarea("lifepath.culture", "Культурные корни")}${sheetTextarea("lifepath.personality", "Личность")}${sheetTextarea("lifepath.clothing", "Стиль одежды")}${sheetTextarea("lifepath.value", "Главная ценность")}${sheetTextarea("lifepath.person", "Самый важный человек")}${sheetTextarea("lifepath.possession", "Самая ценная вещь")}${sheetTextarea("lifepath.family", "Семья")}${sheetTextarea("lifepath.childhood", "Детство")}${sheetTextarea("lifepath.crisis", "Семейный кризис")}${sheetTextarea("lifepath.goals", "Цели")}${sheetTextarea("lifepath.friends", "Друзья")}${sheetTextarea("lifepath.romance", "Трагическая любовь")}${sheetTextarea("lifepath.enemies", "Враги")}</div></details>`;
    $("character-extra-fields").insertAdjacentElement("afterend", editor);
    editor.addEventListener("click", (event) => {
      const add = event.target.closest("[data-add-sheet-row]");
      if (add) {
        const type = add.dataset.addSheetRow;
        $(`sheet-${type}-editor`).appendChild(makeSheetEditRow(type));
        $(`sheet-${type}-editor`).lastElementChild?.querySelector("input")?.focus();
        return;
      }
      const remove = event.target.closest("[data-remove-sheet-row]");
      if (remove) remove.closest(".sheet-edit-row")?.remove();
    });
  }
  const data = characterSheetData(character);
  editor.querySelectorAll("[data-sheet-path]").forEach((input) => {
    const value = sheetValueAt(data, input.dataset.sheetPath);
    input.value = characterSheetEditorValue(value);
  });
  ["weapons", "gearItems", "cyberwareItems"].forEach((type) => {
    const list = $(`sheet-${type}-editor`);
    list.replaceChildren(...data[type].map((item) => makeSheetEditRow(type, item)));
  });
}
function collectCharacterSheet() {
  const sheet = emptyCharacterSheet();
  document.querySelectorAll("[data-sheet-path]").forEach((input) => {
    const path = input.dataset.sheetPath.split(".");
    let target = sheet;
    for (const key of path.slice(0, -1)) target = target[key];
    const key = path.at(-1);
    target[key] = input.type === "number"
      ? (input.value.trim() ? Number(input.value) : (input.dataset.sheetPath === "identity.age" ? null : 0))
      : input.value.trim();
  });
  sheet.criticalInjuries = $("character-sheet-editor").querySelector('[data-sheet-path="criticalInjuries"]').value.split("\n").map((item) => item.trim()).filter(Boolean);
  sheet.addictions = $("character-sheet-editor").querySelector('[data-sheet-path="addictions"]').value.split("\n").map((item) => item.trim()).filter(Boolean);
  for (const type of ["weapons", "gearItems", "cyberwareItems"]) {
    sheet[type] = [...$(`sheet-${type}-editor`).querySelectorAll(".sheet-edit-row")].map((row) => {
      const item = {};
      row.querySelectorAll("[data-row-field]").forEach((input) => {
        item[input.dataset.rowField] = input.type === "number" ? Number(input.value || (input.dataset.rowField === "rof" || input.dataset.rowField === "hands" || input.dataset.rowField === "quantity" ? 1 : 0)) : input.value.trim();
      });
      return item;
    }).filter((item) => item.name);
  }
  return sheet;
}
function applyCharacterPreset(role, variant = 6) {
  const preset = app.characterPresets?.roles?.[role];
  const roll = Number(variant);
  if (!preset || !Number.isInteger(roll) || roll < 1 || roll > 10) {
    $("character-template-status").textContent = "Для этой роли не найден корректный шаблон.";
    return false;
  }
  const rawStats = preset.stats[roll - 1];
  const stats = Array.isArray(rawStats)
    ? Object.fromEntries((app.characterPresets.statsOrder || []).map((key, index) => [key, rawStats[index]]))
    : (rawStats || {});
  document.querySelectorAll("[data-stat]").forEach((input) => { input.value = stats[input.dataset.stat] ?? 5; });
  const skillRanks = preset.skills || {};
  document.querySelectorAll("[data-skill-input]").forEach((input) => { input.value = skillRanks[input.dataset.skillName] ?? 0; });
  const body = Number(stats.BODY ?? 5);
  const will = Number(stats.WILL ?? 5);
  const emp = Number(stats.EMP ?? 5);
  $("character-role").value = role;
  $("character-template").value = role;
  $("character-template-roll").value = String(roll);
  $("character-hp").value = 10 + 5 * Math.ceil((body + will) / 2);
  $("character-max-hp").value = $("character-hp").value;
  $("character-humanity").value = emp * 10;
  $("character-luck").value = stats?.LUCK ?? 6;
  if (!$("character-name").value.trim()) $("character-name").value = role;
  $("character-template-status").textContent = `${role} · строка ${roll}: характеристики и 20 стартовых навыков применены. Можно отредактировать значения вручную.`;
  app.characterPresetApplied = true;
  return true;
}
function openNativeCharacterDialog() {
  const character = app.session?.character;
  $("character-dialog-title").textContent = character ? "Лист персонажа" : "Создать персонажа";
  $("character-template").value = "";
  $("character-template-status").textContent = "Выбор роли заполнит ХАР, ПЗ, ЧЕЛ, Удачу и ранги 20 стартовых навыков.";
  $("character-name").value = character?.name || "";
  $("character-role").value = character?.role || "Соло";
  $("character-hp").value = character?.hp ?? 35;
  $("character-max-hp").value = character?.maxHp ?? 35;
  $("character-humanity").value = character?.humanity ?? 60;
  $("character-luck").value = character?.luck ?? 6;
  document.querySelectorAll("[data-stat]").forEach((input) => { input.value = character?.stats?.[input.dataset.stat] ?? 5; });
  renderSkillEditor(character);
  ensureCharacterExtraFields(character);
  app.characterPresetApplied = false;
  $("character-dialog").showModal();
}
function nativeRedSyncCanCommit({ characterId, activeCharacterId, hasSession }) {
  return Boolean(characterId && characterId === activeCharacterId && hasSession);
}
function nativeRedCampaignName(native) {
  return String(native?.name || "").trim();
}
function nativeRedDraftShouldBePreserved(character, storedValue) {
  return !character && Boolean(storedValue);
}
async function openCharacterDialog() {
  const character = app.session?.character;
  const dialog = $("kuznitsa-dialog");
  try {
    const storedId = localStorage.getItem("nightcity.nativeCharacterId");
    const characterId = character && app.nativeCharacterId ? app.nativeCharacterId : (storedId || generateUuid());
    app.nativeCharacterId = characterId;
    localStorage.setItem("nightcity.nativeCharacterId", characterId);
    const nativeKey = `forge24.v1.${characterId}`;
    const storedNative = localStorage.getItem(nativeKey);
    if (character?.redNative) {
      localStorage.setItem(nativeKey, JSON.stringify(character.redNative));
      localStorage.removeItem("nightcity.legacy");
    } else if (character) {
      localStorage.removeItem(nativeKey);
      localStorage.setItem("nightcity.legacy", JSON.stringify(character));
    } else {
      if (!nativeRedDraftShouldBePreserved(character, storedNative)) localStorage.removeItem(nativeKey);
      localStorage.removeItem("nightcity.legacy");
    }
    localStorage.setItem("forge24.v1.active", characterId);
    localStorage.setItem("forge24.v1.last.red", characterId);
    localStorage.setItem("forge24.v1.system", "red");
    if (!dialog.open) dialog.showModal();
    const { openKuznitsa } = await import("./kuznitsa-loader.js");
    await openKuznitsa({ container: $("kuznitsa-mount"), characterId });
  } catch (error) {
    showToast(`Не удалось открыть конструктор: ${error.message}`, true);
  }
}
async function persistNativeRedCharacter(characterId, rawValue) {
  if (!rawValue || !nativeRedSyncCanCommit({ characterId, activeCharacterId: app.nativeCharacterId, hasSession: Boolean(app.session) })) return false;
  const { readRed, calculateRed, roles } = await import("./kuznitsa/red.js");
  const [combatTools, bridge] = await Promise.all([
    import("./kuznitsa/red-ammo.js"),
    import("./kuznitsa/night-city-bridge.mjs"),
  ]);
  const native = readRed(JSON.parse(rawValue));
  const name = nativeRedCampaignName(native);
  if (!name) return false;
  native.name = name;
  const derived = calculateRed(native);
  const character = mergeNativeRedCharacter(app.session.character, native, derived, roles, app.skillCatalog);
  character.sheet.weapons = bridge.mapNativeRedWeapons(native, derived, combatTools, character.sheet.weapons);
  const result = await api("/api/session/character", { method: "POST", body: JSON.stringify({ character }) });
  if (!nativeRedSyncCanCommit({ characterId, activeCharacterId: app.nativeCharacterId, hasSession: Boolean(app.session) })) return false;
  app.session = result.session;
  renderSession();
  return true;
}
async function focusNativeRedName() {
  try {
    const { openKuznitsa } = await import("./kuznitsa-loader.js");
    const shadow = await openKuznitsa({ container: $("kuznitsa-mount"), characterId: app.nativeCharacterId, builder: true });
    const input = shadow?.querySelector('[data-text="name"]');
    input?.focus?.();
    input?.scrollIntoView?.({ block: "center" });
  } catch { /* The builder stays usable after its first render. */ }
}
async function saveNativeRedAndReturn() {
  const characterId = app.nativeCharacterId;
  const nativeKey = `forge24.v1.${characterId}`;
  const rawValue = localStorage.getItem(nativeKey);
  if (!rawValue) {
    showToast("Лист пока не найден. Оставь Кузницу открытой и попробуй ещё раз.", true);
    return false;
  }
  try {
    const { readRed } = await import("./kuznitsa/red.js");
    const native = readRed(JSON.parse(rawValue));
    if (!nativeRedCampaignName(native)) {
      await focusNativeRedName();
      showToast("Укажи прозвище персонажа — без него лист не попадёт в кампанию.", true);
      return false;
    }
    const button = $("kuznitsa-save-return");
    button.disabled = true;
    button.textContent = "Сохраняю…";
    window.clearTimeout(app.nativeSaveTimer);
    app.nativeSavePromise = app.nativeSavePromise.catch(() => {}).then(() =>
      persistNativeRedCharacter(characterId, localStorage.getItem(nativeKey) || rawValue));
    const saved = await app.nativeSavePromise;
    if (!saved) {
      await focusNativeRedName();
      showToast("Не удалось сохранить лист. Проверь прозвище и попробуй снова.", true);
      return false;
    }
    $("kuznitsa-dialog").close();
    setActiveView("scene");
    showToast("Персонаж сохранён в кампанию. Можно играть.");
    return true;
  } catch (error) {
    showToast(`Не удалось сохранить персонажа: ${error.message}`, true);
    return false;
  } finally {
    const button = $("kuznitsa-save-return");
    if (button) {
      button.disabled = false;
      button.textContent = "Сохранить и в игру";
    }
  }
}
function queueNativeRedSync(characterId, rawValue) {
  if (!rawValue || !nativeRedSyncCanCommit({ characterId, activeCharacterId: app.nativeCharacterId, hasSession: Boolean(app.session) })) return;
  window.clearTimeout(app.nativeSaveTimer);
  app.nativeSaveTimer = window.setTimeout(() => {
    const value = rawValue;
    app.nativeSavePromise = app.nativeSavePromise.catch(() => {}).then(async () => {
      if (!nativeRedSyncCanCommit({ characterId, activeCharacterId: app.nativeCharacterId, hasSession: Boolean(app.session) })) return;
      try {
        if (await persistNativeRedCharacter(characterId, value)) showToast("Лист Cyberpunk RED сохранён в кампанию.");
      } catch (error) {
        showToast(`Не удалось синхронизировать лист: ${error.message}`, true);
      }
    });
  }, 250);
}
function handleNativeRedStorage(event) {
  if (event.key !== `forge24.v1.${app.nativeCharacterId}` || !event.newValue) return;
  queueNativeRedSync(app.nativeCharacterId, event.newValue);
}
async function saveCharacter(event) {
  event.preventDefault();
  const stats = {};
  document.querySelectorAll("[data-stat]").forEach((input) => { stats[input.dataset.stat] = Number(input.value); });
  const skills = Object.fromEntries([...document.querySelectorAll("[data-skill-input]")].map((input) => [input.dataset.skillName, Number(input.value)]));
  const character = {
    name: $("character-name").value,
    role: $("character-role").value,
    hp: Number($("character-hp").value),
    maxHp: Number($("character-max-hp").value),
    humanity: Number($("character-humanity").value),
    luck: Number($("character-luck").value),
    stats,
    skills,
    sheet: collectCharacterSheet(),
    gear: $("character-gear").value,
    cyberware: $("character-cyberware").value,
    biography: $("character-biography").value,
    notes: $("character-notes").value,
  };
  try {
    const result = await api("/api/session/character", { method: "POST", body: JSON.stringify({ character }) });
    app.session = result.session;
    $("character-dialog").close();
    renderSession();
    showToast("Лист сохранён.");
  } catch (error) { showToast(error.message, true); }
}
async function submitRoll(event) {
  event.preventDefault();
  const character = app.session?.character;
  if (!character) return showToast("Сначала создай персонажа.", true);
  if (app.busy) return;
  const request = pendingRollRequest();
  const statKey = $("roll-stat-key").value;
  const rollPayload = {
    label: $("roll-skill-name").value,
    stat: Number(character.stats?.[statKey] ?? 5),
    statName: statKey,
    skill: Number($("roll-skill").value),
    target: Number($("roll-target").value),
  };
  const fingerprint = JSON.stringify(rollPayload);
  if (app.pendingRollFingerprint !== fingerprint) {
    app.pendingRollFingerprint = fingerprint;
    app.pendingRollRequestId = makeTurnRequestId();
  }
  const requestId = app.pendingRollRequestId;
  const button = $("roll-submit");
  app.busy = true;
  button.disabled = true;
  button.textContent = request ? "Передаю результат ИИ-мастеру…" : "Бросаю кубик…";
  try {
    const result = await api("/api/session/roll", { method: "POST", body: JSON.stringify({ ...rollPayload, requestId }), timeoutMs: GM_REQUEST_TIMEOUT_MS });
    app.session = result.session;
    app.ai = result.ai || app.ai;
    app.pendingRollRequestId = null;
    app.pendingRollFingerprint = null;
    renderSession();
    showToast(result.replayed
      ? "Этот запрос броска уже был обработан; сохранённый результат не перебрасывался."
      : result.continued
        ? "Проверка передана ИИ-мастеру — он продолжил сцену."
        : `Бросок записан: ${result.event.total} против СЛ ${result.event.target}.`);
  } catch (error) {
    if (error.body?.session) {
      app.session = error.body.session;
      app.ai = error.body.ai || app.ai;
      app.pendingRollRequestId = null;
      app.pendingRollFingerprint = null;
      renderSession();
    }
    if (error.network) await recoverGmAfterNetworkIssue();
    else if (error.body?.action) app.turnNotice = "Результат броска сохранён, но ИИ-мастер не ответил. Нажми «Продолжить после броска».";
    showToast(error.body?.action
      ? `Бросок сохранён, но ИИ-мастер не ответил: ${error.message}`
      : error.message, true);
  } finally {
    app.busy = false;
    renderSession();
  }
}
async function retryAI() {
  if (!app.ai?.configured) return;
  const button = $("retry-ai");
  button.disabled = true;
  button.textContent = "ИИ-мастер отвечает…";
  try {
    const result = await api("/api/session/retry", { method: "POST", body: "{}", timeoutMs: GM_REQUEST_TIMEOUT_MS });
    app.session = result.session;
    app.ai = result.ai || app.ai;
    app.turnNotice = "";
    renderSession();
  } catch (error) {
    if (error.body?.session) {
      app.session = error.body.session;
      app.ai = error.body.ai || app.ai;
      renderSession();
    }
    if (error.network) await recoverGmAfterNetworkIssue();
    else if (error.body?.error) {
      app.turnNotice = error.message;
      if (app.session) renderSession();
    }
    showToast(error.message, true);
  }
  finally {
    const pendingInfo = pendingActionInfo(app.session);
    button.disabled = false;
    button.textContent = pendingInfo?.fromRoll ? "Продолжить после броска →" : "Продолжить сцену →";
  }
}
async function resolveTrackerProposal(proposalId, action, button) {
  const card = button.closest(".tracker-proposal");
  card?.querySelectorAll("button").forEach((item) => { item.disabled = true; });
  try {
    const result = await api(`/api/session/state-proposals/${action}`, {
      method: "POST",
      body: JSON.stringify({ proposalId }),
    });
    app.session = result.session;
    renderSession();
    showToast(action === "accept" && result.session?.lifecycle?.status === "completed"
      ? "Кампания завершена. Итог сохранён в журнале."
      : action === "accept" ? "Трекер кампании обновлён." : "Предложение отклонено.");
  } catch (error) {
    card?.querySelectorAll("button").forEach((item) => { item.disabled = false; });
    showToast(error.message, true);
  }
}
async function openTrackerDialog() {
  const tracker = app.session?.tracker || { objective: "" };
  $("tracker-edit-objective").value = tracker.objective || "";
  $("tracker-new-clue").value = "";
  $("tracker-contact-name").value = "";
  $("tracker-contact-detail").value = "";
  $("tracker-dialog").showModal();
}
async function saveTracker(event) {
  event.preventDefault();
  const objective = $("tracker-edit-objective").value.trim();
  const clue = $("tracker-new-clue").value.trim();
  const contactName = $("tracker-contact-name").value.trim();
  const contactDetail = $("tracker-contact-detail").value.trim();
  if (contactDetail && !contactName) return showToast("Для подробности укажи имя контакта.", true);
  const addContacts = contactName ? [{ name: contactName, detail: contactDetail }] : [];
  const button = $("tracker-form").querySelector("[type=submit]");
  button.disabled = true;
  try {
    const result = await api("/api/session/tracker", {
      method: "POST",
      body: JSON.stringify({ objective, addClues: clue ? [clue] : [], addContacts }),
    });
    app.session = result.session;
    $("tracker-dialog").close();
    renderSession();
    showToast("Трекер обновлён.");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
}
async function sendCombatRequest(path, payload, formatMessage) {
  if (app.busy) return;
  app.busy = true;
  renderSession();
  try {
    const result = await api(path, { method: "POST", body: JSON.stringify(payload) });
    app.session = result.session;
    renderSession();
    showToast(formatMessage(result));
    return result;
  } catch (error) {
    showToast(error.message, true);
    return null;
  } finally {
    app.busy = false;
    renderSession();
  }
}
function openWeaponAttack(index) {
  const weapon = app.session?.character?.sheet?.weapons?.[index];
  if (!weapon) return showToast("Оружие не найдено в текущем листе.", true);
  const definition = findSkillDefinition(weapon.skill);
  if (!definition) return showToast("Укажи для оружия навык из каталога, затем сохрани лист.", true);
  const attackLimit = maxWeaponAttacks(weapon.rof);
  $("weapon-attack-index").value = String(index);
  $("weapon-attack-summary").textContent = `${weapon.name} · ${definition.name} · урон ${weapon.damage || "не указан"} · СКОР ${weapon.rof || 1} · ${weapon.capacity > 0 ? `${weapon.ammo}/${weapon.capacity} патронов` : "боезапас не отслеживается"}`;
  $("weapon-attack-target-name").value = "";
  $("weapon-attack-range-category").value = weaponRangeCategory(weapon);
  $("weapon-attack-distance").value = "";
  $("weapon-attack-dv").value = "";
  updateWeaponAttackDv();
  const targetSelect = $("weapon-attack-combatant");
  targetSelect.replaceChildren(new Option("Не выбрана · урон не отслеживается", ""));
  const combatants = app.session?.combat?.active ? app.session.combat.combatants || [] : [];
  for (const combatant of combatants.filter((item) => !item.isPlayer)) {
    const option = new Option(`${combatant.name} · ${combatantStatusText(combatant)}`, combatant.id);
    option.dataset.name = combatant.name;
    targetSelect.add(option);
  }
  const countSelect = $("weapon-attack-count");
  countSelect.replaceChildren(...Array.from({ length: attackLimit }, (_, index) => new Option(String(index + 1), String(index + 1))));
  countSelect.value = "1";
  countSelect.disabled = attackLimit === 1;
  $("weapon-attack-dialog").showModal();
  targetSelect.focus();
}
async function submitWeaponAttack(event) {
  event.preventDefault();
  if (app.busy) return;
  const targetSelect = $("weapon-attack-combatant");
  const selectedTarget = targetSelect.selectedOptions[0];
  const targetName = $("weapon-attack-target-name").value.trim() || selectedTarget?.dataset.name || "";
  const attackPayload = {
    weaponIndex: Number($("weapon-attack-index").value),
    target: Number($("weapon-attack-dv").value),
    targetName,
    targetCombatantId: targetSelect.value,
    attackCount: Number($("weapon-attack-count").value || 1),
  };
  const fingerprint = JSON.stringify(attackPayload);
  if (app.pendingAttackFingerprint !== fingerprint) {
    app.pendingAttackFingerprint = fingerprint;
    app.pendingAttackRequestId = makeTurnRequestId();
  }
  const requestId = app.pendingAttackRequestId;
  const button = $("weapon-attack-form").querySelector("[type=submit]");
  app.busy = true;
  button.disabled = true;
  button.textContent = "Бросаю атаку…";
  try {
    const result = await api("/api/session/combat/attack", {
      method: "POST",
      body: JSON.stringify({ ...attackPayload, requestId }),
      timeoutMs: GM_REQUEST_TIMEOUT_MS,
    });
    app.session = result.session;
    app.ai = result.ai || app.ai;
    app.pendingAttackRequestId = null;
    app.pendingAttackFingerprint = null;
    $("weapon-attack-dialog").close();
    renderSession();
    const ammoText = result.weapon.capacity > 0 ? ` · патроны ${result.weapon.ammo}/${result.weapon.capacity}` : "";
    const shotsText = (result.attackResults || [result]).map((item) => {
      const roll = item.roll || result.roll;
      return `${roll.total} ${roll.success ? "попадание" : "промах"}${item.damageRoll ? ` · урон ${item.damageRoll.total}` : ""}`;
    }).join("; ");
    const targetStatus = result.targetCombatant ? ` · ${combatantStatusText(result.targetCombatant)}` : "";
    const damageError = result.damageError ? ` · Автоурон не применён: ${result.damageError}` : "";
    showToast(`Атаки: ${shotsText}${targetStatus}${ammoText}${damageError}. ИИ-мастер ответил.`, Boolean(result.damageError));
  } catch (error) {
    if (error.body?.session) {
      app.session = error.body.session;
      app.ai = error.body.ai || app.ai;
      app.pendingAttackRequestId = null;
      app.pendingAttackFingerprint = null;
      renderSession();
      if (error.body.roll || error.body.attackAlreadyApplied) $("weapon-attack-dialog").close();
    }
    if (error.network) await recoverGmAfterNetworkIssue();
    showToast(error.body?.attackAlreadyApplied
      ? "Повтор не выполнен: эта атака уже записана в журнале."
      : error.body?.roll
        ? `Атака и боезапас сохранены, но ИИ-мастер не ответил: ${error.message}`
        : error.message, true);
  } finally {
    app.busy = false;
    button.disabled = false;
    button.textContent = "Бросить атаку";
    renderSession();
  }
}
function submitDamage(event) {
  event.preventDefault();
  return sendCombatRequest("/api/session/combat/damage", {
    amount: Number($("damage-amount").value),
    zone: $("damage-zone").value,
    ignoreArmor: $("damage-ignore-armor").checked,
  }, (result) => {
    const damage = result.damage;
    const armorText = damage.armorAblated ? "Броня потеряла 1 ОС." : damage.armorAbsorbed ? "Броня поглотила урон без абляции." : "Броня не сработала.";
    return `Потеряно ${damage.hpLost} ПЗ. ${armorText} ${damage.woundState}.`;
  });
}
function submitHealing(event) {
  event.preventDefault();
  return sendCombatRequest("/api/session/combat/heal", { amount: Number($("healing-amount").value) }, (result) =>
    `Восстановлено ${result.healing.healed} ПЗ. ${result.healing.woundState}.`);
}
function openArmorDialog() {
  const armor = app.session?.character?.armor || { body: { max: 0 }, head: { max: 0 } };
  $("armor-body-input").value = armor.body?.max ?? 0;
  $("armor-head-input").value = armor.head?.max ?? 0;
  $("armor-dialog").showModal();
}
async function saveArmor(event) {
  event.preventDefault();
  const result = await sendCombatRequest("/api/session/combat/armor", {
    bodySp: Number($("armor-body-input").value),
    headSp: Number($("armor-head-input").value),
  }, () => "Броня выставлена на указанную ОС.");
  if (result) $("armor-dialog").close();
}
async function newCampaign() {
  showStart();
  try { await refreshCampaigns(); } catch (error) { showToast(error.message, true); }
}
function init() {
  $("solo-start-form").addEventListener("submit", startSession);
  $("action-form").addEventListener("submit", submitTurn);
  $("character-form").addEventListener("submit", saveCharacter);
  $("roll-form").addEventListener("submit", submitRoll);
  $("weapon-attack-form").addEventListener("submit", submitWeaponAttack);
  $("weapon-attack-combatant").addEventListener("change", (event) => {
    const selected = event.target.selectedOptions[0];
    if (selected?.dataset.name) $("weapon-attack-target-name").value = selected.dataset.name;
  });
  $("weapon-attack-range-category").addEventListener("change", updateWeaponAttackDv);
  $("weapon-attack-distance").addEventListener("change", updateWeaponAttackDv);
  $("weapon-attack-dv").addEventListener("input", () => {
    if ($("weapon-attack-dv").value) $("weapon-attack-dv-note").textContent = "СЛ можно изменить вручную для ситуационных модификаторов.";
  });
  $("damage-form").addEventListener("submit", submitDamage);
  $("healing-form").addEventListener("submit", submitHealing);
  $("armor-form").addEventListener("submit", saveArmor);
  $("edit-armor").addEventListener("click", openArmorDialog);
  $("initiative-open").addEventListener("click", openInitiativeDialog);
  $("initiative-form").addEventListener("submit", startCombat);
  $("initiative-add-npc").addEventListener("click", () => addInitiativeNpc());
  $("initiative-add-template").addEventListener("click", addNpcFromTemplate);
  $("initiative-load-encounter").addEventListener("click", loadEncounterPreset);
  $("initiative-save-encounter").addEventListener("click", saveEncounterPreset);
  $("initiative-npc-list").addEventListener("click", (event) => {
    const saveButton = event.target.closest("[data-save-initiative-template]");
    if (saveButton) saveNpcTemplate(saveButton);
    const removeButton = event.target.closest("[data-remove-initiative-npc]");
    if (removeButton) removeButton.closest(".initiative-npc-row").remove();
  });
  $("initiative-next").addEventListener("click", advanceCombat);
  $("create-character").addEventListener("click", openCharacterDialog);
  $("edit-character").addEventListener("click", openCharacterDialog);
  $("create-character-inline").addEventListener("click", openCharacterDialog);
  $("kuznitsa-save-return").addEventListener("click", saveNativeRedAndReturn);
  // Esc/back просто закрывает конструктор: черновик уже сохранён в localStorage (forge24.v1.<id>).
  $("kuznitsa-dialog").addEventListener("cancel", () => {
    window.clearTimeout(app.nativeSaveTimer);
  });
  window.addEventListener("storage", handleNativeRedStorage);
  $("new-campaign").addEventListener("click", newCampaign);
  $("campaign-backup-open").addEventListener("click", () => $("campaign-backup-dialog").showModal());
  $("campaign-backup-export").addEventListener("click", downloadCampaignBackup);
  $("campaign-backup-import").addEventListener("click", () => $("campaign-backup-file").click());
  $("campaign-backup-file").addEventListener("change", (event) => restoreCampaignBackup(event.target.files?.[0]));
  $("edit-tracker").addEventListener("click", openTrackerDialog);
  $("tracker-form").addEventListener("submit", saveTracker);
  $("retry-ai").addEventListener("click", retryAI);
  $("tracker-proposals").addEventListener("click", (event) => {
    const button = event.target.closest("[data-proposal-action]");
    if (!button) return;
    resolveTrackerProposal(button.dataset.proposalId, button.dataset.proposalAction, button);
  });
  $("open-rules").addEventListener("click", () => $("rules-dialog").showModal());
  $("open-map").addEventListener("click", openMapDialog);
  $("campaign-grid").addEventListener("click", (event) => {
    const card = event.target.closest("[data-campaign-select]");
    if (card) selectCampaign(card.dataset.campaignSelect);
  });
  $("saved-campaigns").addEventListener("click", (event) => {
    const activate = event.target.closest("[data-activate-campaign]");
    if (activate) { activateCampaign(activate.dataset.activateCampaign); return; }
    const removeButton = event.target.closest("[data-delete-campaign]");
    if (removeButton) deleteCampaign(removeButton.dataset.deleteCampaign);
  });
  $("solo-campaign-name").addEventListener("input", (event) => { event.target.dataset.touched = "1"; });
  $("open-ai-setup").addEventListener("click", () => $("ai-dialog").showModal());
  document.querySelectorAll("[data-close-dialog]").forEach((button) => button.addEventListener("click", () => $(button.dataset.closeDialog).close()));
  document.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => setActiveView(button.dataset.view)));
  $("character-template").addEventListener("change", (event) => {
    const role = event.target.value;
    if (!role) return;
    if (app.session?.character && !app.characterPresetApplied && !window.confirm("Применить шаблон? Текущие характеристики и ранги навыков будут заменены.")) {
      event.target.value = "";
      return;
    }
    applyCharacterPreset(role, $("character-template-roll").value);
  });
  $("character-template-roll").addEventListener("change", () => {
    const role = $("character-template").value;
    if (role) applyCharacterPreset(role, $("character-template-roll").value);
  });
  $("character-role").addEventListener("change", (event) => {
    if (!app.characterPresetApplied) $("character-template").value = event.target.value;
  });
  $("roll-skill-name").addEventListener("change", () => {
    const definition = findSkillDefinition($("roll-skill-name").value);
    const saved = app.session?.character?.skills;
    if (!saved || !Object.prototype.hasOwnProperty.call(saved, definition?.name || "")) $("roll-skill").value = 0;
    updateRollSkillPreview();
  });
  $("roll-skill").addEventListener("input", updateRollSkillPreview);
  $("action-text").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("action-form").requestSubmit(); }
  });
  loadState().catch((error) => { showToast(`Не удалось загрузить кампанию: ${error.message}`, true); });
}
document.addEventListener("DOMContentLoaded", init);
