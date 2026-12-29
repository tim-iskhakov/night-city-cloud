const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const sourcePath = path.join(__dirname, "..", "web", "solo.js");
const source = fs.readFileSync(sourcePath, "utf8");
const htmlPath = path.join(__dirname, "..", "web", "solo.html");
const html = fs.readFileSync(htmlPath, "utf8");
const cssPath = path.join(__dirname, "..", "web", "night-city-ui.css");
const css = fs.readFileSync(cssPath, "utf8");
const kuznitsaPath = path.join(__dirname, "..", "web", "kuznitsa", "app.js");
const kuznitsaSource = fs.readFileSync(kuznitsaPath, "utf8");
const sandbox = { document: { addEventListener() {} } };
vm.runInNewContext(`${source}\nglobalThis.__editorValue = characterSheetEditorValue; globalThis.__exportCharacter = exportCharacterPayload; globalThis.__parseCharacterImport = parseCharacterImport; globalThis.__maxWeaponAttacks = maxWeaponAttacks; globalThis.__combatantStatusText = combatantStatusText; globalThis.__mergeNativeRedCharacter = mergeNativeRedCharacter; globalThis.__weaponRangeCategory = weaponRangeCategory; globalThis.__rangeDv = rangeDv; globalThis.__nativeRedSyncCanCommit = typeof nativeRedSyncCanCommit === "function" ? nativeRedSyncCanCommit : undefined; globalThis.__nativeRedCampaignName = typeof nativeRedCampaignName === "function" ? nativeRedCampaignName : undefined; globalThis.__nativeRedDraftShouldBePreserved = typeof nativeRedDraftShouldBePreserved === "function" ? nativeRedDraftShouldBePreserved : undefined; globalThis.__availableNpcTemplates = typeof availableNpcTemplates === "function" ? availableNpcTemplates : undefined;`, sandbox, { filename: sourcePath });

test("injuries and addictions reopen as separate textarea lines", () => {
  const value = sandbox.__editorValue(["Первая запись", "Вторая запись"]);
  assert.equal(value, "Первая запись\nВторая запись");
  assert.deepEqual(value.split("\n"), ["Первая запись", "Вторая запись"]);
});

test("missing optional sheet field reopens as an empty value", () => {
  assert.equal(sandbox.__editorValue(undefined), "");
});

test("weapon attack count respects ROF but never exceeds two attacks per action", () => {
  assert.equal(sandbox.__maxWeaponAttacks(1), 1);
  assert.equal(sandbox.__maxWeaponAttacks(2), 2);
  assert.equal(sandbox.__maxWeaponAttacks(10), 2);
});

test("tracked NPC status shows current HP and separate body/head armor", () => {
  assert.equal(sandbox.__combatantStatusText({
    isPlayer: false,
    hp: 11,
    maxHp: 24,
    armor: { body: { current: 2 }, head: { current: 4 } },
  }), "ПЗ 11/24 · ОС Т 2 · Г 4");
});

test("legacy NPC without tracked HP displays a manual tracking note", () => {
  assert.equal(sandbox.__combatantStatusText({ isPlayer: false }), "ПЗ не отслеживаются · ОС не отслеживается");
});

test("character backup exports a versioned wrapper without sharing mutable data", () => {
  const character = { name: "Мика", role: "Соло", sheet: { weapons: [{ name: "Пистолет", ammo: 6 }] } };
  const backup = sandbox.__exportCharacter(character);
  assert.equal(backup.format, "cyberpunk-red-character");
  assert.equal(backup.version, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(backup.character)), character);
  backup.character.sheet.weapons[0].ammo = 0;
  assert.equal(character.sheet.weapons[0].ammo, 6);
});

test("character import accepts the versioned format and legacy raw character JSON", () => {
  const character = { name: "Мика", role: "Соло", hp: 0, maxHp: 40 };
  assert.deepEqual(JSON.parse(JSON.stringify(sandbox.__parseCharacterImport(JSON.stringify({ format: "cyberpunk-red-character", version: 1, character })))), character);
  assert.deepEqual(JSON.parse(JSON.stringify(sandbox.__parseCharacterImport(JSON.stringify(character)))), character);
});

test("character import rejects malformed or unsupported backups with clear messages", () => {
  assert.throws(() => sandbox.__parseCharacterImport("{"), /JSON/i);
  assert.throws(() => sandbox.__parseCharacterImport(JSON.stringify({ format: "cyberpunk-red-character", version: 9, character: {} })), /верс/i);
  assert.throws(() => sandbox.__parseCharacterImport(JSON.stringify({ format: "other", version: 1, character: {} })), /формат/i);
});

test("weapon range category uses native profile before conservative name inference", () => {
  assert.equal(sandbox.__weaponRangeCategory({ name: "Unknown", nativeKey: "assault.normal:1" }), "assault");
  assert.equal(sandbox.__weaponRangeCategory({ name: "Тяжёлый пистолет" }), "pistol");
  assert.equal(sandbox.__weaponRangeCategory({ name: "Оружие" }), "");
});

test("range DV follows the selected weapon range band and rejects out-of-range shots", () => {
  assert.equal(sandbox.__rangeDv("pistol", 6), 13);
  assert.equal(sandbox.__rangeDv("pistol", 7), 15);
  assert.equal(sandbox.__rangeDv("assault", 26), 13);
  assert.equal(sandbox.__rangeDv("shotgun-shells", 7), null);
  assert.equal(sandbox.__rangeDv("unknown", 10), null);
});

test("range DV covers every supported weapon category and all eight distance bands", () => {
  const distances = [6, 12, 25, 50, 100, 200, 400, 800];
  const expected = {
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
  for (const [category, values] of Object.entries(expected)) {
    assert.deepEqual(distances.map((distance) => sandbox.__rangeDv(category, distance)), values, category);
  }
  assert.equal(sandbox.__rangeDv("pistol", ""), null);
  assert.equal(sandbox.__rangeDv("pistol", 801), null);
});

test("weapon attack dialog offers range category, distance, and editable DV", () => {
  assert.match(html, /id="weapon-attack-range-category"/);
  assert.match(html, /id="weapon-attack-distance"/);
  assert.match(html, /id="weapon-attack-dv-note"/);
  assert.match(html, /id="weapon-attack-dv"[^>]*type="number"/);
});

test("scene transcript is above a dedicated composer in the scene markup", () => {
  const sceneStart = html.indexOf('<section id="scene-section"');
  const sceneEnd = html.indexOf('</section>', html.indexOf('id="scene-feed"'));
  const scene = html.slice(sceneStart, sceneEnd);
  assert.ok(sceneStart >= 0, "scene section exists");
  assert.ok(scene.indexOf('id="scene-feed"') >= 0, "transcript exists");
  assert.ok(scene.indexOf('id="scene-feed"') < scene.indexOf('id="action-form"'), "transcript precedes input composer");
  assert.match(scene, /class="play-panel solo-action-panel scene-composer"/);
});

test("active scene keeps the transcript above a sticky composer on mobile", () => {
  assert.match(css, /\.scene-section\s*\{[^}]*min-height:/s);
  assert.match(css, /\.scene-dock\s*\{[^}]*position:\s*sticky/s);
  assert.match(css, /\.scene-feed\s*\{[^}]*display:\s*flex/s);
  assert.match(css, /\.action-form textarea\s*\{[^}]*min-height:/s);
  assert.match(css, /\.nav-rail\s*\{[^}]*position:\s*fixed/s);
});

test("initiative dialog exposes reusable NPC templates and saves custom tracker rows", () => {
  assert.match(html, /id="initiative-template-select"/);
  assert.match(html, /id="initiative-add-template"/);
  assert.match(source, /data-save-initiative-template/);
  assert.match(source, /\/api\/session\/combat\/npc-template/);
});

test("initiative dialog exposes reusable encounter presets and campaign persistence", () => {
  assert.match(html, /id="initiative-encounter-select"/);
  assert.match(html, /id="initiative-load-encounter"/);
  assert.match(html, /id="initiative-encounter-name"/);
  assert.match(html, /id="initiative-save-encounter"/);
  assert.match(source, /function renderEncounterPresetOptions\(\)/);
  assert.match(source, /function loadEncounterPreset\(\)/);
  assert.match(source, /async function saveEncounterPreset\(\)/);
  assert.match(source, /\/api\/session\/combat\/encounter-preset/);
});

test("campaign backup UI exports and restores a full campaign with replacement warning", () => {
  assert.match(html, /id="campaign-backup-open"/);
  assert.match(html, /id="campaign-backup-export"/);
  assert.match(html, /id="campaign-backup-import"/);
  assert.match(html, /id="campaign-backup-file"[^>]*type="file"/);
  assert.match(html, /Восстановление заменит кампанию с тем же ID целиком/);
  assert.match(source, /function exportCampaignPayload\(session\)/);
  assert.match(source, /function parseCampaignBackup\(text\)/);
  assert.match(source, /\/api\/session\/backup\/restore/);
  assert.match(css, /\.icon-button\s*\{[^}]*min-width:\s*44px[^}]*min-height:\s*44px/s);
});

test("initiative NPC template copies validated combat stats into a new tracker row", () => {
  assert.match(source, /function npcTemplateValues\(template\)/);
  assert.match(source, /function addInitiativeNpc\(template = null\)/);
  assert.match(source, /npcTemplateValues\(template\)/);
});

test("Danger Gal Judge is available as a Russian NPC template alongside campaign templates", () => {
  const templatesForCampaign = sandbox.__availableNpcTemplates;
  assert.equal(typeof templatesForCampaign, "function", "the NPC library includes ready-made references");
  const templates = templatesForCampaign([]);
  const judge = templates.find((item) => item.id === "reference-danger-gal-judge");
  assert.ok(judge, "Judge is available without manually entering combat stats");
  assert.deepEqual(JSON.parse(JSON.stringify({ name: judge.name, ref: judge.ref, maxHp: judge.maxHp, bodySp: judge.bodySp, headSp: judge.headSp })), {
    name: "Судья · 6-я улица", ref: 8, maxHp: 40, bodySp: 11, headSp: 7,
  });
  assert.match(judge.notes, /Мини-босс/);
  assert.match(judge.notes, /Источник: Досье Danger Gal, «6-я улица», стр\. 10/);
  const combined = templatesForCampaign([{ id: "custom-1", name: "Мой охранник", ref: 4, maxHp: 20 }]);
  assert.ok(combined.some((item) => item.id === "reference-danger-gal-judge"));
  assert.ok(combined.some((item) => item.id === "custom-1"));
});

test("Danger Gal Davis Squad NPCs are available in Russian with sourced combat stats", () => {
  const templates = sandbox.__availableNpcTemplates([]);
  const byId = new Map(templates.map((item) => [item.id, item]));
  const expected = [
    ["reference-danger-gal-coldfire", "Колдфаер · 6-я улица", 8, 45, 13, 11, 11],
    ["reference-danger-gal-breacher", "Бричер · 6-я улица", 4, 40, 11, 11, 12],
    ["reference-danger-gal-tuktuk", "Тук!Тук! · 6-я улица", 5, 40, 7, 7, 13],
    ["reference-danger-gal-sryv", "Срыв · 6-я улица", 4, 30, 7, 7, 14],
  ];
  for (const [id, name, ref, maxHp, bodySp, headSp, page] of expected) {
    const template = byId.get(id);
    assert.ok(template, `${name} is available as an NPC template`);
    assert.deepEqual(
      JSON.parse(JSON.stringify({ name: template.name, ref: template.ref, maxHp: template.maxHp, bodySp: template.bodySp, headSp: template.headSp })),
      { name, ref, maxHp, bodySp, headSp },
    );
    assert.ok(template.notes.includes(`Источник: Досье Danger Gal, «6-я улица», стр. ${page}`));
  }
});

test("closing Kuznitsa does not cancel a queued native RED campaign save", () => {
  const canCommit = sandbox.__nativeRedSyncCanCommit;
  assert.equal(typeof canCommit, "function", "the sync commit guard is available");
  assert.equal(canCommit({ dialogOpen: false, characterId: "native-1", activeCharacterId: "native-1", hasSession: true }), true);
  assert.equal(canCommit({ dialogOpen: false, characterId: "old-id", activeCharacterId: "native-1", hasSession: true }), false);
  assert.equal(canCommit({ dialogOpen: false, characterId: "native-1", activeCharacterId: "native-1", hasSession: false }), false);
});

test("native RED campaign save requires and trims the character nickname", () => {
  const getName = sandbox.__nativeRedCampaignName;
  assert.equal(typeof getName, "function", "the campaign nickname helper is available");
  assert.equal(getName({ name: "  Nova  " }), "Nova");
  assert.equal(getName({ name: "  " }), "");
  assert.equal(getName(null), "");
});

test("native RED draft remains available when no campaign character exists", () => {
  const preserve = sandbox.__nativeRedDraftShouldBePreserved;
  assert.equal(typeof preserve, "function", "draft preservation helper is available");
  assert.equal(preserve(null, '{"system":"red"}'), true);
  assert.equal(preserve({ name: "Existing" }, '{"system":"red"}'), false);
  assert.equal(preserve(null, ""), false);
});

test("character panel opens the Kuznitsa builder natively in a shadow root, native editor stays as fallback", () => {
  assert.match(html, /id="kuznitsa-dialog"/);
  assert.match(html, /id="kuznitsa-save-return"/);
  assert.match(html, /id="kuznitsa-mount"/);
  assert.doesNotMatch(html, /kuznitsa-frame/);
  assert.match(source, /function openCharacterDialog\(\)/);
  assert.match(source, /openKuznitsa\(\{ container: \$\("kuznitsa-mount"\)/);
  assert.match(source, /function openNativeCharacterDialog\(\)/);
  assert.match(source, /\$\("character-dialog"\)\.showModal\(\)/);
});

test("Kuznitsa host exposes an explicit save-and-return action", () => {
  assert.match(html, /id="kuznitsa-save-return"/);
  assert.match(html, /Сохранить[^<]{0,40}в игру/);
  assert.match(source, /async function saveNativeRedAndReturn\(\)/);
});

test("missing RED nickname from the sheet opens the builder identity step and focuses the name field", () => {
  const focusName = source.match(/async function focusNativeRedName\(\) \{[\s\S]*?\n\}/)?.[0] || "";
  assert.match(focusName, /openKuznitsa\(\{[^}]*builder: true/);
  assert.match(focusName, /\[data-text="name"\]/);
  assert.match(kuznitsaSource, /const startAtBuilder = hostParams\.get\('builder'\) === '1'/);
  assert.match(kuznitsaSource, /return use\(id, selected, startAtBuilder \? 0 : 8\)/);
});

test("Kuznitsa fork is RED-only and mounts without an iframe", () => {
  const loader = fs.readFileSync(path.join(__dirname, "..", "web", "kuznitsa-loader.js"), "utf8");
  assert.match(loader, /attachShadow\(\{ mode: "open" \}\)/);
  assert.match(loader, /__kzShadowRoot/);
  assert.match(loader, /touch-action:\s*pan-y pinch-zoom/);
  assert.match(loader, /:is\(input:not\(\[type="checkbox"\]\):not\(\[type="radio"\]\), select, textarea\)[\s\S]*font-size:\s*16px/);
  assert.doesNotMatch(loader, /touch-action:\s*pan-y;/);
  assert.match(kuznitsaSource, /import \{ kzDocument as document \} from '\.\/kz-dom\.js'/);
  const index = fs.readFileSync(path.join(__dirname, "..", "web", "kuznitsa", "index.html"), "utf8");
  assert.doesNotMatch(index, /dnd-14\.css|pf2\.css/);
  assert.match(index, /\.\/red\.css/);
  const root = path.join(__dirname, "..", "web", "kuznitsa");
  const rootModules = fs.readdirSync(root).filter((name) => name.endsWith(".js"));
  assert.ok(!rootModules.some((name) => /^(dnd|pf2)/.test(name)), "no D&D/PF2 modules at the root");
  assert.ok(fs.existsSync(path.join(root, "red.js")), "RED module present");
  assert.ok(fs.existsSync(path.join(root, "stubs", "dnd-14.js")), "removed-system references live in stubs/ only");
  assert.ok(!fs.existsSync(path.join(root, "assets", "dnd14-mark.svg")), "D&D assets removed");
  assert.ok(!fs.existsSync(path.join(root, "dnd-14.css")), "D&D styles removed");
});

test("campaign picker, saved campaigns, map, rules and GM memory containers exist", () => {
  assert.match(html, /id="campaign-grid"/);
  assert.match(html, /id="campaign-selected"/);
  assert.match(html, /id="saved-campaigns"/);
  assert.match(html, /id="open-map"/);
  assert.match(html, /id="map-dialog"/);
  assert.match(html, /id="rules-body"/);
  assert.match(html, /id="gm-memory-list"/);
  assert.match(source, /function renderCampaignPicker\(\)/);
  assert.match(source, /function activateCampaign\(campaignId\)/);
  assert.match(source, /function openMapDialog\(\)/);
  assert.match(source, /function renderRulesDigest\(\)/);
  assert.match(source, /frame\.src = "\.\/map\/index\.html\?campaign=1"/);
  assert.match(source, /night-city-campaign-points/);
});

test("campaign map mode hides global POIs and forces the Russian campaign view", () => {
  const mapSource = fs.readFileSync(path.join(__dirname, "..", "..", "external", "night-city-map", "src", "main.ts"), "utf8");
  assert.match(mapSource, /const campaignMode = new URLSearchParams\(window\.location\.search\)\.get\('campaign'\) === '1'/);
  assert.match(mapSource, /markerLayer\.setVisible\(!campaignMode && !gpsActive\)/);
  assert.match(mapSource, /labelLayer\.setVisible\(!campaignMode && !gpsActive\)/);
  assert.match(mapSource, /let selectedLanguage = campaignMode \? 'ru' : language\.value/);
  assert.match(mapSource, /event\.data\?\.type === 'night-city-campaign-points'/);
});

test("GM network failures are converted into Russian recovery guidance", () => {
  assert.match(source, /Соединение с сервером прервалось\. Ход мог сохраниться/);
  assert.match(source, /Не отправляй ход повторно/);
  assert.match(source, /const GM_REQUEST_TIMEOUT_MS = 100000;/);
  assert.match(source, /timeoutMs: GM_REQUEST_TIMEOUT_MS/);
  assert.match(source, /async function recoverGmAfterNetworkIssue\(\)/);
  assert.doesNotMatch(source, /timeoutMs: 55000/);
});

test("scene view and GM replies scroll to the latest action and input", () => {
  assert.match(source, /function scrollSceneToLatest\(\)/);
  assert.match(source, /const target = document\.querySelector\("\.scene-dock"\)/);
  assert.match(source, /target\?\.scrollIntoView\?\.\(\{ block: "end", inline: "nearest", behavior: "instant" \}\)/);
  assert.match(source, /if \(view === "scene"\) scrollSceneToLatest\(\);/);
  assert.match(source, /feed\.scrollTop = feed\.scrollHeight;\s*\n\s*scrollSceneToLatest\(\);/);
  assert.match(source, /window\.scrollTo\(\{ top: maxTop, behavior: "instant" \}\)/);
  assert.match(source, /focusLatest\(\);\s*\n\s*window\.requestAnimationFrame\(focusLatest\);\s*\n\s*window\.setTimeout\(focusLatest, 60\);/);
  assert.match(source, /ИИ-мастер ещё готовит ответ/);
  assert.match(source, /button\.textContent = pendingInfo\?\.fromRoll \? "Продолжить после броска →" : "Продолжить сцену →";/);
  assert.match(html, /id="retry-ai"[^>]*>Продолжить сцену →</);
  assert.match(source, /«Продолжить после броска»/);
  assert.match(source, /«Продолжить сцену»/);
});

test("a pending GM check locks the target field", () => {
  assert.match(source, /\$\("roll-target"\)\.disabled = true;/);
});

test("native RED sheet updates campaign fields and preserves legacy structured sheet data", () => {
  const old = {
    name: "Old", role: "Техник", hp: 10, maxHp: 20, stats: { INT: 5 }, skills: { "Рукопашный бой": 1 },
    sheet: { weapons: [{ name: "Старый пистолет" }], gearItems: [{ name: "Аптечка" }], roleAbility: { notes: "оставить" } },
  };
  const native = {
    system: "red", version: 1, name: "Мика", role: "solo", rank: 5,
    stats: { ИНТ: 6, РЕФ: 8, ЛВК: 6, ТЕХ: 5, КРУТ: 6, ВОЛЯ: 7, УДЧ: 5, СКО: 6, ТЕЛО: 6, ЭМП: 5 },
    skills: { "Рукопашный бой": 3 }, damage: 2, loss: 4, spentLuck: 1, money: 300, ip: 20, reputation: 2,
    gear: "Пистолет", implants: "Нейропорт", story: "Биография", notes: "Цель", injuries: "Травма\nЗависимость",
  };
  const derived = {
    hp: 40, current: 38, humanity: 46, luck: 4, ranks: { solo: 5 },
    gear: { sp: { body: 7, head: 4 }, durability: { body: 11, head: 7 } },
  };
  const updated = sandbox.__mergeNativeRedCharacter(old, native, derived, { solo: ["Соло", "Боевое чутьё"] }, [
    { name: "Рукопашный бой" }, { name: "Скрытность" },
  ]);

  assert.equal(updated.name, "Мика");
  assert.equal(updated.role, "Соло");
  assert.equal(updated.hp, 38);
  assert.equal(updated.maxHp, 40);
  assert.equal(updated.humanity, 46);
  assert.equal(updated.luck, 4);
  assert.equal(updated.stats.REF, 8);
  assert.equal(updated.skills["Рукопашный бой"], 3);
  assert.equal(updated.skills.Скрытность, 0);
  assert.deepEqual(JSON.parse(JSON.stringify(updated.armor)), {
    body: { current: 7, max: 11 }, head: { current: 4, max: 7 },
  });
  assert.equal(updated.sheet.weapons[0].name, "Старый пистолет");
  assert.equal(updated.sheet.gearItems[0].name, "Аптечка");
  assert.equal(updated.sheet.roleAbility.name, "Боевое чутьё");
  assert.equal(updated.sheet.roleAbility.rank, 5);
  assert.equal(updated.sheet.eddies, 300);
  assert.equal(updated.sheet.improvementPoints, 20);
  assert.equal(updated.gear, "Пистолет");
  assert.equal(updated.cyberware, "Нейропорт");
  assert.equal(updated.biography, "Биография");
  assert.equal(updated.redNative, native);
});

test("client ids use a non-secure-context UUID fallback", () => {
  assert.match(source, /function generateUuid\(\)/);
  assert.match(source, /\(storedId \|\| generateUuid\(\)\)/);
  const kuznitsaApp = fs.readFileSync(path.join(__dirname, "..", "web", "kuznitsa", "app.js"), "utf8");
  assert.match(kuznitsaApp, /import \{ newUuid \} from '\.\/kz-uuid\.js'/);
  assert.ok(!kuznitsaApp.includes("crypto.randomUUID()"), "kuznitsa app.js uses the newUuid fallback");
  const uuid = fs.readFileSync(path.join(__dirname, "..", "web", "kuznitsa", "kz-uuid.js"), "utf8");
  assert.match(uuid, /getRandomValues/);
});

test("start layout puts the CTA in the form column and dialogs keep their own widths", () => {
  assert.match(css, /grid-template-areas:\s*"copy picker" "form picker" "form saved"/);
  assert.match(html, /<section class="launch-copy">[\s\S]*<section class="campaign-picker"[\s\S]*<section id="saved-campaigns-section"[\s\S]*<section class="launch-forms solo-start-form-wrap">/);
  assert.match(css, /dialog\.map-dialog\s*\{[^}]*width:\s*min\(1280px/s);
  assert.match(css, /dialog\.kuznitsa-dialog\s*\{[^}]*width:\s*min\(1280px/s);
  assert.match(css, /#solo-game \.provider-card\s*\{\s*display:\s*none;\s*\}/);
  assert.match(html, /ЛОКАЛЬНЫЙ СЕРВЕР/);
  assert.match(html, /Начать кампанию <span aria-hidden="true">→<\/span>/);
});

test("composer is locked without a character and the reply-hint wording is unified", () => {
  assert.match(source, /const hasHero = Boolean\(app\.session\.character\)/);
  assert.match(source, /\$\("action-text"\)\.disabled = !hasHero \|\| completed/);
  assert.match(source, /\$\("send-turn"\)\.disabled = !hasHero \|\| completed/);
  assert.match(source, /Сначала создай лист персонажа — без него ход не отправить\./);
  assert.match(html, /aria-labelledby="action-title"/);
  assert.match(html, /id="action-title"/);
  assert.match(source, /Ответ появится здесь и сохранится в журнале\./);
  assert.match(html, /id="retry-ai"[^>]*>[^<]*Продолжить сцену/);
  assert.match(html, /id="no-character-hint"/);
});

test("Kuznitsa dialog closes without saving and Esc no longer triggers save", () => {
  assert.match(html, /data-close-dialog="kuznitsa-dialog"[^>]*aria-label="Закрыть конструктор"/);
  const cancelBlock = source.match(/\$\("kuznitsa-dialog"\)\.addEventListener\("cancel",[\s\S]*?\n  \}\);/)?.[0] || "";
  assert.ok(cancelBlock.length > 0, "cancel handler exists");
  assert.ok(!cancelBlock.includes("saveNativeRedAndReturn"), "Esc must not save");
});

test("all dialogs are labelled and the sheet uses the ARIA tabs pattern", () => {
  const dialogTags = [...html.matchAll(/<dialog\b[^>]*>/g)].map((m) => m[0]);
  assert.ok(dialogTags.length >= 10, "all dialogs found");
  for (const tag of dialogTags) {
    assert.match(tag, /aria-labelledby="[^"]+"/, `dialog needs aria-labelledby: ${tag.slice(0, 60)}`);
  }
  assert.match(source, /role="tablist"/);
  assert.match(source, /role="tab"/);
  assert.match(source, /aria-selected/);
  assert.match(source, /role="tabpanel"/);
  assert.match(source, /function handleCharacterSheetTabKeys/);
});

test("skills filter updates the visible counter and difficulty tag uses a neutral style", () => {
  assert.match(source, /\$\{visible\} из \$\{app\.skillCatalog\.length\}/);
  assert.match(source, /campaign-tag campaign-tag-difficulty/);
  assert.match(css, /\.campaign-tag-difficulty\s*\{/);
});

test("RULE: no 9px/10px type and no inline close-less dialogs (mobile legibility baseline)", () => {
  assert.ok(!/font-size:\s*9px/.test(css), "no 9px font sizes remain");
  assert.ok(!/font-size:\s*10px/.test(css), "no 10px font sizes remain");
  assert.match(css, /\.nav-item \.nav-icon \{ display: none;/);
  assert.match(css, /\.saved-campaign-actions \.button \{ min-height: 44px;/);
});
