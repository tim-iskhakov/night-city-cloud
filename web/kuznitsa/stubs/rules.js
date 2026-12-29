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
export const abilities=_e
export const armors=_e
export const backgroundFeats=_e
export const backgroundTools=_e
export const buyScores=_e
export const calculate=_e
export const campaignReward=_e
export const castSpell=_e
export const castingOptions=_e
export const changeGear=_e
export const changeHitPoints=_e
export const changeLevel=_e
export const changeMagicItem=_e
export const changeSpell=_e
export const clamp=_e
export const codes=_e
export const coinLabels=_e
export const coinTransaction=_e
export const commonLanguages=_e
export const conditions=_e
export const convertSorcery=_e
export const craftItem=_e
export const createHero=_e
export const customBackground=_e
export const d20Test=_e
export const damageRoll=_e
export const deathCritical=_e
export const deathSave=_e
export const dice=_e
export const featAvailable=_e
export const isDead=_e
export const languageName=_e
export const magicItemState=_e
export const needsDeathSave=()=>false
export const origins=_e
export const outsideBard=()=>false
export const packContents=_e
export const passiveSkills=_e
export const phbArray=_e
export const physical=_e
export const points=_e
export const proficiencyOptions=_e
export const randomName=_e
export const recoverSlots=_e
export const relentlessDC14=_e
export const resolveFocus=_e
export const rest=_e
export const restOptions=_e
export const restoreInitiativeFragment=_e
export const restoreInitiativeTrinket=_e
export const rewardDetails=_e
export const rewardTargets=_e
export const rollStat=_e
export const scoreChoices=_e
export const setCondition=_e
export const setCustomSpell=_e
export const setHitPoints=_e
export const shopPrice=_e
export const short=_e
export const sign=_e
export const skillLabel=_e
export const skillStat=_e
export const skills=_e
export const sorceryOptions=_e
export const soulStrike=_e
export const spellLimit=_e
export const spellModes=_e
export const spellResource=_e
export const spend=_e
export const standard=_e
export const thirdEyeModes=_e
export const useClassPower=_e
