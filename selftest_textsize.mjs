/* Text size: the steps, the saved preference, and the stylesheet that obeys it.
 *
 * Run: node selftest_textsize.mjs   (exit 0 = pass)
 */
import { readFileSync } from 'node:fs';

const src = readFileSync(new URL('./static/app.js', import.meta.url), 'utf8');
const css = readFileSync(new URL('./static/style.css', import.meta.url), 'utf8');

function fn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`no function ${name} in app.js`);
  let depth = 0;
  for (let j = src.indexOf('{', start); j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}' && --depth === 0) return src.slice(start, j + 1);
  }
  throw new Error(`unbalanced braces in ${name}`);
}
function constant(name) {
  const m = new RegExp(`^const ${name} = [\\s\\S]*?;$`, 'm').exec(src);
  if (!m) throw new Error(`no const ${name} in app.js`);
  return m[0];
}

let bad = 0;
const check = (ok, why) => { if (!ok) { console.error(`FAIL: ${why}`); bad++; } };

/* ── a minimal page: <html> style, localStorage, the three menu controls ── */
const store = new Map();
globalThis.localStorage = {
  getItem: k => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: k => store.delete(k),
};
const props = {};
const nodes = { '#themes .textsize-pct': { textContent: '' },
                '#themes .textsize-dn': { disabled: false },
                '#themes .textsize-up': { disabled: false } };
globalThis.document = {
  documentElement: { style: { setProperty: (k, v) => { props[k] = v; } } },
  querySelector: q => nodes[q] || null,
};

const api = new Function(
  `${constant('TEXT_SIZES')}\n${fn('textSizeStep')}\n${fn('applyTextSize')}\n` +
  `${fn('currentTextSize')}\nreturn { TEXT_SIZES, textSizeStep, applyTextSize, currentTextSize };`)();
const { TEXT_SIZES, textSizeStep, applyTextSize, currentTextSize } = api;

/* ── steps ─────────────────────────────────────────────────────────────── */
check(TEXT_SIZES.includes(1), '100% is one of the steps');
check(textSizeStep(1, 1) === 1.1, 'one step up from 100% is 110%');
check(textSizeStep(1, -1) === 0.9, 'one step down from 100% is 90%');
const top = TEXT_SIZES[TEXT_SIZES.length - 1];
check(textSizeStep(top, 1) === top, 'larger stops at the largest step');
check(textSizeStep(TEXT_SIZES[0], -1) === TEXT_SIZES[0], 'smaller stops at the smallest step');
check(textSizeStep(7, 1) === 1.1, 'an unknown size steps from 100%');

/* ── applying and remembering ──────────────────────────────────────────── */
check(currentTextSize() === 1, 'nothing saved reads as 100%');
applyTextSize(1.2);
check(props['--fs'] === '1.2', 'the multiplier lands on <html> as --fs');
check(store.get('corral.textSize') === '1.2', 'a non-default size is saved');
check(currentTextSize() === 1.2, 'the saved size is read back');
check(nodes['#themes .textsize-pct'].textContent === '120%', 'the menu shows 120%');
applyTextSize(top);
check(nodes['#themes .textsize-up'].disabled === true, 'Larger is disabled at the top');
check(nodes['#themes .textsize-dn'].disabled === false, 'Smaller stays enabled at the top');
// Negative control: a value that is not a step must not reach the page.
check(applyTextSize('9') === 1 && props['--fs'] === '1', 'a bogus size falls back to 100%');
check(!store.has('corral.textSize'), 'returning to 100% clears the saved preference');

/* ── the stylesheet obeys it ───────────────────────────────────────────── */
// One deliberate exception: the touch reply box stays at a flat 16px, since
// anything smaller makes iOS zoom the page on focus (selftest_inbox T-RR-12).
const fixed = (css.replace(/@media \(pointer:coarse\)\{\.ncard \.rreply textarea\{font-size:16px;/, '')
  .match(/font-size:\s*[0-9.]+px/g)) || [];
check(fixed.length === 0,
  `every font-size scales with --fs; fixed: ${fixed.slice(0, 5).join(', ')}`);
check(/html,body\{[^}]*font-size:calc\([0-9.]+px \* var\(--fs,1\)\)/.test(css),
  'the page base size scales with --fs');

if (bad) { console.error(`${bad} failure(s)`); process.exit(1); }
console.log('selftest_textsize: ok');
