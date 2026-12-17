/* The local-agent button (#new-local, beside ⚡) always opens the codex-local
 * lane: never the ⚡ preset's lane, never a pane when the lane is down.
 *
 * Run: node selftest_local.mjs   (exit 0 = pass)
 */
import { readFileSync } from 'node:fs';

const src = readFileSync(new URL('./static/app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('./static/index.html', import.meta.url), 'utf8');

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

let bad = 0;
const check = (ok, why) => { if (!ok) { console.error(`FAIL: ${why}`); bad++; } };

// Run localStart against a stubbed page; returns what it started and toasted.
async function run({ agents, defaultCwd = '/w', store = {} }) {
  const started = [], toasts = [];
  const localStorage = { getItem: k => (k in store ? store[k] : null) };
  const S = { agents, defaultCwd };
  const localStart = new Function('S', 'toast', 'startConversation', 'localStorage',
    `async ${fn('localStart')}; return localStart;`)(
    S, (m, err) => toasts.push({ m, err }), async c => { started.push(c); return true; },
    localStorage);
  await localStart();
  return { started, toasts };
}

const local = { key: 'codex-local', label: 'Local agent', available: true, postureEnforced: false };
const claude = { key: 'claude', label: 'Claude', available: true, postureEnforced: true };

// Available: opens exactly codex-local, lane's own model, workspace folder.
{
  const r = await run({ agents: [claude, local] });
  check(r.started.length === 1, 'available lane opens one pane');
  const c = r.started[0] || {};
  check(c.agent === 'codex-local', `opens codex-local, got ${c.agent}`);
  check(c.model === '', 'leaves the model to CORRAL_OLLAMA_MODEL');
  check(c.cwd === '/w', 'opens in the default folder');
  check(!('posture' in c), 'no posture sent to a lane that does not enforce one');
  check(r.toasts.length === 0, 'no error toast when available');
}

// Negative control: a ⚡ preset naming another lane must not leak in.
{
  const store = { 'corral.quick': JSON.stringify({ agent: 'claude', model: 'opus' }) };
  const r = await run({ agents: [claude, local], store });
  check((r.started[0] || {}).agent === 'codex-local', '⚡ preset does not change the lane');
  check((r.started[0] || {}).model === '', '⚡ preset model does not leak in');
}

// Down: no pane, an error toast that carries the reason.
{
  const r = await run({ agents: [claude, { ...local, available: false, why: 'LM Studio is off' }] });
  check(r.started.length === 0, 'unavailable lane opens nothing');
  check(r.toasts.length === 1 && r.toasts[0].err && /LM Studio is off/.test(r.toasts[0].m),
        'unavailable lane toasts its reason as an error');
}

// Absent from the catalog: no pane, an error toast.
{
  const r = await run({ agents: [claude] });
  check(r.started.length === 0 && r.toasts.length === 1, 'missing lane opens nothing and toasts');
}

// A lane that enforces posture gets the stored one.
{
  const r = await run({ agents: [{ ...local, postureEnforced: true }],
                        store: { 'corral.posture': 'ask' } });
  check((r.started[0] || {}).posture === 'ask', 'posture-enforcing lane gets the stored posture');
}

// Markup: the button sits in the same row as ⚡, right after it, and is wired.
{
  const row = /<div class="newrow">([\s\S]*?)<\/div>/.exec(html);
  const inner = row ? row[1] : '';
  const q = inner.indexOf('id="new-quick"'), l = inner.indexOf('id="new-local"');
  check(q >= 0 && l > q, '#new-local follows #new-quick in the New row');
  check(/\$\('#new-local'\)\.onclick = localStart;/.test(src), '#new-local is wired to localStart');
}

if (bad) { console.error(`${bad} check(s) failed`); process.exit(1); }
console.log('OK — local button: always codex-local, ⚡ preset never leaks, down lane opens nothing');
