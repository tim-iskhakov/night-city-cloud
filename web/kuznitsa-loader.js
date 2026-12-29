/* Night City Cloud — нативное встраивание «Кузницы героев» (RED-only форк в ./kuznitsa/).
 *
 * Без iframe: интерфейс Кузницы монтируется в shadow DOM контейнера #kuznitsa-mount.
 * Стили и разметка берутся из ./kuznitsa/index.html (тот же файл, что для standalone-запуска),
 * а модули Кузницы работают с shadow root через фасад document (kuznitsa/kz-dom.js).
 */

let importPromise = null;
let stylesPromise = null;

function baseUrl() {
  return new URL("./kuznitsa/", document.baseURI);
}

async function ensureMounted(container) {
  if (container.__kzMounted) return container.shadowRoot;
  const base = baseUrl();
  const html = await fetch(new URL("index.html", base)).then((response) => {
    if (!response.ok) throw new Error(`не удалось загрузить Кузницу (HTTP ${response.status})`);
    return response.text();
  });
  const parsed = new DOMParser().parseFromString(html, "text/html");
  const styles = [...parsed.querySelectorAll('link[rel="stylesheet"]')].map((link) => new URL(link.getAttribute("href"), base).href);
  const shadow = container.attachShadow({ mode: "open" });
  const styleLinks = styles.map((href) => `<link rel="stylesheet" href="${href}">`).join("");
  const embedStyle = `<style>
    :host {
      display: block;
      height: 100%;
      min-height: 0;
      max-height: 100%;
      min-width: 0;
      overflow: hidden;
    }
    #kz-app { display: block; height: 100%; min-height: 0; max-height: 100%; overflow: hidden; }
    .kz-body {
      height: 100%;
      min-height: 0;
      max-height: 100%;
      overflow-y: auto;
      overflow-x: hidden;
      -webkit-overflow-scrolling: touch;
      overscroll-behavior: contain;
      /* Keep vertical scrolling, but do not trap pinch zoom in the builder. */
      touch-action: pan-y pinch-zoom;
      background: #0f131c;
      color: #e8e6df;
    }
    @media (max-width: 700px) {
      /* Mobile browsers zoom focused controls below 16px. */
      .kz-body :is(input:not([type="checkbox"]):not([type="radio"]), select, textarea) {
        font-size: 16px;
      }
    }
    .kz-body > header, .kz-body > footer, #siteUpdate { display: none !important; }
    .kz-body main.wrap { max-width: none !important; padding: 10px 12px 28px !important; }
  </style>`;
  // Разметка и стили — собственные статические файлы ./kuznitsa/ (не пользовательские данные).
  shadow.innerHTML = styleLinks + embedStyle + `<div id="kz-app" data-system="red"><div class="kz-body">${parsed.body.innerHTML}</div></div>`;
  globalThis.__kzShadowRoot = shadow;
  globalThis.__kzRoot = shadow.querySelector("#kz-app");
  globalThis.__kzAssetBase = new URL("./assets/", base).href;
  if (!stylesPromise) {
    stylesPromise = Promise.all([...shadow.querySelectorAll('link[rel="stylesheet"]')].map((link) => new Promise((resolve) => {
      if (link.sheet) return resolve();
      link.addEventListener("load", resolve, { once: true });
      link.addEventListener("error", resolve, { once: true });
      setTimeout(resolve, 4000);
    })));
  }
  await stylesPromise;
  container.__kzMounted = true;
  return shadow;
}

/**
 * Открыть Кузницу в контейнере. Возвращает shadowRoot для доступа к полям (например, к имени).
 * @param {{container: Element, characterId: string, builder?: boolean}} options
 */
export async function openKuznitsa({ container, characterId, builder = false }) {
  const shadow = await ensureMounted(container);
  globalThis.__kzHost = { character: characterId || null, builder: Boolean(builder) };
  let firstLoad = false;
  if (!importPromise) {
    importPromise = import(new URL("./kuznitsa/app.js", document.baseURI).href);
    firstLoad = true;
  }
  await importPromise;
  if (!firstLoad && typeof globalThis.__kzStart === "function") globalThis.__kzStart();
  if (builder) shadow.querySelector('[data-text="name"]')?.focus?.();
  return shadow;
}
