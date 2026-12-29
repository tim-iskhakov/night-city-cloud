// RED-only guide index. Forked from Alvetore/DNDCharGen (see README.md):
// the upstream book.js mixed D&D 5e24/5e14, Pathfinder 2e and Cyberpunk RED;
// this fork keeps only the Cyberpunk RED index.

export const ALL = -1, SAVED = -2
export const categories = {}
export const gearCategory = () => undefined

// RED builds its index from the character and market tables on first use (red-guide.js).
export const redGuide = { book: new Map() }
// Compatibility aliases used by the shared UI shell (RED-only fork: no other systems).
export const dndGuide = redGuide
export const book = redGuide.book
export const speciesKey = () => ''
export const featKey = () => ''
export const featLabel = () => ''
export const spellSearch = () => () => false
export const isDivineAid = () => false
export const divineAidEntries = []
export const guideFor = () => redGuide
export const entryFor = key => redGuide.book.get(key)

const indexes = new WeakMap()
const normalize = s => String(s ?? '').toLowerCase().replaceAll('ё', 'е').replaceAll('’', "'").replace(/[-_./\s]+/g, ' ').trim()

function index(e) {
  if (!indexes.has(e)) {
    const names = [e.name, e.otherName, e.lookupName, ...(e.searchNames || [])].filter(Boolean).map(normalize)
    const text = normalize([
      e.name, e.detail, e.key, e.group, e.category, e.brief, e.full, e.lore, e.publication, e.source,
      ...Object.values(e.fields || {}),
    ].join(' '))
    indexes.set(e, { names, text })
  }
  return indexes.get(e)
}

export function findEntries(type, q, filter = {}, saved = new Set(), guide = redGuide, includeWow = false) {
  const query = normalize(q)
  const terms = query ? query.split(' ') : []
  const active = Object.entries(filter).filter(([, v]) => v != null && v !== '')
  const hits = [[], [], [], []]
  const entries = guide.byType?.[type] || guide.all || guide.book.values()
  for (const e of entries) {
    if (type === SAVED ? !saved.has(e.key) : type !== ALL && e.type !== type) continue
    if (!active.every(([key, v]) => {
      const value = e[key]
      return Array.isArray(value) ? value.includes(v) : String(value) === String(v)
    })) continue
    if (!query) { hits[0].push(e); continue }
    const { names, text } = index(e)
    if (!terms.every(t => text.includes(t))) continue
    const rank = names.includes(query) ? 0 : names.some(n => n.startsWith(query)) ? 1 : names.some(n => n.includes(query)) ? 2 : 3
    hits[rank].push(e)
  }
  return hits.flat()
}
