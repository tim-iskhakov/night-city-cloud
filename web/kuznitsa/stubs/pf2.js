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
export const applyRecovery=_e
export const beginDay=_e
export const calculatePF=_e
export const castPF=_e
export const createPF=_e
export const degrees=_e
export const editPF=_e
export const endEncounter=_e
export const healthPF=_e
export const heroRecovery=_e
export const isPF=()=>false
export const moveArchetypes=_e
export const nextTurn=_e
export const normalizePF=_e
export const packPF=_e
export const recordCampaignFeat=_e
export const recoverPF=_e
export const recoveryDC=_e
export const setPFCondition=_e
export const takeAction=_e
export const takeBreak=_e
export const takePartnerAction=_e
export const undoAction=_e
