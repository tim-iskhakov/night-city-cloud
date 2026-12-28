const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..', 'web');
const themePath = path.join(root, 'night-city-theme.css');
const theme = fs.existsSync(themePath) ? fs.readFileSync(themePath, 'utf8') : '';

function assertThemeIsLastStylesheet(relativePath, precedingStylesheet) {
  const html = fs.readFileSync(path.join(root, relativePath), 'utf8');
  const themeIndex = html.lastIndexOf('night-city-theme.css');
  assert.notEqual(themeIndex, -1, `${relativePath} must load the shared Night City theme`);
  assert.ok(
    themeIndex > html.lastIndexOf(precedingStylesheet),
    `${relativePath} must load the shared theme after ${precedingStylesheet}`
  );
}

test('all Night City surfaces load the shared theme after their local styles', () => {
  assertThemeIsLastStylesheet('index.html', '/styles.css');
  assertThemeIsLastStylesheet('solo.html', '/solo.css');
  assertThemeIsLastStylesheet('kuznitsa/index.html', './night-city-embed.css');
});

test('shared theme defines the Night City type and color system', () => {
  assert.match(theme, /@font-face\s*\{[^}]*font-family:\s*["']?Manrope/s);
  for (const token of ['--nc-bg', '--nc-surface', '--nc-text', '--nc-muted', '--nc-amber', '--nc-red', '--nc-cyan']) {
    assert.match(theme, new RegExp(token));
  }
  assert.match(theme, /font-family:\s*"Manrope"/);
});

test('shared theme keeps actions touch-friendly and focus-visible', () => {
  assert.match(theme, /min-height:\s*44px/);
  assert.match(theme, /:focus-visible/);
  assert.match(theme, /outline:\s*3px solid/);
});

test('mobile campaign header has a dedicated two-row layout and readable disabled composer', () => {
  assert.match(theme, /\.game-topbar\s*\{[^}]*grid-template-areas:\s*["']brand campaign["']\s*["']actions actions["']/s);
  assert.match(theme, /\.top-actions\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/s);
  assert.match(theme, /\.game-view:has\(#scene-section:not\(\[hidden\]\)\) \.nav-rail\s*\{\s*top:\s*0/s);
  assert.match(theme, /#action-form:has\(textarea:disabled\)\s*\{[^}]*opacity:\s*1/s);
});
