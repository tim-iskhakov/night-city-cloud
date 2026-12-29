# Кузница героев — Cyberpunk RED (RED-only fork)

Форк открытого проекта [Alvetore/DNDCharGen](https://github.com/Alvetore/DNDCharGen)
(ветка `night-city-red` в [tim-iskhakov/DNDCharGen](https://github.com/tim-iskhakov/DNDCharGen)).
Оставлена **только Cyberpunk RED**: конструктор персонажа (роль, характеристики, навыки, снаряжение,
киберимпланты, становление) и полный интерактивный лист (трекинг ПЗ/ЧЕЛ/Удачи, бой и травмы, Ночной рынок,
нетраннинг, автопарк, Мастерская, ACPA, «Соло удачи 2045», досье, журнал, справочник RED на 1 373 статьи,
PDF/печать, импорт JSON Кузницы и резервных копий старого чарника).

## Что изменено по сравнению с апстримом

**Удалено (всё, что не про Cyberpunk RED):**

- все модули D&D 5e24 / 5e14 и Pathfinder 2e (`dnd-*.js`, `pf2-*.js`, `dnd-14*.js`), их данные и справочники
  (`catalog.js`, `species.js`, `book-data.js`, `lss-cards.js`, `lss-common.js`, `rules.js`);
- стили D&D и Pathfinder (`dnd-14.css`, `pf2.css`), их ассеты (обложки, атласы, портреты, ~15 МБ);
- `tests/`, `tools/`, `docs/`, `android/`, `windows/`, `sw.js` и документация апстрима (GUIDE/PF2/SOURCES/OGL/ORC);
- переключатель систем: в интерфейсе осталась одна система — Cyberpunk RED.

**Переписано под RED:**

- `book.js` — индекс справочника только для RED (поиск, разделы, фильтры; `red-guide.js` наполняет его при первом открытии);
- `lss.js` — импорт/экспорт только листов Cyberpunk RED и резервных копий старого чарника (`red-legacy.js`);
- `dice.js` — вместо `rules.js` (единственный нужный RED модулям помощник — бросок кости);
- `app.js` — `start()` читает параметры хоста: `?nightCity=1&character=<id>&builder=1` (standalone) или
  `globalThis.__kzHost = {character, builder}` (встраивание), текст «О проекте» и заголовок страницы — про RED;
- `views.js` — `systemNames`/`systemSwitch` без других систем, путь к ассетам через `ASSET` (для shadow DOM).

**Заглушки для удалённых систем.** Общая оболочка (`app.js`, `views.js`) исторически ссылается на модули
D&D/PF2. На их месте — файлы-заглушки в каталоге `stubs/` с шапкой «RED-only fork: stub…»: экспортируют вызываемые пустышки,
которые возвращают `undefined`/пустые списки. Ни одна ветка Cyberpunk RED их не вызывает; они нужны только
чтобы оболочка загружалась без D&D/PF2 кода. Полное вычищение этих мёртвых веток из `app.js`/`views.js` —
следующий шаг (см. «Известные ограничения»).

**Встраивание в Night City Cloud (нативно, без iframe):**

- `kz-uuid.js` — UUID v4 с fallback для небезопасных контекстов (обычный HTTP в локальной сети, где нет `crypto.randomUUID`);
- `kz-dom.js` — фасад `document`: при `globalThis.__kzShadowRoot` поиск элементов и слушатели идут в shadow root,
  в standalone-режиме — в обычный документ. Файлы, использующие `document`, импортируют его как
  `import { kzDocument as document } from './kz-dom.js'`;
- `app.js` экспортирует `globalThis.__kzStart` для повторного открытия листа;
- CSS-селекторы `:root`/`body`/`[data-system=red]` адаптированы под shadow DOM (`:where(:root,:host)`,
  `:where(body,.kz-body)`, `:where(html,#kz-app)[data-system=red]`);
- `sw.js` не используется (файлы приходят из игры).

## Запуск standalone

```bash
python3 -m http.server 8124 --bind 127.0.0.1   # затем http://127.0.0.1:8124/index.html
```
Параметры: `?nightCity=1&character=<uuid>` — открыть/создать героя с этим id; `&builder=1` — начать с шага «Роль».

## Размер

267 файлов, ~6.8 МБ (было 117 МБ / ~400 файлов): 125 модулей `red-*.js`, 29 RED-стилей, ассеты RED, шрифты.

## Известные ограничения

- В `app.js` и `views.js` остались недостижимые ветки D&D/PF2 (заглушки). На работу RED они не влияют,
  но при желании их можно вычистить полностью (это отдельная механическая правка ~700 ссылок).
- `style.css` содержит общие стили оболочки, включая селекторы для неиспользуемых ныне элементов.

## Лицензии и источники

Cyberpunk RED — R. Talsorian Games; источники и лицензии апстрима — в репозитории
[Alvetore/DNDCharGen](https://github.com/Alvetore/DNDCharGen) (`SOURCES.md`, `OGL.md`, `ORC.md`, `README.md`).
Шрифты (Lora, Manrope) и иконки (Lucide) — с лицензиями в `assets/*-LICENSE.txt`.
