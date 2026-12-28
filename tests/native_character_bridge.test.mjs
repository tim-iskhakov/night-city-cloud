import test from "node:test";
import assert from "node:assert/strict";
import { resolveNativeCharacterId, joinLegacyInjuryNotes, mapNativeRedWeapons } from "../web/kuznitsa/night-city-bridge.mjs";

test("legacy injuries and addictions become separate native note lines", () => {
  assert.equal(joinLegacyInjuryNotes(["Нарушение слуха", "Зависимость"], ["Алкоголь", "Стимуляторы"]),
    "Нарушение слуха\nЗависимость\nАлкоголь\nСтимуляторы");
});

test("first character created inside the Night City embed claims the host character id", () => {
  assert.deepEqual(resolveNativeCharacterId(null, "host-character-uuid", false), {
    characterId: "host-character-uuid",
    claimed: true,
  });
});

test("an explicitly selected host character keeps its id and marks the host id claimed", () => {
  assert.deepEqual(resolveNativeCharacterId("host-character-uuid", "host-character-uuid", false), {
    characterId: "host-character-uuid",
    claimed: true,
  });
});

test("standalone characters without a host id are not assigned a host identity", () => {
  assert.deepEqual(resolveNativeCharacterId(null, null, false), {
    characterId: null,
    claimed: false,
  });
});

test("a second new character in the same embedded session does not reuse the host id", () => {
  assert.deepEqual(resolveNativeCharacterId(null, "host-character-uuid", true), {
    characterId: null,
    claimed: true,
  });
});

test("native catalog and custom weapons map into campaign combat while legacy rows remain", () => {
  const native = {
    ammo: { active: { "pistol.normal": 1 } },
    custom: [{ id: 4, kind: "weapon", name: "Кастомный карабин", skill: "Длинноствольное оружие", damage: "3к6+1", ammo: 4, mag: 8, rof: 1 }],
  };
  const derived = { gear: { lines: [{ n: 1, item: { key: "pistol.normal", name: "Средний пистолет", skill: "Короткоствольное оружие" } }] } };
  const combatTools = {
    combatWeapon: (state, key) => ({ key, name: "Средний пистолет", skill: "Короткоствольное оружие", dice: 2, rof: 2, caliber: "medium" }),
    magazine: () => ({ slot: "pistol.normal:1", key: "basic.medium", qty: 7, limit: 12 }),
  };
  const mapped = mapNativeRedWeapons(native, derived, combatTools, [
    { name: "Старый нож", skill: "Холодное оружие", damage: "1d6", rof: 2 },
    { name: "Старый импорт", source: "kuznitsa", nativeKey: "old:key" },
  ]);

  assert.deepEqual(JSON.parse(JSON.stringify(mapped)), [
    { name: "Старый нож", skill: "Холодное оружие", damage: "1d6", rof: 2 },
    { name: "Средний пистолет", type: "Оружие RED", skill: "Короткоствольное оружие", damage: "2d6", ammo: 7, capacity: 12, rof: 2, hands: 1, notes: "", source: "kuznitsa", nativeKey: "pistol.normal:1", nativeAmmoKey: "basic.medium" },
    { name: "Кастомный карабин", type: "Оружие RED", skill: "Длинноствольное оружие", damage: "3d6+1", ammo: 4, capacity: 8, rof: 1, hands: 1, notes: "", source: "kuznitsa", nativeKey: "custom:4" },
  ]);
});
