// RED-only fork: stub for a removed D&D / Pathfinder 2e module (see README.md).
// Every export is a callable/array-like no-op so shared code that still mentions
// those names keeps loading; Cyberpunk RED code paths never call them.
const _e = new Proxy(function () { return undefined }, {
  get(t, p) {
    if (p === Symbol.iterator) return function* () {}
    if (p === 'length') return 0
    if (p === 'then' || p === 'toJSON' || p === Symbol.toPrimitive) return undefined
    if (p === 'map' || p === 'filter' || p === 'slice' || p === 'flatMap' || p === 'concat') return () => []
    if (p === 'find') return () => undefined
    if (p === 'findIndex' || p === 'indexOf') return () => -1
    if (p === 'some') return () => false
    if (p === 'every') return () => true
    if (p === 'includes') return () => false
    if (p === 'forEach') return () => undefined
    if (p === 'reduce') return () => undefined
    if (p === 'has' || p === 'get') return () => undefined
    if (p === 'add' || p === 'set' || p === 'delete' || p === 'clear' || p === 'push') return () => undefined
    if (p === 'values' || p === 'keys' || p === 'entries') return () => [][Symbol.iterator]()
    return undefined
  },
  apply() { return undefined },
})
export const classRequirement=_e
export const jobCatalog=_e
export const jobFor=_e
export const raceCatalog=_e
export const raceFor=_e
export const toggleWarcraft=_e
export const wowFeats=_e
export const wowFolk=_e
export const wowJobs=_e
export const wowSpells=_e
