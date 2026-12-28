export function resolveNativeCharacterId(requestedId, hostCharacterId, hostIdClaimed) {
  if (requestedId) {
    return {
      characterId: requestedId,
      claimed: Boolean(hostIdClaimed || requestedId === hostCharacterId),
    };
  }
  if (hostCharacterId && !hostIdClaimed) {
    return { characterId: hostCharacterId, claimed: true };
  }
  return { characterId: null, claimed: Boolean(hostIdClaimed) };
}

export function mapNativeRedWeapons(native, derived, combatTools, legacyRows = []) {
  const mapped = [];
  const catalogRows = derived?.gear?.lines;
  if (Array.isArray(catalogRows) && typeof combatTools?.combatWeapon === "function") {
    for (const line of catalogRows) {
      const item = line?.item;
      if (!item?.skill || typeof item.key !== "string") continue;
      const count = Math.max(0, Math.min(20, Number(line.n) || 0));
      for (let slot = 1; slot <= count; slot += 1) {
        const state = {
          ...native,
          ammo: {
            ...(native?.ammo || {}),
            active: { ...(native?.ammo?.active || {}), [item.key]: slot },
          },
        };
        const weapon = combatTools.combatWeapon(state, item.key);
        if (!weapon?.skill) continue;
        const magazine = weapon.caliber && typeof combatTools.magazine === "function"
          ? combatTools.magazine(state, weapon)
          : null;
        const dice = Number(weapon.dice);
        mapped.push({
          key: `${item.key}:${slot}`,
          name: weapon.name || item.name,
          skill: weapon.skill,
          damage: Number.isInteger(dice) && dice > 0 ? `${dice}d6` : String(weapon.damage || ""),
          ammo: magazine?.manual ? 0 : (magazine?.qty ?? 0),
          capacity: magazine?.manual ? 0 : (magazine?.limit ?? 0),
          ammoKey: magazine?.manual ? "" : (magazine?.key || ""),
          rof: weapon.rof ?? 1,
          hands: weapon.hands ?? 1,
          notes: weapon.tip || "",
        });
      }
    }
  }
  for (const item of Array.isArray(native?.custom) ? native.custom : []) {
    if (item?.kind !== "weapon") continue;
    mapped.push({
      key: `custom:${item.id}`,
      name: item.name,
      skill: item.skill,
      damage: item.damage,
      ammo: item.ammo,
      capacity: item.mag,
      rof: item.rof,
      hands: 1,
      notes: item.note || "",
    });
  }

  const retainedLegacy = (Array.isArray(legacyRows) ? legacyRows : []).filter((row) => row?.source !== "kuznitsa");
  const normalized = mapped.flatMap((row) => {
    const name = String(row.name || "").trim().slice(0, 80);
    const skill = String(row.skill || "").trim().slice(0, 80);
    const damage = String(row.damage || "").trim().replace(/[кд]/gi, "d").replace(/[−–]/g, "-").slice(0, 40);
    const nativeKey = String(row.key || "").trim().slice(0, 120);
    if (!name || !skill || !damage || !nativeKey) return [];
    const capacity = Math.max(0, Math.min(9999, Number(row.capacity) || 0));
    const ammo = Math.max(0, Math.min(capacity || 9999, 9999, Number(row.ammo) || 0));
    const rof = Math.max(1, Math.min(10, Math.floor(Number(row.rof) || 1)));
    const hands = Number(row.hands) === 2 ? 2 : 1;
    const normalizedRow = {
      name,
      type: "Оружие RED",
      skill,
      damage,
      ammo,
      capacity,
      rof,
      hands,
      notes: String(row.notes || "").trim().slice(0, 300),
      source: "kuznitsa",
      nativeKey,
    };
    const ammoKey = String(row.ammoKey || "").trim().slice(0, 120);
    if (ammoKey) normalizedRow.nativeAmmoKey = ammoKey;
    return [normalizedRow];
  });
  return [...retainedLegacy, ...normalized].slice(0, 20);
}

export function joinLegacyInjuryNotes(criticalInjuries, addictions) {
  return [criticalInjuries, addictions]
    .flatMap((items) => Array.isArray(items) ? items : [])
    .map((item) => String(item ?? "").trim())
    .filter(Boolean)
    .join("\n")
    .slice(0, 6000);
}
