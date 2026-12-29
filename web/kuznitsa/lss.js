// RED-only import/export helpers. Forked from Alvetore/DNDCharGen (see README.md):
// the upstream lss.js also handled D&D 5e24/5e14 and Pathfinder 2e sheets and the
// LongStoryShort exchange format; this fork keeps only Cyberpunk RED files.
import { isRed, readRed } from './red.js'
import { legacyRed } from './red-legacy.js'

export function readNative(file) {
  if (isRed(file)) return readRed(file)
  throw Error('Неизвестная игровая система.')
}

export function importFile(raw, resolved) {
  const file = JSON.parse(raw.replace(/^\uFEFF/, ''))
  if (isRed(file)) return { hero: readRed(file), native: true }
  const legacy = legacyRed(file, resolved?.legacyIndex)
  if (legacy) return legacy
  throw Error('Файл не похож ни на лист Кузницы Cyberpunk RED, ни на резервную копию старого чарника.')
}

// Compatibility helper used by the shared UI shell (RED-only fork).
export const proficiencyText = text => String(text ?? '')
