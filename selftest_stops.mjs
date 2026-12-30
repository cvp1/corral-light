/* The buttons on a stopped conversation (stops.py's actions).
 * Run: node selftest_stops.mjs   (exit 0 = pass) */
import { readFileSync } from 'node:fs';
const src = readFileSync(new URL('./static/app.js', import.meta.url), 'utf8');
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

const pane = (o = {}, st = {}) => ({ id: 'p1', agent: 'claude', state: 'dead', cwd: '/w', posture: 'auto', resumable: true, events: [],
  stop: { cause: 'usage-limit', actions: ['resume-at', 'carry', 'resume'],
          resetAt: new Date(Date.now() + 3600e3).toISOString(), ...st }, ...o });
function page(off = []) {
  const posts = [], opened = [], forgot = [];
  const S = { repair: null };
  const deps = { el: mk, S, featOn: f => !off.includes(f), toast: () => {}, refresh: async () => {},
    api: async (p, b) => { posts.push([p, b]); return { ok: true, why: '' }; },
    openPort: (p, other) => opened.push(other), forgetPane: async p => forgot.push(p.id) };
  const lib = new Function(...Object.keys(deps), `const CARRY_ON = 'go on';
    ${fn('stopButtons')} ${fn('repairButton')} ${fn('isLastDead')}
    return { stopButtons, isLastDead };`)(...Object.values(deps));
  return { ...lib, S, posts, opened, forgot };
}
const ev = { stopPropagation() {} };
const labels = bs => bs.map(b => b.textContent.replace(/ at .*/, ' at T'));
{
  const b = page(), p = pane(), bs = b.stopButtons(p);
  check(JSON.stringify(labels(bs)) === '["Carry on at T","Carry to another…"]', 'usage limit offers ' + labels(bs));
  await bs[0].onclick(ev);
  check(b.posts[0][0] === '/api/session/schedule/add' && b.posts[0][1].action === 'resume' && b.posts[0][1].pane === 'p1' &&
        b.posts[0][1].when === p.stop.resetAt && b.posts[0][1].prompt === 'go on', 'carry on posted ' + JSON.stringify(b.posts));
  await bs[1].onclick(ev);
  check(b.opened[0] === true, 'out of allowance, carry did not start on another assistant');
}
{
  const b = page();
  const set = b.stopButtons(pane({ resumeAt: new Date().toISOString() }));
  check(/^Carries on/.test(set[0].textContent) && set[0].disabled, 'an armed carry-on can be armed twice');
  check(labels(b.stopButtons(pane({}, { resetAt: new Date(Date.now() - 1).toISOString() }))).join() === 'Carry to another…', 'a past reset is still offered');
  check(b.stopButtons(pane({ remote: true })).length === 0 && b.stopButtons(pane({ stop: null })).length === 0, 'buttons with nothing to act on');
  check(page(['schedule', 'port']).stopButtons(pane()).length === 0, 'a switched-off feature is offered');
}
{
  const b = page();
  const [again] = b.stopButtons(pane({ resumable: false, agent: 'codex', wantModel: 'm' }, { cause: 'no-model', actions: ['again'] }));
  await again.onclick(ev);
  check(b.posts[0][0] === '/api/session/new' && b.posts[0][1].agent === 'codex' && b.posts[0][1].model === 'm' && b.forgot[0] === 'p1',
        'Try again posted ' + JSON.stringify(b.posts));
  check(labels(b.stopButtons(pane({}, { cause: 'no-model', actions: ['again'] }))).length === 0, 'Try again would drop a conversation');
}
{
  const b = page();
  const [fix] = b.stopButtons(pane({ agent: 'codex', resumable: true }, { cause: 'not-installed', actions: ['repair', 'resume'] }));
  await fix.onclick(ev);
  check(b.posts[0][0] === '/api/lane/repair' && b.posts[0][1].lane === 'codex', 'Fix it posted ' + JSON.stringify(b.posts));
}
{
  const a = { kind: 'dead' }, z = { kind: 'dead' };
  check(!page().isLastDead({ events: [a, z] }, a) && page().isLastDead({ events: [a, z] }, z), 'an old stop offers buttons');
}
if (bad) process.exit(1);
console.log('stops selftest: ok');
