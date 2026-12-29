// Shadow-DOM aware `document` facade for the Night City Cloud native embed.
// When globalThis.__kzShadowRoot is set (host app mounts the builder inside a shadow root),
// lookups and listeners target the shadow root; standalone index.html uses the real document.
const real = globalThis.document
export const kzDocument = new Proxy({}, {
  get(_, prop) {
    const sr = globalThis.__kzShadowRoot
    if (!sr) { const v = real[prop]; return typeof v === 'function' ? v.bind(real) : v }
    if (prop === 'getElementById') return id => sr.getElementById(id)
    if (prop === 'querySelector') return sel => sr.querySelector(sel)
    if (prop === 'querySelectorAll') return sel => sr.querySelectorAll(sel)
    if (prop === 'addEventListener') return (...a) => sr.addEventListener(...a)
    if (prop === 'removeEventListener') return (...a) => sr.removeEventListener(...a)
    if (prop === 'createElement') return (...a) => real.createElement(...a)
    if (prop === 'createElementNS') return (...a) => real.createElementNS(...a)
    if (prop === 'createTextNode') return (...a) => real.createTextNode(...a)
    if (prop === 'documentElement') return globalThis.__kzRoot || sr.host
    if (prop === 'body') return sr.querySelector('.kz-body') || sr.host
    if (prop === 'activeElement') return sr.activeElement || real.activeElement
    if (prop === 'title') return real.title
    if (prop === 'hidden') return false
    const v = real[prop]
    return typeof v === 'function' ? v.bind(real) : v
  },
  set(_, prop, value) {
    if (prop === 'title') { if (!globalThis.__kzShadowRoot) real.title = value; return true }
    real[prop] = value
    return true
  },
})
