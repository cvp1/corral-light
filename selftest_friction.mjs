/* "This was annoying", in the browser: one tap saves, words may follow.
 * Run: node selftest_friction.mjs   (exit 0 = pass) */
import { readFileSync } from 'node:fs';
const src = readFileSync(new URL('./static/app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('./static/index.html', import.meta.url), 'utf8');
function fn(name) {
  const start = src.search(new RegExp(`(^|\\n)(async )?function ${name}\\(`));
  if (start < 0) throw new Error(`no function ${name}`);
  let depth = 0; const from = src.indexOf('function ' + name, start);
  for (let j = src.indexOf('{', src.indexOf(')', from)); j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}' && --depth === 0) return src.slice(from, j + 1);
  }
}
let bad = 0;
const check = (ok, why) => { if (!ok) { console.error('FAIL: ' + why); bad++; } };
const mk = (tag, cls, text) => ({ tag, className: cls || '', textContent: text ?? '', kids: [], value: '',
  append(...k) { this.kids.push(...k); }, appendChild(k) { this.kids.push(k); return k; } });
const text = n => n.textContent + n.kids.map(text).join(' ');
const posts = [];
const words = mk('input');
const S = { focus: 'p1', panes: new Map([['p1', { id: 'p1', agent: 'codex', state: 'dead' }]]),
            lastBad: { text: 'copy failed', at: Date.now() } };
const deps = { el: mk, S, FRIC: { note: null }, isNarrow: () => false, toast: () => {}, keyPane: () => S.panes.get('p1'),
  document: { querySelector: () => null }, $: () => words,
  api: async (p, b) => { posts.push([p, b]); return { ok: true, id: 'n1' }; },
  openFriction: async () => {}, renderFriction: async () => {} };
const lib = new Function(...Object.keys(deps), `${fn('annoyWhere')} async ${fn('annoyed')}
  async ${fn('saveAnnoyWords')} ${fn('fricRow')} ${fn('fricRows')}
  return { annoyed, saveAnnoyWords, fricRows, FRIC };`)(...Object.values(deps));

await lib.annoyed();
check(posts.length === 1 && posts[0][1].where.agent === 'codex' && posts[0][1].where.said === 'copy failed' &&
      posts[0][1].where.screen === 'wall', 'one tap did not save where it was: ' + JSON.stringify(posts));
await lib.saveAnnoyWords();
check(posts.length === 1, 'no words still posted');
words.value = ' too many clicks ';
await lib.saveAnnoyWords();
check(posts.length === 2 && posts[1][1].id === 'n1' && posts[1][1].text === 'too many clicks', 'the words did not join their tap');
await lib.saveAnnoyWords();
check(posts.length === 2, 'the words were saved twice');

const rows = lib.fricRows({ days: 30, top: 'usage-limit',
  items: [{ cause: 'usage-limit', label: 'Usage limit reached', count: 3, lost: 2, before: 1, agents: { claude: 3 } }],
  notes: [{ id: 'n1', at: '2026-12-29T00:00:00Z', text: '', where: {} }],
  fixes: [{ what: 'w', shipped: '2026-12-30', verdict: 'too early' }] });
check(rows.length === 3 && /bad/.test(rows[0].className) && /Usage limit reached · 3/.test(text(rows[0])), 'the leader is not marked');
check(/no words/.test(text(rows[1])) && /Done/.test(text(rows[1])), 'a wordless tap cannot be closed');
/* Drafted fixes: off says its limits, a self switch-off says why, a flip posts it. */
const boxOf = r => r.kids[0].kids[0];
const drow = new Function('el', 'api', 'renderFriction', '$', 'focusPane', `${fn('draftRow')} return draftRow;`)(
  (t, c, x) => ({ ...mk(t, c, x), setAttribute() {} }), deps.api, async () => {}, () => mk('p'), () => {});
const off = drow({ on: false, why: '', current: null, limits: 'You review and commit.' });
check(!boxOf(off).checked && /You review and commit/.test(text(off)), 'off does not say its limits');
boxOf(off).checked = true; await boxOf(off).onchange();
check(posts.at(-1)[0] === '/api/friction/drafts' && posts.at(-1)[1].on === true, 'the switch posts nothing');
check(/you discarded/.test(text(drow({ on: false, why: 'you discarded 2', current: null, limits: 'x' }))), 'no reason shown');
check(/Open/.test(text(drow({ on: true, why: '', current: { pane: 'p', what: 'w' }, limits: 'x' }))), 'an open draft cannot be opened');
for (const id of ['annoybtn', 'fricbtn', 'fricdlg', 'fric-text', 'fric-list', 'fric-draft'])
  check(html.includes(`id="${id}"`), 'missing #' + id);
if (bad) process.exit(1);
console.log('friction selftest: ok');
