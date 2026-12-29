const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..', 'web');
const ui = fs.readFileSync(path.join(root, 'night-city-ui.css'), 'utf8');

test('solo surface loads the shared Night City design system', () => {
  const html = fs.readFileSync(path.join(root, 'solo.html'), 'utf8');
  assert.match(html, /<link rel="stylesheet" href="\.\/night-city-ui\.css">/);
  assert.ok(!html.includes('solo.css'), 'legacy solo.css link is gone');
  assert.ok(!html.includes('styles.css'), 'legacy styles.css link is gone');
  assert.ok(!html.includes('night-city-theme.css'), 'legacy theme link is gone');
});

test('design system ships the Cyberpunk fonts and tokens', () => {
  for (const font of ['BlenderProBook', 'Oxanium', 'Cyberpunk']) {
    assert.match(ui, new RegExp(`font-family:\\s*"${font}"`));
  }
  for (const token of ['--nc-bg', '--nc-panel', '--nc-text', '--nc-muted', '--nc-yellow', '--nc-cyan', '--nc-red']) {
    assert.match(ui, new RegExp(token));
  }
  for (const file of ['BlenderProBook.woff2', 'Oxanium.woff2', 'Cyberpunk.otf']) {
    assert.ok(fs.existsSync(path.join(root, 'fonts', file)), `${file} exists`);
  }
});

test('design system keeps touch targets, focus ring and clipped corners', () => {
  assert.match(ui, /min-height:\s*44px/);
  assert.match(ui, /:focus-visible/);
  assert.match(ui, /outline:\s*3px solid/);
  assert.match(ui, /clip-path:\s*var\(--nc-clip\)/);
});

test('navigation is a bottom tab bar on phones and a side rail on wide screens', () => {
  assert.match(ui, /\.nav-rail\s*\{[^}]*position:\s*fixed[^}]*bottom:\s*0/s);
  assert.match(ui, /@media \(min-width:\s*1024px\)[\s\S]*?\.nav-rail\s*\{[^}]*position:\s*sticky/s);
  assert.match(ui, /\.campaign-card\[aria-pressed="true"\]/);
});

test('Kuznitsa fork ships only Cyberpunk RED stylesheets', () => {
  const html = fs.readFileSync(path.join(root, 'kuznitsa', 'index.html'), 'utf8');
  assert.match(html, /<title>[^<]*Кузница героев/);
  assert.match(html, /src="\.\/app\.js"/);
  assert.ok(!html.includes('dnd-14.css') && !html.includes('pf2.css'), 'D&D/PF2 stylesheets are gone');
  assert.ok(!fs.existsSync(path.join(root, 'kuznitsa', 'dnd-14.css')));
  assert.ok(!fs.existsSync(path.join(root, 'kuznitsa', 'pf2.css')));
});

test('mobile navigation hides tab numbers and metadata type stays readable', () => {
  assert.match(ui, /\.nav-item \.nav-icon \{ display: none;/);
  assert.ok(!/font-size:\s*(9|10)px/.test(ui), 'metadata font sizes are at least 11px');
  assert.match(ui, /dialog\.map-dialog \{[^}]*width: min\(1280px/s);
  assert.match(ui, /dialog\.kuznitsa-dialog \{[^}]*width: min\(1280px/s);
});
