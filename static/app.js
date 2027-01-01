// Corral front end: renders server state from an /api/state snapshot plus one SSE stream.
// Panes re-render from their own event list, so a reload matches watching live.

const $ = s => document.querySelector(s);
const el = (t, c, x) => { const n = document.createElement(t); if (c) n.className = c;
                          if (x !== undefined) n.textContent = x; return n; };

function loadDetail() {
  try {
    const v = JSON.parse(localStorage.getItem('corral.detail') || '[]');
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}
const S = { panes: new Map(), agents: [], focus: null, es: null, railShut: null,
            solo: null, wide: null, active: null, detail: new Set(loadDetail()) };
const saveDetail = () =>
  localStorage.setItem('corral.detail', JSON.stringify([...S.detail]));

/* ── theme ───────────────────────────────────────────────────────────── */
// Contrast-checked palettes (see style.css). Applied before first paint, so there
// is no flash of the wrong one.
const THEMES = [
  ['laundry', ['#e7e9e5', '#3a4660', '#d09a73'], 'Laundry', 'Cool linen & French blue', 'light'],
  ['dusk', ['#202632', '#8299c3', '#e3a173'], 'Dusk', 'Soft twilight & apricot', 'dark'],
  ['nocturne', ['#080c17', '#455db0', '#ff6f8b'], 'Nocturne', 'Indigo, violet & rose', 'dark'],
  ['umber', ['#1d1510', '#8f5031', '#f0c66a'], 'Umber', 'Espresso, copper & gold', 'dark'],
  ['slate', ['#11171d', '#4d86aa', '#82d99a'], 'Slate', 'Steel, ice & signal green', 'dark'],
  ['ink', ['#090b0f', '#587fc2', '#a78bfa'], 'Ink', 'Graphite & spectral light', 'dark'],
  ['parchment', ['#f0ece3', '#2f5892', '#c49455'], 'Parchment', 'Warm paper, navy & ochre', 'light'],
  // Calm set: low-chroma accents.
  ['sagebrush', ['#e4e9e2', '#46664f', '#c9a98a'], 'Sagebrush', 'Pale sage, moss & clay', 'light'],
  ['fog', ['#e5e7ec', '#3d4a6a', '#b8a6cc'], 'Fog', 'Morning mist & lavender', 'light'],
  ['tidepool', ['#121c1e', '#5f9fa0', '#d9c58f'], 'Tidepool', 'Deep sea-glass & sand', 'dark'],
  ['mesa', ['#1c1a1f', '#8a7aa8', '#d9a78a'], 'Mesa', 'Desert dusk, sandstone & sage', 'dark'],
  // Calm set II.
  ['everforest', ['#2d353b', '#a7c080', '#e69875'], 'Everforest', 'Forest floor, moss & ember', 'dark'],
  ['kanagawa', ['#1f1f28', '#7e9cd8', '#e6c384'], 'Kanagawa', 'Sumi ink, wave blue & lantern', 'dark'],
  ['nord', ['#2e3440', '#88c0d0', '#a3be8c'], 'Nord', 'Arctic slate & frost', 'dark'],
  ['ethereal', ['#060b1e', '#7d82d9', '#ffcead'], 'Ethereal', 'Midnight navy & peach glow', 'dark'],
  ['rosedawn', ['#faf4ed', '#286983', '#d7827e'], 'Rosé Dawn', 'Soft dawn, pine & rose', 'light'],
  ['flexoki', ['#f2f0e5', '#24837b', '#ad8301'], 'Flexoki', 'Ink on paper, teal & ochre', 'light'],
];
function applyTheme(name) {
  const meta = THEMES.find(t => t[0] === name) || THEMES.find(t => t[0] === 'ink');
  name = meta[0];
  document.documentElement.setAttribute('data-theme', name);
  document.documentElement.style.colorScheme = meta[4];
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', meta[1][0]);
  localStorage.setItem('corral.theme', name);
  document.querySelectorAll('#themes .theme-option').forEach(b => {
    const on = b.dataset.palette === name;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', String(on));
  });
  const trigger = document.querySelector('#themes .appearance');
  if (trigger) {
    trigger.setAttribute('aria-label', `Appearance: ${meta[2]}`);
    trigger.title = `${meta[2]} — ${meta[3]}`;
    const mark = trigger.querySelector('.theme-mark');
    if (mark) paintThemeMark(mark, meta[1]);
  }
}
/* Text size: one multiplier (--fs) that every font-size in style.css scales
 * by, so text grows without zooming padding, borders or pane widths. Steps,
 * not a free number: a saved value outside them falls back to 100%. */
const TEXT_SIZES = [0.9, 1, 1.1, 1.2, 1.3, 1.45];
function textSizeStep(cur, dir) {
  const i = TEXT_SIZES.indexOf(cur);
  const at = i < 0 ? TEXT_SIZES.indexOf(1) : i;
  return TEXT_SIZES[Math.max(0, Math.min(TEXT_SIZES.length - 1, at + dir))];
}
function applyTextSize(v) {
  v = TEXT_SIZES.includes(Number(v)) ? Number(v) : 1;
  document.documentElement.style.setProperty('--fs', String(v));
  if (v === 1) localStorage.removeItem('corral.textSize');
  else localStorage.setItem('corral.textSize', String(v));
  const pct = document.querySelector('#themes .textsize-pct');
  if (pct) pct.textContent = `${Math.round(v * 100)}%`;
  const dn = document.querySelector('#themes .textsize-dn');
  const up = document.querySelector('#themes .textsize-up');
  if (dn) dn.disabled = v === TEXT_SIZES[0];
  if (up) up.disabled = v === TEXT_SIZES[TEXT_SIZES.length - 1];
  return v;
}
function currentTextSize() {
  return Number(localStorage.getItem('corral.textSize')) || 1;
}
function paintThemeMark(mark, colors) {
  mark.innerHTML = '';
  for (const color of colors) {
    const s = document.createElement('span'); s.style.background = color;
    mark.appendChild(s);
  }
}
function wireThemes() {
  const box = document.querySelector('#themes');
  if (!box) return;
  box.innerHTML = '';
  const cur = localStorage.getItem('corral.theme') || 'ink';
  const trigger = document.createElement('button');
  trigger.type = 'button'; trigger.className = 'appearance';
  trigger.setAttribute('aria-haspopup', 'listbox');
  trigger.setAttribute('aria-expanded', 'false');
  const currentMark = document.createElement('span'); currentMark.className = 'theme-mark';
  trigger.append(currentMark, el('span', 'appearance-chevron', '⌃'));

  const menu = document.createElement('div');
  menu.className = 'theme-menu hide'; menu.setAttribute('role', 'listbox');
  menu.setAttribute('aria-label', 'Color palette');
  const sizeRow = document.createElement('div');
  sizeRow.className = 'textsize'; sizeRow.setAttribute('role', 'group');
  sizeRow.setAttribute('aria-label', 'Text size');
  const dn = document.createElement('button'); dn.type = 'button';
  dn.className = 'textsize-dn'; dn.textContent = 'A−';
  dn.setAttribute('aria-label', 'Smaller text'); dn.title = 'Smaller text';
  const up = document.createElement('button'); up.type = 'button';
  up.className = 'textsize-up'; up.textContent = 'A+';
  up.setAttribute('aria-label', 'Larger text'); up.title = 'Larger text';
  dn.onclick = () => applyTextSize(textSizeStep(currentTextSize(), -1));
  up.onclick = () => applyTextSize(textSizeStep(currentTextSize(), 1));
  sizeRow.append(el('span', 'textsize-lab', 'Text size'), dn,
                 el('span', 'textsize-pct', ''), up);
  menu.appendChild(sizeRow);
  for (const [name, colors, label, note] of THEMES) {
    const b = document.createElement('button');
    // `data-theme` belongs only on <html>: here it would apply the full theme
    // block inside this option and paint its label in the wrong colours.
    b.type = 'button'; b.className = 'theme-option'; b.dataset.palette = name;
    b.setAttribute('role', 'option'); b.setAttribute('aria-selected', String(name === cur));
    const mark = document.createElement('span'); mark.className = 'theme-mark';
    paintThemeMark(mark, colors);
    const copy = document.createElement('span'); copy.className = 'theme-copy';
    copy.append(el('span', 'theme-name', label), el('span', 'theme-note', note));
    b.append(mark, copy, el('span', 'theme-check', '✓'));
    b.onclick = () => {
      applyTheme(name); menu.classList.add('hide');
      trigger.setAttribute('aria-expanded', 'false'); trigger.focus();
    };
    menu.appendChild(b);
  }
  trigger.onclick = () => {
    const open = menu.classList.toggle('hide') === false;
    trigger.setAttribute('aria-expanded', String(open));
    if (open) menu.querySelector('.theme-option.on')?.focus();
  };
  box.onkeydown = e => {
    const options = [...menu.querySelectorAll('.theme-option')];
    const at = options.indexOf(document.activeElement);
    if (!menu.classList.contains('hide') && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
      e.preventDefault();
      const next = e.key === 'Home' ? 0 : e.key === 'End' ? options.length - 1
        : (at + (e.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length;
      options[next].focus(); return;
    }
    if (e.key === 'Escape' && !menu.classList.contains('hide')) {
      e.preventDefault(); menu.classList.add('hide');
      trigger.setAttribute('aria-expanded', 'false'); trigger.focus();
    }
  };
  box.onfocusout = e => {
    if (!box.contains(e.relatedTarget)) {
      menu.classList.add('hide'); trigger.setAttribute('aria-expanded', 'false');
    }
  };
  box.append(trigger, menu);
  applyTheme(cur);
  applyTextSize(currentTextSize());
}
// Default theme is 'ink'; a saved preference always wins.
applyTheme(localStorage.getItem('corral.theme') || 'ink');
applyTextSize(currentTextSize());

/* ── toast ───────────────────────────────────────────────────────────── */
let toastT;
function toast(msg, bad) {
  const t = $('#toast'); t.textContent = msg;
  t.className = 'toast show' + (bad ? ' bad' : '');
  if (bad) S.lastBad = { text: String(msg), at: Date.now() };   // for "This was annoying"
  clearTimeout(toastT); toastT = setTimeout(() => t.className = 'toast', 5000);
}

/* ── transport ───────────────────────────────────────────────────────── */
async function api(path, body) {
  const r = await fetch(path, body ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  } : {});
  let d = {}; try { d = await r.json(); } catch (e) { }
  // Never reload on 401: boot() 401s until paired, so a reload would loop forever.
  // Callers decide what a 401 means; this only reports it.
  if (!r.ok) {
    const err = new Error(d.error || `${r.status} ${r.statusText}`);
    err.status = r.status;
    // The whole answer rides along: a refused rig names every reason in
    // `refused`, and the message alone would drop all but the first.
    err.body = d;
    throw err;
  }
  return d;
}

// Show the pairing screen in place on an expired session; no navigation, so no reload loop.
function relock() {
  if (S.es) { S.es.close(); S.es = null; }
  $('#app').classList.add('hide');
  pair();
}

/* ── pairing ─────────────────────────────────────────────────────────── */
let pairTimers = [];
// The #pair= code from `corral-light launch` — in the fragment, so the browser
// never sends it in a request line — read once and removed from the URL so a
// reload or a later relock() never replays it.
function presetPairCode() {
  const m = /^#pair=([^&]*)$/.exec(location.hash || '');
  if (!m) return null;
  const raw = decodeURIComponent(m[1]).trim().toUpperCase();
  try { history.replaceState(null, '', location.pathname + location.search); } catch (e) { }
  return /^[A-Z0-9]{3}-[A-Z0-9]{3}$/.test(raw) ? raw : null;
}
async function pair() {
  pairTimers.forEach(clearInterval); pairTimers = [];
  $('#pair').classList.remove('hide');
  let code, ttl, how, d;
  // `corral-light launch` opens /#pair=<code> with a code it already approved
  // (same proof as typing `corral-light pair`: the account owns the hub). Use
  // that code once and drop it from the address bar; an unknown or expired
  // code claims as 'expired' and falls through to a fresh one below.
  const preset = presetPairCode();
  if (preset) {
    code = preset; ttl = 300; how = `corral-light pair ${code}`;
  } else {
    try { d = await api('/api/pair/new'); ({ code, ttl, how } = d); }
    catch (e) { $('#pairnote').textContent = 'Cannot reach Corral Light: ' + e.message; return; }
  }
  $('#paircode').textContent = code;
  showKeyOffer(code, d);
  // The command comes from the server: Light and the full Corral have different CLI names.
  $('#paircmd').textContent = how || `corral-light pair ${code}`;
  let left = ttl;
  const tick = setInterval(() => {
    left--;
    $('#pairttl').textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
    if (left <= 0) { pairTimers.forEach(clearInterval); pair(); }   // fresh code, no reload
  }, 1000);
  const poll = setInterval(async () => {
    let d;
    try { d = await api('/api/pair/claim?code=' + encodeURIComponent(code)); }
    catch (e) { return; }                       // transient; keep polling
    if (d.status === 'ok') {
      pairTimers.forEach(clearInterval); pairTimers = [];
      $('#pair').classList.add('hide');
      return start();                           // straight in, no navigation
    }
    if (d.status === 'expired') { pairTimers.forEach(clearInterval); pair(); }
  }, 1500);
  pairTimers.push(tick, poll);
}

/* ── pairing by key (DESIGN-6 S8) ────────────────────────────────────────
 * "Touch your key" is a second way past the same screen; the code never
 * goes away. It is offered only when all three hold: a key is enrolled for
 * the origin this page is on (the hub says so, and names the origin it holds
 * ceremonies to), the page is a secure context, and the browser has
 * WebAuthn. A key is bound to its rpId, so on 127.0.0.1 -- same hub,
 * different origin -- the page links to localhost at the same port instead
 * of showing a button whose ceremony the hub would refuse.
 *
 * This is a convenience, not a boundary: anything running as the hub's own
 * UNIX user can read session.key and forge a cookie without any key.
 */
const LOOPBACK = new Set(['127.0.0.1', '[::1]']);
let keyDeclined = false;     // NotAllowedError once -> the code, for this page load

function b64url(buf) {
  const u = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
  let s = '';
  for (const b of u) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function unb64url(str) {
  if (typeof str !== 'string' || !/^[A-Za-z0-9_-]*$/.test(str) || str.length % 4 === 1)
    throw new Error('not base64url');
  const s = atob(str.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((str.length + 3) % 4));
  const u = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i);
  return u;
}

// Where a key ceremony can happen, from this page: 'here', 'link' (to the
// hub's localhost origin, from loopback on the same port), or 'none'.
function keyPlace(keyOrigin, loc, win) {
  if (!keyOrigin) return { kind: 'none', why: 'this address has no key origin configured' };
  if (keyOrigin !== loc.origin) {
    const link = `http://localhost:${loc.port}`;
    if (LOOPBACK.has(loc.hostname) && keyOrigin === link) return { kind: 'link', link };
    return { kind: 'none', why: `keys work at ${keyOrigin}, not at this address` };
  }
  if (!win.isSecureContext) return { kind: 'none', why: 'this page is not a secure context' };
  if (typeof win.PublicKeyCredential !== 'function')
    return { kind: 'none', why: 'this browser has no WebAuthn' };
  return { kind: 'here' };
}

// What the pairing screen offers besides the code (T8.1, T8.3).
function keyOffer(d, loc, win) {
  if (!d || !d.keyAvailable) return { kind: 'none' };
  return keyPlace(d.keyOrigin, loc, win);
}

function requestOptions(o) {
  return { challenge: unb64url(o.challenge), rpId: o.rpId, timeout: o.timeout,
           userVerification: o.userVerification,
           allowCredentials: (o.allowCredentials || []).map(
             id => ({ type: 'public-key', id: unb64url(id) })) };
}

function creationOptions(o) {
  return { challenge: unb64url(o.challenge), rp: o.rp,
           user: { id: unb64url(o.user.id), name: o.user.name, displayName: o.user.displayName },
           pubKeyCredParams: o.pubKeyCredParams, timeout: o.timeout,
           excludeCredentials: (o.excludeCredentials || []).map(
             id => ({ type: 'public-key', id: unb64url(id) })),
           authenticatorSelection: o.authenticatorSelection, attestation: o.attestation };
}

function assertionBody(challenge, cred) {
  const r = cred.response;
  return { challenge, id: b64url(cred.rawId), clientDataJSON: b64url(r.clientDataJSON),
           authenticatorData: b64url(r.authenticatorData), signature: b64url(r.signature) };
}

function showKeyOffer(code, d) {
  const box = $('#pairkey');
  const offer = keyDeclined ? { kind: 'none' } : keyOffer(d, location, window);
  box.replaceChildren();
  box.classList.toggle('hide', offer.kind === 'none');
  $('#pairhow').textContent = offer.kind === 'here'
    ? 'Or pair from a shell you trust:' : 'Run this in a shell you trust:';
  if (offer.kind === 'here') {
    const b = el('button', 'btn go keybtn', 'Use passkey or key');
    b.type = 'button';
    b.onclick = () => pairByKey(code, b);
    box.appendChild(b);
  } else if (offer.kind === 'link') {
    const a = el('a', 'keylink', `Use your security key at ${offer.link}`);
    a.href = offer.link;
    box.appendChild(a);
  }
}

// One ceremony per click. NotAllowedError (cancelled, timed out, wrong key)
// falls back to the code ONCE: the button goes away for this page load and
// nothing calls the authenticator again on its own (T8.4).
async function pairByKey(code, btn) {
  const note = $('#pairkeynote');
  btn.disabled = true;
  note.textContent = 'Touch your key…';
  try {
    const o = await api('/api/pair/key/begin', { code });
    const cred = await navigator.credentials.get({ publicKey: requestOptions(o) });
    await api('/api/pair/key/finish', assertionBody(o.challenge, cred));
  } catch (e) {
    if (e && e.name === 'NotAllowedError') {
      keyDeclined = true;
      $('#pairkey').replaceChildren();
      $('#pairkey').classList.add('hide');
      $('#pairhow').textContent = 'Run this in a shell you trust:';
      note.textContent = 'The key was not used. Pair with the code instead.';
      return;
    }
    btn.disabled = false;
    note.textContent = `Key pairing failed: ${e.message}. The code still works.`;
    return;
  }
  note.textContent = '';
  pairTimers.forEach(clearInterval); pairTimers = [];
  $('#pair').classList.add('hide');
  return start();                             // straight in, as a claimed code does
}

/* ── Security keys (DESIGN-6 S8) ─────────────────────────────────────────
 * The list and Enroll. No Remove: removal and policy are shell-only. The
 * first key for an origin needs the one-time code from
 * `corral-light key enroll`; a later key is approved by touching an enrolled
 * one, which the hub asks for as a second ceremony.
 */
function secKeyState(d) {
  const parts = [`Policy: ${d.policy}`];
  if (d.policyError) parts.push(`policy file: ${d.policyError}`);
  if (d.keysError) parts.push(`key store: ${d.keysError}`);
  parts.push(d.verifier === 'ok' ? 'verifier: ok'
             : `verifier: ${d.verifier}${d.verifierWhy ? ` (${d.verifierWhy})` : ''}`);
  return parts.join(' · ');
}

function whenText(t) {
  return t ? new Date(t * 1000).toLocaleString() : 'never';
}

function secKeyRows(d) {
  if (!d.keys.length) return [el('p', 'hint', 'No keys enrolled.')];
  return d.keys.map(k => {
    const row = el('div', 'skrow');
    row.append(el('span', 'sklabel', k.label || 'security key'),
               el('span', 'skorigin', k.origin),
               el('span', 'skused', `last used: ${whenText(k.lastUsed)}`));
    row.title = k.id;
    return row;
  });
}

async function renderSecKeys() {
  let d;
  try { d = await api('/api/pair/key/list'); }
  catch (e) {
    $('#sk-state').textContent = '';
    $('#sk-list').replaceChildren(el('p', 'hint err', `Cannot read the keys: ${e.message}`));
    $('#sk-enroll').disabled = true;
    return;
  }
  $('#sk-state').textContent = secKeyState(d);
  $('#sk-list').replaceChildren(...secKeyRows(d));
  const first = !d.keys.some(k => k.origin === d.origin);
  $('#sk-coderow').classList.toggle('hide', !first);
  const place = keyPlace(d.origin, location, window);
  const btn = $('#sk-enroll');
  btn.disabled = place.kind !== 'here';
  if (place.kind === 'link') {
    const a = el('a', 'keylink', `Enroll at ${place.link}`);
    a.href = place.link;
    $('#sk-msg').replaceChildren(a);
  } else if (place.kind === 'none') {
    $('#sk-msg').textContent = `Enroll is unavailable: ${place.why}.`;
  }
}

async function enrollKey() {
  const msg = $('#sk-msg'), btn = $('#sk-enroll');
  btn.disabled = true;
  try {
    msg.textContent = 'Touch the new key…';
    const o = await api('/api/pair/key/enroll/begin', { code: $('#sk-code').value.trim() });
    const made = await navigator.credentials.create({ publicKey: creationOptions(o) });
    const r = await api('/api/pair/key/enroll/finish', {
      challenge: o.challenge, label: $('#sk-label').value,
      clientDataJSON: b64url(made.response.clientDataJSON),
      attestationObject: b64url(made.response.attestationObject) });
    if (r.approve) {
      msg.textContent = 'Now touch a key that is already enrolled, to approve the new one…';
      const a = await navigator.credentials.get({ publicKey: requestOptions(r.approve) });
      await api('/api/pair/key/enroll/approve', assertionBody(r.approve.challenge, a));
    }
    $('#sk-code').value = '';
    $('#sk-label').value = '';
    msg.textContent = 'Enrolled.';
  } catch (e) {
    msg.textContent = e && e.name === 'NotAllowedError'
      ? 'The key was not used; nothing was enrolled.' : `Not enrolled: ${e.message}`;
  }
  btn.disabled = false;
  await renderSecKeys();
}

async function openSecKeys() {
  $('#sk-msg').textContent = '';
  await renderSecKeys();
  $('#seckeydlg').showModal();
}

function wireSecKeys() {
  const b = $('#seckeysbtn');
  if (b) b.onclick = () => openSecKeys();
  const e = $('#sk-enroll');
  if (e) e.onclick = () => enrollKey();
}

/* ── rendering: a pane ───────────────────────────────────────────────── */
// A host:<name> shell lane renders as a terminal: monospace, prompt-prefixed, no bubbles.
const isTerm = p => (p.agent || '').startsWith('host:');

/* ── markdown ────────────────────────────────────────────────────────────
 * DOM built only from createElement/textContent, never innerHTML; links only
 * http(s). Must render partial input (an unclosed fence) since it runs every tick. */
function mdInline(s) {
  const frag = document.createDocumentFragment();
  const re = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)|(\[[^\]]+\]\((https?:\/\/[^\s)]+)\))/g;
  let last = 0, m;
  while ((m = re.exec(s))) {
    if (m.index > last) frag.append(s.slice(last, m.index));
    if (m[1]) frag.append(el('code', null, m[1].slice(1, -1)));
    else if (m[2]) frag.append(el('strong', null, m[2].slice(2, -2)));
    else if (m[3]) frag.append(el('em', null, m[3].slice(1, -1)));
    else if (m[4]) {
      const a = el('a', null, m[4].slice(1, m[4].indexOf(']')));
      a.href = m[5]; a.target = '_blank'; a.rel = 'noopener noreferrer';
      frag.append(a);
    }
    last = re.lastIndex;
  }
  if (last < s.length) frag.append(s.slice(last));
  return frag;
}
function md(text) {
  const box = el('div', 'msg md');
  const lines = String(text).split('\n');
  let i = 0, para = [], list = null;
  const closeList = () => { list = null; };
  const flushPara = () => {
    if (!para.length) return;
    const p = el('p'); p.append(mdInline(para.join('\n'))); box.append(p);
    para = [];
  };
  while (i < lines.length) {
    const ln = lines[i];
    if (/^```/.test(ln)) {                      // fence; unclosed = to the end
      flushPara(); closeList();
      const lang = codeLang(ln);
      const code = [];
      for (i++; i < lines.length && !/^```/.test(lines[i]); i++) code.push(lines[i]);
      i++;                                       // past the closing fence
      box.append(codeBlock(code.join('\n'), lang)); continue;
    }
    const h = /^(#{1,4})\s+(.*)$/.exec(ln);
    if (h) { flushPara(); closeList();
             const d = el('div', 'mdh mdh' + h[1].length); d.append(mdInline(h[2]));
             box.append(d); i++; continue; }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(ln)) {
      flushPara(); closeList(); box.append(el('hr')); i++; continue;
    }
    const li = /^\s*(?:[-*+]|\d+[.)])\s+(.*)$/.exec(ln);
    if (li) {
      flushPara();
      const ordered = /^\s*\d/.test(ln);
      const tag = ordered ? 'ol' : 'ul';
      if (!list || list.tagName.toLowerCase() !== tag) { list = el(tag); box.append(list); }
      const item = el('li'); item.append(mdInline(li[1])); list.append(item);
      i++; continue;
    }
    if (/^\s*\|.*\|\s*$/.test(ln)) {             // pipe table
      flushPara(); closeList();
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        if (!/^\s*\|[\s:|-]+\|\s*$/.test(lines[i])) {   // skip the ruler row
          rows.push(lines[i].trim().replace(/^\||\|$/g, '').split('|'));
        }
        i++;
      }
      const tb = el('table');
      rows.forEach((cells, r) => {
        const tr = el('tr');
        for (const c of cells) {
          const td = el(r === 0 ? 'th' : 'td'); td.append(mdInline(c.trim()));
          tr.append(td);
        }
        tb.append(tr);
      });
      const wrap = el('div', 'mdtbl'); wrap.append(tb); box.append(wrap);
      continue;
    }
    if (!ln.trim()) { flushPara(); closeList(); i++; continue; }
    closeList(); para.push(ln); i++;
  }
  flushPara();
  return box;
}

// The latest still-pending permission's full data, resolved from the
// transcript (p.pending carries only requestIds). Feeds the composer's
// number keys and Esc — the native-Claude dialog keys.
function pendingPerm(p) {
  for (let i = p.events.length - 1; i >= 0; i--) {
    const e = p.events[i];
    if (e.kind === 'permission' &&
        (p.pending || []).includes((e.data || {}).requestId)) return e.data;
  }
  return null;
}
// The options offered for a request: oversize keeps only refusals, matching permCard,
// so key N matches button N. A function declaration so a selftest can lift it by name.
function permOptions(d) {
  return (d.options || []).filter(o => !d.oversize || String(o.kind || '').startsWith('reject'));
}

function renderLog(p) {
  // Tool calls, plans and lifecycle noise collapse to one expandable line per run;
  // permissions and real errors are never collapsed.
  const log = el('div', 'log');
  const term = isTerm(p);
  const detailed = S.detail.has(p.id);
  let textBuf = null, thoughtBuf = null, pendingSteps = [], stepIx = new Map();
  // Expanded ⎿ rows persist across per-tick rebuilds; pruned below to rendered tool ids.
  const xopen = TEXPAND.get(p.id) || new Set();
  const xseen = new Set();

  // `/clear` hides everything up to its own marker; p.events keeps it all. The ACP
  // adapter drops the SDK's reset, so sessions.py writes the marker itself.
  let clearIx = -1;
  for (let i = p.events.length - 1; i >= 0; i--) {
    if (p.events[i].kind === 'cleared') { clearIx = i; break; }
  }
  const visible = clearIx >= 0 ? p.events.slice(clearIx + 1) : p.events;

  // Older events live only on disk: offer to load them 200 at a time. Skipped after
  // a clear, since everything earlier is pre-clear.
  const first = visible[0];
  if (clearIx < 0 && first && first.seq > 1) {
    const more = el('button', 'fbtn more',
                    `⋯ load earlier (${first.seq - 1} before this)`);
    more.onclick = async () => {
      more.disabled = true; more.textContent = 'loading…';
      try {
        const d = await api(`/api/session/history?pane=${p.id}` +
                            `&before=${first.seq}&n=200`);
        const evs = d.events || [];
        if (!evs.length) { more.textContent = 'nothing earlier on disk'; return; }
        p.events = evs.concat(p.events);
        render();
      } catch (e) { toast(e.message, true); more.disabled = false;
                    more.textContent = '⋯ load earlier'; }
    };
    log.appendChild(more);
  }

  // ACP streams tool_call_updates for the same toolCallId: merge into one row per call,
  // copying only fields an update carries (latest-wins would null the title).
  const pushStep = rec => {
    const k = rec.id;
    if (k && stepIx.has(k)) {
      const cur = pendingSteps[stepIx.get(k)];
      // Empty arrays carry nothing too: contentless updates send content:[].
      for (const [f, v] of Object.entries(rec))
        if (v != null && v !== '' && !(Array.isArray(v) && !v.length)) cur[f] = v;
      return;
    }
    if (k) stepIx.set(k, pendingSteps.length);
    pendingSteps.push(rec);
  };
  // Tool rows: ⏺ title with status as dot colour, then up to three ⎿ preview lines;
  // the row expands on click.
  const stepNode = r => {
    if (r.kind === 'plan' && Array.isArray(r.entries)) return planNode(r);
    const t = el('div', 'tool');
    const head = el('div', 'trow');
    head.append(
      el('span', 'tdot ' + (r.status === 'completed' ? 'ok' :
                            r.status === 'failed' ? 'bad' : 'run'), '⏺'),
      el('b', null, r.title || r.kind || 'tool'));
    t.append(head);
    const texts = [];
    for (const c of r.content || []) {
      const inner = (c && c.content) || c;
      if (inner && typeof inner.text === 'string' && inner.text) texts.push(inner.text);
    }
    const locs = (r.locations || []).map(l => l && l.path).filter(Boolean);
    const full = (texts.join('\n').trim() || locs.join('\n')).replace(/\s+$/, '');
    if (full) {
      const lines = full.split('\n');
      const res = el('div', 'tres');
      const elbow = el('span', 'tel', '⎿ ');
      const body = el('span');
      const paint = () => {
        const open = r.id && xopen.has(r.id);
        body.textContent = open || lines.length <= 3 ? full
          : lines.slice(0, 3).join('\n') + `\n… +${lines.length - 3} lines`;
      };
      paint();
      res.append(elbow, body);
      if (lines.length > 3 && r.id) {
        res.classList.add('x');
        res.title = 'click to expand';
        res.onclick = () => {
          xopen.has(r.id) ? xopen.delete(r.id) : xopen.add(r.id);
          paint();
        };
      }
      t.append(res);
    }
    return t;
  };
  // The agent's todo list, one glyph per entry as the native TUI draws it.
  const planNode = r => {
    const t = el('div', 'tool planbox');
    const head = el('div', 'trow');
    head.append(el('span', 'tdot run', '⏺'), el('b', null, 'Plan'));
    t.append(head);
    for (const en of r.entries) {
      const st = en.status || 'pending';
      const row = el('div', 'plent ' + st);
      row.append(el('span', 'pglyph',
                    st === 'completed' ? '☑' : st === 'in_progress' ? '◉' : '☐'),
                 el('span', null, en.content || ''));
      t.append(row);
    }
    return t;
  };
  const stepName = r => String(r.title || r.kind || 'tool').split(' ')[0];

  const flushThought = () => {
    if (thoughtBuf && thoughtBuf.trim()) {
      const d = el('div', 'thought');
      d.append(el('span', 'tmark', '∴ '), thoughtBuf.trim());
      log.appendChild(d);
    }
    thoughtBuf = null;
  };
  const flushText = () => {
    flushThought();
    if (textBuf && textBuf.trim()) {
      log.appendChild(term ? el('div', 'tout', textBuf) : md(textBuf));
    }
    textBuf = null;
  };
  const flushSteps = () => {
    if (!pendingSteps.length) return;
    const steps = pendingSteps; pendingSteps = []; stepIx = new Map();
    if (detailed) {
      for (const r of steps) log.appendChild(stepNode(r));
      return;
    }
    const names = [...new Set(steps.map(stepName))];
    const line = el('div', 'steps');
    line.append(el('span', 'cx', '▸'),
                `${steps.length} step${steps.length > 1 ? 's' : ''} · ` +
                names.slice(0, 3).join(', ') + (names.length > 3 ? '…' : ''));
    let open = false;
    const holder = el('div', 'detail');
    line.onclick = () => {
      open = !open;
      line.firstChild.textContent = open ? '▾' : '▸';
      holder.innerHTML = '';
      if (open) for (const r of steps) holder.appendChild(stepNode(r));
    };
    log.append(line, holder);
  };
  const flush = () => { flushText(); flushSteps(); };

  // Bound how many events become DOM per render (p.events keeps them all); a click
  // raises the cap for that pane. Thoughts don't count against it while hidden.
  const renderable = detailed ? visible : visible.filter(e => e.kind !== 'thought');
  const cap = LOG_CAP.get(p.id) || DEFAULT_LOG_CAP;
  const hidden = Math.max(0, renderable.length - cap);
  const events = hidden ? renderable.slice(-cap) : renderable;
  if (hidden) {
    const more = el('div', 'sys', `▲ ${hidden} earlier event${hidden > 1 ? 's' : ''} not shown — click to show more`);
    more.style.cursor = 'pointer';
    more.onclick = () => { LOG_CAP.set(p.id, cap + 1000); render(); };
    log.appendChild(more);
  }

  // Resolve each permission's outcome from the transcript. Pair by position, not by
  // requestId alone: agents reuse ids, so bind each card to the first outcome after
  // it; whatever is still open at the end is the one the agent is blocked on.
  const permOutcomes = new Map();   // permission event seq -> its outcome event
  const permOpen = new Map();       // requestId -> seq of its unanswered card
  for (const e of visible) {
    const rid = (e.data || {}).requestId;
    if (e.kind === 'permission') {
      permOpen.set(rid, e.seq);
    } else if (e.kind === 'permission_answered' || e.kind === 'permission_expired') {
      const open = permOpen.get(rid);
      if (open !== undefined) { permOutcomes.set(open, e); permOpen.delete(rid); }
    }
  }

  let turnT0 = null;                // the rendered turn's first message, for the meter
  for (const e of events) {
    const d = e.data || {};
    switch (e.kind) {
      case 'text': flushSteps(); textBuf = (textBuf || '') + (d.text || ''); break;
      // Thoughts render only in detail mode; text is flushed first to keep stream order.
      case 'thought':
        if (detailed) { flushSteps(); flushText();
                        thoughtBuf = (thoughtBuf || '') + (d.text || ''); }
        break;
      case 'user':
        flush();
        if (term) {
          const c = el('div', 'tcmd');
          c.append(el('span', 'pr', '❯'), ' ', d.text || '');
          log.appendChild(c);
        } else {
          const u = el('div', 'msg user', d.text || '');
          if (d.turn) u.dataset.turn = d.turn;   // a later `withdrawn` marks it
          // Pasted images: thumbnails from the hub (never inline bytes).
          if ((d.images || []).length) u.appendChild(shotStrip(p.id, d.images));
          // A turn sent by a script (consult, the CLI) is marked; `via` is the
          // caller's label, not proof of origin.
          if (d.via) {
            u.classList.add('via');
            u.prepend(el('span', 'viatag', 'via ' + d.via));
            u.title = `sent by ${d.via}, not typed here`;
          }
          log.appendChild(u);
        }
        break;
      // Next up: a typed-ahead message taken back before it started. Its bubble
      // stays (it was typed) but says it was never sent.
      case 'withdrawn': {
        flush();
        const u = d.turn && [...log.querySelectorAll('.msg.user')].find(x => x.dataset.turn === d.turn);
        if (u) { u.classList.add('withdrawn'); u.prepend(el('span', 'viatag', 'withdrawn — not sent')); }
        else log.appendChild(el('div', 'sys', 'a queued message was withdrawn — not sent'));
        break;
      }
      case 'queue': break;          // the Next up list, not the transcript
      case 'unsent': break;         // for waiting callers; withdrawn/note already say it
      case 'turn_start': break;     // for `corral-light say`; the transcript shows the turn itself
      // A message from another pane's agent: its own block, never the human bubble,
      // since it is untrusted. textContent only, so markup renders literally.
      case 'peer':
        flush();
        {
          const b = el('div', 'msg peer');
          b.appendChild(el('div', 'peerfrom',
            `from @${d.from_seat || d.from_pane || '?'}` + (d.hop > 1 ? ` · hop ${d.hop}` : '')));
          b.appendChild(el('div', 'peerbody', d.text || ''));
          // The hub, not the sender, flagged a claim of the human's approval
          // in the body: say plainly that it is the other agent's word.
          if (d.approval_claim) {
            b.appendChild(el('div', 'peerclaim',
              `⚠ unverified: claims your approval ("${d.approval_claim}"). Another agent cannot give it.`));
          }
          // The sender label is the supported path, not proof: any process of the
          // same user can send as that pane.
          b.title = `Sent by the agent in @${d.from_seat || d.from_pane || '?'} through `
                  + `Corral's seat tool. Not proof of origin: any process running `
                  + `as this user could send as that pane.`;
          log.appendChild(b);
        }
        break;
      case 'peer_result':
        if (d.delivered === false) {
          flush();
          log.appendChild(el('div', 'sys', `that message was not run — ${d.reason || 'unknown'}`));
        }
        break;
      case 'peer_queue':
        // A reply held for a pane waiting on its sender, recorded on both panes;
        // on the receiving side `delivered` prints nothing (the `peer` block does).
        if (!(d.side === 'to' && d.status === 'delivered')) {
          flush();
          const who = d.side === 'from' ? `to @${d.to_seat || '?'}`
                                        : `from @${d.from_seat || d.from_pane || '?'}`;
          const what = d.status === 'queued'
            ? (d.side === 'from' ? `queued until @${d.to_seat || '?'}'s turn ends`
                                 : 'queued until this turn ends')
            : `${d.status || '?'}` + (d.reason ? ` — ${d.reason}` : '');
          log.appendChild(el('div', 'sys', `message ${who}: ${what}`));
        }
        break;
      // ask_human: the agent's question for its human. Its own block, labelled
      // as the agent asking -- never the human bubble, never a system line.
      case 'question':
        flush();
        {
          const hub = d.source === 'hop-limit';
          const b = el('div', 'msg question' + (hub ? ' hub' : ''));
          b.dataset.qat = d.at || '';        // the banner shrinks while this is on screen
          b.appendChild(el('div', 'qwho', hub ? 'Corral paused this loop — not the agent'
            : d.replaces ? 'the agent asks you, replacing its earlier question'
                         : 'the agent asks you'));
          b.appendChild(el('div', 'qtext', d.text || ''));
          log.appendChild(b);
        }
        break;
      // A message this pane sent was refused at the pane-to-pane limit. When
      // it raised the hub's question, that block says it; otherwise (the
      // agent's own question was open) this line is the record.
      case 'peer_paused':
        if (!d.raised) {
          flush();
          log.appendChild(el('div', 'sys',
            `message to @${d.to_seat || '?'} refused at the pane-to-pane limit`));
        }
        break;
      case 'peer_chain_reset':
        flush();
        log.appendChild(el('div', 'sys', 'a human answered the loop pause — the message limit restarts'));
        break;
      case 'question_cleared':
        flush();
        log.appendChild(el('div', 'sys', d.reason === 'answered'
          ? 'question answered' : `question closed — ${d.reason || 'unknown'}`));
        break;
      case 'tool':
        flushText();
        if (d.id) xseen.add(d.id);
        pushStep({ id: d.id, title: d.title, kind: d.kind, status: d.status,
                   content: d.content, locations: d.locations });
        break;
      case 'plan':
        flushText();
        // One row, updated in place: each plan event replaces the list. The \u0000
        // prefix keeps a real toolCallId named "plan" from merging into it.
        pushStep({ id: '\u0000plan', kind: 'plan', entries: d.entries || [],
                   title: `plan · ${(d.entries || []).length} steps`, status: '' });
        break;
      // Never collapsed — the two things that must not be missed.
      case 'permission': flush();
        // Live only if this is the still-open card for that id AND the id is pending.
        log.appendChild(permCard(p, d, permOutcomes.get(e.seq),
                                 permOpen.get(d.requestId) === e.seq &&
                                 p.pending.includes(d.requestId)));
        break;
      case 'dead': {
        flush();
        const line = log.appendChild(el('div', 'sys err', `agent stopped — ${d.reason || 'unknown'}`));
        // Only on the death the pane is still in: an old one in the history
        // must not offer a button for a login that already came back.
        if (d.cause === 'auth' && p.agent === 'claude' && p.state === 'dead' &&
            p.deadCause === 'auth') line.appendChild(signInButton('banner', p.id));
        // Another vendor's own login (ChatGPT, Grok, Gemini): the same offer.
        else if (d.signIn && p.state === 'dead' && p.signIn === d.signIn)
          line.appendChild(laneSignInButton(p.signIn, 'banner', p.id));
        if (p.state === 'dead' && p.stop && p.stop.say && isLastDead(p, e)) {
          line.replaceChildren(el('div', 'stopsay', p.stop.say), ...line.childNodes);
          const acts = el('div', 'facts');
          if (p.resumable) {
            const rb = el('button', 'fbtn', 'Resume');
            rb.type = 'button'; rb.onclick = () => resumePane(p);
            acts.appendChild(rb);
          }
          acts.append(...stopButtons(p));
          if (acts.childNodes.length) line.append(acts);
        }
        break;
      }
      // "Review at the end": an in-branch edit the hub allowed once. Always
      // shown, so the transcript names every write that skipped a card.
      case 'permission_auto': {
        flush();
        const row = log.appendChild(el('div', 'sys auto', autoAllowedText(p, d)));
        row.title = `allowed once by the hub: every path is inside this pane's own branch\n` +
                    `the approval is the review of the whole change\ndigest ${d.digest || '?'}`;
        break;
      }
      // Quiet unless you asked for detail.
      case 'permission_answered':
        if (detailed) { flush(); log.appendChild(el('div', 'sys', answeredBy(d))); }
        break;
      case 'closed':
        if (detailed) { flush(); log.appendChild(el('div', 'sys', 'closed')); }
        break;
      case 'cancelled': flush(); log.appendChild(el('div', 'sys', 'cancelled')); break;
      case 'turn_end': {
        flush();
        // The meter: one line of state per turn, never advice (Freehand,
        // arXiv 2612.02442). A cleared turn has nothing to measure.
        if (d.stopReason === 'cleared') break;
        const t = meterText(d.usage, turnT0 ? (Date.parse(e.at) - Date.parse(turnT0)) / 1000 : null);
        if (t) { const m = el('div', 'sys meter', t);
                 m.title = METER_TITLE; log.appendChild(m); }
        turnT0 = null;
        break;
      }
    }
    // turn_start is the hub's own mark; a first message stands in when it is
    // outside the rendered slice.
    if (e.kind === 'turn_start') turnT0 = e.at;
    else if (e.kind === 'user' || e.kind === 'peer') turnT0 = turnT0 || e.at;
  }
  flush();
  // Prune held-open state to tool ids still in the rendered slice — the Set
  // stays bounded by the display cap, never a growing history.
  for (const k of [...xopen]) if (!xseen.has(k)) xopen.delete(k);
  TEXPAND.set(p.id, xopen);
  if (p.state === 'busy') {
    // Native spinner shape; the seconds advance in place (workingTick), so a
    // quiet pane needs no rebuild to keep counting.
    let t0 = null;
    for (let i = visible.length - 1; i >= 0; i--) {
      if (visible[i].kind === 'user' || visible[i].kind === 'peer') { t0 = visible[i].at; break; }
    }
    const w = el('div', 'sys working');
    if (t0) w.dataset.t0 = t0;
    // The hint is also the control: click it to stop, same as Esc or \u25a0 Stop.
    const hint = el('span', 'wstop', '(esc to interrupt)');
    hint.title = 'stop this turn';
    hint.onclick = () => api('/api/session/cancel', { pane: p.id })
      .catch(err => toast(err.message, true));
    w.append(el('span', 'wstar', '\u2733'), el('span', 'wtext', workingLabel(t0)), hint);
    log.appendChild(w);
  }
  return log;
}

function workingLabel(t0, nowMs) {
  const now = nowMs === undefined ? Date.now() : nowMs;
  const secs = t0 ? Math.max(0, Math.round((now - new Date(t0)) / 1000)) : null;
  return ' working\u2026' + (secs != null ? ` ${fmtElapsed(secs)}` : '') + '  ';
}

/* A running clock in human units: 45s, 32m, 1h 05m. Seconds only under a
 * minute, where they still move visibly; past that they are noise. Pure. */
function fmtElapsed(secs) {
  const s = Math.max(0, Math.floor(secs || 0));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`;
}

/* Once a second: advance every visible spinner's elapsed time without touching
 * the rest of the log. */
function workingTick() {
  for (const w of document.querySelectorAll('.pane > .log .working[data-t0]')) {
    const t = w.querySelector('.wtext');
    if (t) t.textContent = workingLabel(w.dataset.t0);
  }
}

/* Who answered a permission card, in words. The hub records the answering
 * client's own label (`via`); only the wall and the operator's terminal are
 * "you". A script's answer, or one recorded before labels existed, never is. */
/* One line for a hub-allowed in-branch edit: paths relative to the branch. */
function autoAllowedText(p, d) {
  const root = String((p.worktree && p.worktree.path) || '').replace(/\/+$/, '');
  const rel = x => root && String(x).startsWith(root + '/') ? String(x).slice(root.length + 1)
                                                             : homeTilde(x);
  const paths = (d.paths || []).map(rel);
  return `allowed in-branch ${d.kind || 'edit'}: ${paths.join(', ') || '?'} · ` +
         String(d.digest || '').slice(0, 8);
}

function answeredBy(d) {
  const opt = `“${d.optionId}”`;
  if (d.via === 'wall') return `you chose ${opt}`;
  if (d.via === 'terminal') return `you chose ${opt} in the terminal`;
  if (d.via === 'script') return `a script chose ${opt}, not you`;
  return `${opt} was chosen, but who answered was not recorded`;
}

/* What a permission request can do, read from the request itself. The agent
 * writes the description, so it never decides what is flagged. A pattern check
 * misses things: the card says so when it finds nothing. [level, words, pattern] */
const PERM_RISKS = [
  ['high', 'Runs downloaded code', /\b(?:curl|wget)\b[^\n;]{0,400}\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b/],
  ['high', 'Runs as administrator', /(?:^|[\s;&|(`"'])(?:sudo|doas)\s/],
  ['high', 'Deletes files', /(?:^|[\s;&|(`"'\/])(?:rm|rmdir|unlink|shred)\s|\s-delete\b|\bgit\s+clean\b|\bshutil\.rmtree\b|\bos\.(?:remove|unlink)\b|\.unlink\(/],
  ['high', 'Writes directly to a disk', /(?:^|[\s;&|(`"'])(?:dd\s+(?:if|of)=|mkfs|diskutil\s+(?:erase|partition))/],
  ['high', 'Deletes database data', /\b(?:drop\s+(?:table|database)|delete\s+from|truncate\s+table)\b/i],
  ['high', 'Can discard git work or history', /\bgit\b[^\n;|&]{0,200}\s(?:reset\s+--hard|push\s[^\n;|&]{0,200}(?:--force|-f\b)|branch\s+-D|checkout\s+--\s|restore\s|stash\s+(?:drop|clear))/],
  ['high', 'Publishes outside this machine', /\bgh\s+(?:pr|issue|release|repo|gist)\s+(?:create|merge|comment|edit|close|delete|review)\b|\b(?:npm|cargo|twine)\s+(?:publish|upload)\b/],
  ['high', 'Sends data to a web address', /\b(?:curl|wget)\b[^\n;|]{0,400}\s(?:-d|-F|-T|--data[\w-]*|--form[\w-]*|--json|--upload-file|--post-\w+|(?:-X|--request)[\s=]*(?:POST|PUT|PATCH|DELETE))\b/],
  ['high', 'Acts on another machine', /(?:^|[\s;&|(`"'])(?:ssh|scp|sftp)\s|\brsync\b[^\n;|]{0,400}\s[\w.@-]+:/],
  ['high', 'Stops or restarts programs', /(?:^|[\s;&|(`"'])(?:kill|pkill|killall|reboot|shutdown)\s|\blaunchctl\s+(?:kickstart|bootout|unload|stop|kill)\b|\bsystemctl\b[^\n;|]{0,80}\s(?:stop|restart|disable|kill)\b|\bdocker\b[^\n;|]{0,80}\s(?:stop|restart|kill|rm|down)\b/],
  ['high', 'May touch credentials', /(?:^|[\s\/"'=~])\.(?:ssh|key|aws|gnupg|netrc|env)(?=[\s\/"'.;]|$)|\bsecurity\s+find-|secret:\/\//],
  ['high', 'Changes tool or startup settings', /\.claude\/(?:settings|hooks)|LaunchAgents|LaunchDaemons|\.(?:zshrc|bashrc|zprofile|profile)\b|\bcrontab\s/],
  ['note', 'Pushes commits to the remote', /\bgit\b[^\n;|&]{0,200}\spush\b/],
  ['note', 'Changes file access', /(?:^|[\s;&|(`"'])(?:chmod|chown)\s/],
  ['note', 'Installs software', /\b(?:brew|npm|pnpm|yarn|pip3?|uv|cargo|gem|apt|apt-get)\s+(?:pip\s+)?(?:install|add|upgrade)\b/],
  ['note', 'Moves or overwrites files', /(?:^|[\s;&|(`"'])(?:mv|tee|truncate)\s|\bsed\s+-i|(?:^|\s)1?>{1,2}[ \t]*(?!\/dev\/null|&)[\w~.\/"'$]/m],
  ['note', 'Runs an inline script this check may misread', /\b(?:python3?|node|perl|ruby|osascript|(?:ba|z)?sh)\b[^\n;|&]{0,200}<<-?\s*['"]?\w|\b(?:python3?|node|perl|ruby|osascript)\s+(?:-\w+\s+)*-(?:c|e)\b|\b(?:ba|z)?sh\s+-l?c\b|(?:^|[\s;&|(])eval\s|\bbase64\s+(?:-d|-D|--decode)\b/],
];

// The shell command in a request, whatever the lane calls it; '' when none.
function permCommand(d) {
  const r = d.rawInput || {};
  const c = r.command ?? r.CommandLine ?? '';
  return Array.isArray(c) ? c.join(' ') : String(c);
}

function permRisks(d) {
  if (d.oversize) return [{ level: 'high', text: 'Too large to check or display', hit: '' }];
  const r = d.rawInput || {}, cmd = permCommand(d), out = [];
  const paths = [r.file_path, r.TargetFile, ...(d.locations || []).map(l => l && l.path),
                 ...(d.content || []).map(c => c && c.path)].filter(Boolean).join('\n');
  for (const [level, text, re] of PERM_RISKS) {
    // A file edit is judged by its paths: prose about `rm` in a file runs nothing.
    const m = re.exec(cmd || paths);
    if (!m) continue;
    // The line that raised it, so the flag can be judged without opening the rest.
    const src = cmd || paths, from = src.lastIndexOf('\n', m.index + 1) + 1;
    const at = Math.max(from, m.index - 20), end = src.indexOf('\n', m.index + 1);
    const hit = src.slice(at, end < 0 ? undefined : end).trim();
    out.push({ level, text, hit: hit.length > 90 ? hit.slice(0, 89) + '…' : hit });
  }
  if (r.dangerouslyDisableSandbox) out.push({ level: 'high', text: 'Runs outside the sandbox', hit: '' });
  if (d.kind === 'delete' && !cmd) out.push({ level: 'high', text: 'Deletes files', hit: '' });
  if (r.run_in_background || r.is_background) out.push({ level: 'note', text: 'Keeps running in the background', hit: '' });
  return out.sort((x, y) => (x.level === 'note') - (y.level === 'note'));
}

/* A diff side's lines, blank ones included. A final line break ends the last line
   rather than starting another, so `ends` says whether it was there. */
function permLines(text) {
  const t = String(text || ''), ends = t.endsWith('\n');
  return { lines: t ? (ends ? t.slice(0, -1) : t).split('\n') : [], ends };
}

/* The card's short form: what it does, a one-line preview, and what the link opens. */
function permSummary(d) {
  const clip = (t, n) => t.length > n ? t.slice(0, n - 1).trimEnd() + '…' : t;
  const one = t => String(t || '').replace(/\s+/g, ' ').trim();
  const r = d.rawInput || {}, cmd = permCommand(d).trim();
  if (cmd) {
    const lines = cmd.split('\n').length, flat = cmd.split('\n').map(one).filter(Boolean).join(' ⏎ ');
    // Only a command's `description` describes the action; in other tools it is data.
    const says = one(r.description);
    return { say: clip(says || 'Run a command: the agent gave no description', 240),
             agentSaid: !!says, preview: clip(flat, 120),
             ...(lines === 1 && flat.length <= 120
               ? { link: 'View full request', size: '' }      // the preview is the whole command
               : { link: 'View entire command', size: lines > 1 ? `${lines} lines` : `${cmd.length} characters` }) };
  }
  const diffs = (d.content || []).filter(c => c && c.type === 'diff');
  if (diffs.length) {
    const count = t => permLines(t).lines.length;
    const names = diffs.map(x => String(x.path || '?').split('/').pop());
    return { say: clip(`${diffs.some(x => x.oldText) ? 'Edit' : 'Write'} ${names.join(', ')}`, 240),
             agentSaid: false, preview: clip(diffs.map(x => homeTilde(x.path)).join(', '), 120),
             link: 'View entire change',
             size: `${diffs.reduce((n, x) => n + count(x.newText), 0)} new lines, ` +
                   `${diffs.reduce((n, x) => n + count(x.oldText), 0)} old` };
  }
  return { say: clip(one(d.title || d.kind || 'act'), 240), agentSaid: false, preview: '',
           link: 'View entire request', size: '' };
}

// Cards whose full request is held open: a rebuild must not snap it shut.
const PERM_OPEN = new Set();

// The permission card: what it does, what could go wrong, and a link to the exact
// request. `live` is passed in
// rather than derived from p.pending, because requestIds are reused and a stale
// card would carry a digest the server refuses.
function permCard(p, d, outcome, live) {
  const answered = !live;
  const c = el('div', 'perm');
  const sum = permSummary(d), risks = permRisks(d);
  const h = c.appendChild(el('div', 'h', sum.say));
  if (sum.agentSaid) h.title = 'The agent wrote this sentence. The risks below are read from the command itself.';
  for (const r of risks) {
    const row = c.appendChild(el('div', 'prisk ' + (r.level === 'high' ? 'high' : 'soft'), (r.level === 'high' ? '⚠ ' : '· ') + r.text));
    if (r.hit) row.appendChild(el('code', '', r.hit));
  }
  if (!risks.length) c.appendChild(el('div', 'prisk none', 'No known risks spotted. Automatic check, not a guarantee.'));
  if (sum.preview) c.appendChild(el('div', 'pprev', sum.preview));

  // The full request, one click away: every diff and the whole rawInput, since the
  // digest covers all of it.
  const full = el('div', 'pfull');
  if (d.oversize) {
    c.appendChild(el('div', 'why',
      `This request is ${Math.round((d.bytes || 0) / 1024)} KB — too large to ` +
      `display in full, so it was not kept. Approving what cannot be shown ` +
      `is not consent, so only refusal is offered here. Answer it in the ` +
      `agent's own surface if you need to allow it.`));
  } else {
    // The command as it will run, with real line breaks; the literal request follows.
    const cmd = permCommand(d);
    if (cmd) full.appendChild(el('pre', 'pcmd', cmd));
    // Every content entry: the digest covers content + locations + rawInput, so
    // non-diff entries render as literal JSON rather than being hidden.
    const diffs = [];
    for (const item of d.content || []) {
      if (item && item.type === 'diff') {
        diffs.push(item);
        full.appendChild(el('div', 'why', item.path || ''));
        const pre = el('pre');
        const was = permLines(item.oldText), now = permLines(item.newText);
        // Said only when the two sides differ in it; otherwise it is not a change.
        const differ = was.lines.length && now.lines.length && was.ends !== now.ends;
        for (const [side, cls, mark] of [[was, 'del', '- '], [now, 'add', '+ ']]) {
          for (const line of side.lines) pre.appendChild(el('span', cls, mark + line + '\n'));
          if (differ && !side.ends) pre.appendChild(el('span', 'eof', '\\ No line break at the end\n'));
        }
        const extra = Object.keys(item).filter(
          k => !['type', 'path', 'oldText', 'newText'].includes(k));
        if (extra.length) {
          const more = el('pre');
          more.textContent = JSON.stringify(
            Object.fromEntries(extra.map(k => [k, item[k]])), null, 1);
          pre.appendChild(more);
        }
        full.appendChild(pre);
      } else {
        const pre = el('pre');
        pre.textContent = typeof item === 'string'
          ? item : JSON.stringify(item, null, 1);
        full.appendChild(pre);
      }
    }
    const raw = el('pre');
    raw.textContent = JSON.stringify(d.rawInput || {}, null, 1);
    if (!diffs.length || (d.rawInput && Object.keys(d.rawInput).length)) {
      full.appendChild(raw);
    }
    for (const loc of d.locations || []) {
      if (!loc) continue;
      const keys = Object.keys(loc).filter(k => k !== 'path');
      full.appendChild(el('div', 'why', loc.path || ''));
      if (keys.length) {                  // line numbers, ranges, anything else
        const pre = el('pre');
        pre.textContent = JSON.stringify(loc, null, 1);
        full.appendChild(pre);
      }
    }
  }
  if (d.digest) {
    const g = el('div', 'why dig', `sha256 ${d.digest.slice(0, 16)}…`);
    g.title = `The approval is recorded against these exact bytes: ${d.digest}`;
    (d.oversize ? c : full).appendChild(g);
  }

  if (!d.oversize) {
    const key = d.card || d.digest || d.requestId;
    const link = el('button', 'linkbtn plink');
    link.type = 'button';
    const show = open => {
      full.hidden = !open;
      link.textContent = open ? 'Hide details' : sum.link + (sum.size ? ` · ${sum.size}` : '');
      link.setAttribute('aria-expanded', String(open));
    };
    link.onclick = () => {
      if (PERM_OPEN.has(key)) PERM_OPEN.delete(key); else PERM_OPEN.add(key);
      if (PERM_OPEN.size > 100) PERM_OPEN.delete(PERM_OPEN.values().next().value);
      show(PERM_OPEN.has(key));
    };
    show(PERM_OPEN.has(key));
    c.append(link, full);
  }

  if (answered) {
    // Distinguish a decision from an expiry or a dropped request.
    if (outcome && outcome.kind === 'permission_expired') {
      const reason = (outcome.data || {}).reason || 'expired';
      c.appendChild(el('div', 'why expired', `expired, unanswered — ${reason}`));
    } else if (outcome && outcome.kind === 'permission_answered') {
      c.appendChild(el('div', 'why', answeredBy(outcome.data)));
    } else {
      c.appendChild(el('div', 'why', 'answered'));
    }
    return c;
  }

  const opts = el('div', 'opts');
  // permOptions drops granting options for an undisplayable payload; the number
  // keys share it, so key N and button N match.
  permOptions(d).forEach((o, i) => {
    const kind = String(o.kind || '');
    const b = el('button', 'pbtn ' + (kind.startsWith('allow') ? 'allow' :
                                      kind.startsWith('reject') ? 'reject' : ''));
    b.append(el('span', 'pnum', String(i + 1)), o.name || o.optionId);
    b.onclick = async () => {
      try {
        await api('/api/session/permission',
                  { pane: p.id, requestId: d.requestId, optionId: o.optionId,
                    digest: d.digest, card: d.card, via: 'wall' });
      } catch (e) { toast(e.message, true); }
    };
    opts.appendChild(b);
  });
  c.appendChild(opts);
  return c;
}

// Panes are built once and updated in place: rebuilding the composer on every SSE
// event would destroy the caret, text and focus while typing. Header and transcript
// rebuild freely; the composer does not.
const PANES = new Map();      // paneId -> {root, head, log, comp, kind}
const TEXPAND = new Map();    // paneId -> Set(toolCallId) with ⎿ held open
const LOG_CAP = new Map();    // paneId -> how many recent events render to DOM
const DEFAULT_LOG_CAP = 300;

function buildPane(p) {
  const root = el('div', 'pane');
  root.dataset.pane = p.id;
  const head = el('div', 'ph');
  const ask = el('div', 'askslot');       // ask_human's banner, when open
  const log = el('div', 'log');
  const strip = el('div', 'agslot');     // the flow's progress strip, when one runs
  const next = el('div', 'nextslot');    // Next up: messages typed ahead of the turn
  const comp = el('div', 'compslot');
  root.append(head, ask, log, strip, next, comp);
  // The pane you last worked in, for f. Not S.focus: that one reorders the
  // roster, and clicking in a pane should not move the list under you.
  root.addEventListener('focusin', () => { S.active = p.id; });
  root.addEventListener('pointerdown', () => { S.active = p.id; });
  log.onscroll = () => {
    // Only whether the log is pinned to the bottom needs tracking.
    const rec = PANES.get(p.id);
    if (rec) rec.pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    // Near the top of a capped transcript, raise the cap (scroll-up loads more);
    // updatePane re-anchors by height delta so the view does not jump.
    const cap = LOG_CAP.get(p.id) || DEFAULT_LOG_CAP;
    if (rec && log.scrollTop < 80 && p.events.length > cap) {
      LOG_CAP.set(p.id, cap + 1000);
      updatePane(rec, p);
    }
  };
  return { root, head, ask, log, strip, next, comp, kind: null, pinned: true };
}

function composerKind(p) {
  // A dead pane with a session to load takes messages too: sending resumes it.
  if (p.state === 'dead') return p.resumable ? 'live' : 'none';
  return p.state === 'detached' ? 'detached' : 'live';
}

async function resumePane(p) {
  try { await api('/api/session/resume', { pane: p.id }); await refresh(); }
  catch (e) { toast(e.message, true); }
}

/* Everything renderLog's output depends on, as one string. A render whose
 * signature matches the last paint leaves the log's DOM alone: with several
 * panes on the wall, one pane's stream must not rebuild the others. The busy
 * spinner's seconds are not in it; workingTick updates them in place. */
function logSignature(p) {
  const evs = p.events || [];
  return [evs.length, evs.length ? evs[0].seq : 0, evs.length ? evs[evs.length - 1].seq : 0,
          S.detail.has(p.id) ? 1 : 0, LOG_CAP.get(p.id) || DEFAULT_LOG_CAP,
          p.state, (p.pending || []).join(','), p.deadCause || '', p.signIn || '', p.agent,
          p.resumeAt || '', p.stop ? p.stop.cause + (S.repair || {}).state : '',
          isTerm(p) ? 1 : 0].join('|');
}

/* The same for the header: title, state, pills and the buttons' modes. */
function headSignature(p) {
  const cfg = p.config || {}, u = p.usage || {};
  return [p.title, p.label, p.state, displayState(p), p.idleS >= 30 ? fmtAge(p.idleS) : '',
          p.seat, p.seatWithheld, p.posture, p.postureEnforced,
          (cfg.model || {}).value, (cfg.effort || {}).value, u.size, u.used,
          S.detail.has(p.id) ? 1 : 0, FIND.pane === p.id ? 1 : 0,
          p.portedFrom ? JSON.stringify(p.portedFrom) : '', p.cwd,
          p.goal ? JSON.stringify(p.goal) : '',
          p.remote ? JSON.stringify(p.remote) : '',
          JSON.stringify(wtPillModel(p.worktree)), JSON.stringify(paneMeta(p))].join('|');
}

function updatePane(rec, p) {
  // Hold the log still while a selection lives in it: a rebuild would delete the
  // selection, and re-anchoring by offset could land on different text.
  const live = liveLogSelection();
  const hold = SEL.down === p.id || (live && live.log === rec.log);
  const working = ['busy', 'uncertain', 'needs-you'].includes(p.state);
  rec.root.className = 'pane' + ((p.pending.length || p.question) ? ' attn' : '') +
                       (p.state === 'dead' ? ' dead' : '') +
                       (working ? ' working' : '') +
                       (hold ? ' selhold' : '') +
                       (isTerm(p) ? ' term' : '');
  const hsig = headSignature(p);
  if (hsig !== rec.headSig) {
    rec.headSig = hsig;
    rec.head.replaceChildren(...paneHead(p).childNodes);
  }
  const qb = questionBanner(p);
  if (rec.ask) rec.ask.replaceChildren(...(qb ? [qb] : []));

  // Rebuild the log only when what it shows changed; a held selection defers
  // the rebuild (the stale signature stays, so the next render catches up).
  if (!hold && logSignature(p) !== rec.logSig) {
    const wasPinned = rec.pinned;
    const oldHeight = rec.log.scrollHeight, oldTop = rec.log.scrollTop;
    rec.log.replaceChildren(...renderLog(p).childNodes);
    // If a capped transcript fits without overflow, raise the cap until it scrolls
    // or everything shows. Bounded so a pathological pane cannot loop.
    for (let guard = 0; guard < 5 &&
         rec.log.scrollHeight <= rec.log.clientHeight &&
         p.events.length > (LOG_CAP.get(p.id) || DEFAULT_LOG_CAP); guard++) {
      LOG_CAP.set(p.id, (LOG_CAP.get(p.id) || DEFAULT_LOG_CAP) + 1000);
      rec.log.replaceChildren(...renderLog(p).childNodes);
    }
    rec.logSig = logSignature(p);         // after the cap may have moved
    if (wasPinned) {
      rec.log.scrollTop = rec.log.scrollHeight;
    } else {
      // Scrolled up: each rebuild shrinks scrollHeight and the browser clamps
      // scrollTop, so re-anchor by the height delta instead.
      rec.log.scrollTop = Math.max(0, oldTop + (rec.log.scrollHeight - oldHeight));
    }
    // A rebuild abandons the find highlights' ranges; re-anchor on fresh DOM.
    if (FIND.pane === p.id) applyFind(p.id);
  }

  questionInView(rec, p);

  if (rec.strip && !isTerm(p)) {
    const av = paneAgents(p);
    const ssig = stripKey(av) + '|' + (AGHIDE.get(p.id) || '');
    if (ssig !== rec.stripSig) {
      rec.stripSig = ssig;
      const st = agentStrip(p, av);
      rec.strip.replaceChildren(...(st ? [st] : []));
    }
    if (AGDLG.pane === p.id && AGDLG.view !== av) renderAgents();
  }

  if (rec.next) {
    const m = nextUpModel(p);
    const nsig = JSON.stringify(m);
    if (nsig !== rec.nextSig) {
      rec.nextSig = nsig;
      rec.next.replaceChildren(...(m ? [nextUpEl(p, m)] : []));
    }
  }

  const kind = composerKind(p);
  if (kind !== rec.kind) {            // only a SHAPE change rebuilds it
    rec.kind = kind;
    rec.comp.replaceChildren(...(kind === 'none' ? [] : [composer(p, kind)]));
  }
  // A Stop left half-way (cancelled, or offering Force stop) re-arms once the
  // turn is really over, so the next turn starts with the polite press.
  if (!working) {
    const sb = rec.comp.querySelector('button.stop');
    if (sb && sb._reset) sb._reset();
  }
  return rec.root;
}

/* ── Next up: the messages typed ahead of a running turn ──────────────────
 * The hub lists them in run order (pane.queued, live `queue` events). Edit takes
 * one back into the composer, ✕ removes it; either way it is never sent. One
 * that already started cannot be taken back: the hub answers 409 and says so.
 * A message from another pane is listed, not withdrawable here, and panes on
 * another machine list theirs without the buttons (no remote route yet). */
const NEXT_UP_CHARS = 160;
function nextUpModel(p) {
  const items = (p && p.queued) || [];
  if (!items.length) return null;
  return {
    title: `Next up · ${items.length}`,
    items: items.map((it, i) => {
      const flat = String(it.text || '').split(/\s+/).join(' ').trim();
      return { turn: it.turn || '', n: i + 1, full: String(it.text || ''), peer: !!it.peer,
               text: flat.length > NEXT_UP_CHARS ? flat.slice(0, NEXT_UP_CHARS - 1) + '…' : flat,
               canWithdraw: !it.peer && !!it.turn };
    }),
  };
}
function nextUpEl(p, m) {
  const box = el('div', 'nextup');
  box.appendChild(el('div', 'nuh', m.title));
  for (const it of m.items) {
    const row = el('div', 'nurow' + (it.peer ? ' peer' : ''));
    row.appendChild(el('span', 'nun', it.n + '.'));
    const t = el('span', 'nut', it.text);
    t.title = it.full;
    row.appendChild(t);
    if (it.canWithdraw) {
      const ed = el('button', 'btn nued', 'Edit');
      ed.type = 'button';
      ed.title = 'take it back into the box to change it; nothing is sent until you send again';
      ed.onclick = () => withdrawQueued(p, it.turn, true);
      const rm = el('button', 'btn nurm', '✕');
      rm.type = 'button';
      rm.title = 'remove it; it will not be sent';
      rm.setAttribute('aria-label', 'remove from Next up');
      rm.onclick = () => withdrawQueued(p, it.turn, false);
      row.append(ed, rm);
    } else if (it.peer) {
      row.appendChild(el('span', 'nutag', 'from another pane'));
    }
    box.appendChild(row);
  }
  return box;
}
async function withdrawQueued(p, turn, edit) {
  let r;
  try {
    r = await api('/api/session/withdraw', { pane: p.id, turn });
  } catch (e) {
    toast(e.status === 409 ? 'too late: that message already started' : e.message, true);
    refresh().catch(() => {});
    return false;
  }
  // Mirror the hub until its `queue` event lands.
  p.queued = (p.queued || []).filter(x => x.turn !== turn);
  scheduleRender();
  if (edit) insertIntoComposer(p.id, (r.text || '') + '\n', 'back in the box, not sent: edit it, then send');
  else toast('removed from Next up; it will not be sent');
  return true;
}

/* ── pasted images (selftest_daily.mjs T-DD-15) ──────────────────────────────
 * Why an image cannot be attached here, or '' when it can. Mirrors the hub's
 * checks (sessions.save_image / send), so the refusal comes at paste time. */
const SHOT_MAX_BYTES = 3_750_000, SHOTS_PER_MESSAGE = 4;
const SHOT_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
function shotRefusal(p, f, have) {
  if (p.acceptsImages === false) return `${p.label || 'this agent'} does not take images: describe it, or save it and give the path`;
  if (!SHOT_TYPES.includes(f.type)) return 'only PNG, JPEG, GIF or WebP images can be pasted';
  if (f.size > SHOT_MAX_BYTES) return `that image is ${(f.size / 1e6).toFixed(1)} MB; the limit is 3.75 MB`;
  if (have >= SHOTS_PER_MESSAGE) return `at most ${SHOTS_PER_MESSAGE} images in one message`;
  return '';
}
function shotStrip(paneId, images) {
  const row = el('div', 'shotrow');
  for (const im of images) {
    const url = '/api/session/image?pane=' + encodeURIComponent(paneId) + '&sha=' + encodeURIComponent(im.sha);
    const a = el('a'); a.href = url; a.target = '_blank'; a.rel = 'noopener';
    a.title = 'open the image you sent';
    const img = el('img'); img.src = url; img.alt = 'image sent with this message'; img.loading = 'lazy';
    a.appendChild(img);
    row.appendChild(a);
  }
  return row;
}

/* ── @ mentions (selftest_daily.mjs T-DD-18) ────────────────────────────────
 * The `@word` being typed at the caret: `@` at the start or after a space,
 * then no space, up to 120 chars. {start, end, q} or null. */
function mentionAt(value, caret) {
  const before = String(value || '').slice(0, caret);
  const m = /(^|\s)@([^\s@]{0,120})$/.exec(before);
  return m ? { start: before.length - m[2].length - 1, end: caret, q: m[2] } : null;
}
/* Replace the `@word` with `@path ` and put the caret after it. */
function mentionInsert(value, at, path) {
  const ins = '@' + path + ' ';
  return { value: value.slice(0, at.start) + ins + value.slice(at.end), caret: at.start + ins.length };
}

/* ── agents: the savvy-progress mod, on the wall ────────────────────────────
 * A strip above the composer (the flow's title, phase, accepted tasks out of
 * planned) and an Agents dialog (running, finished and planned subagents).
 * Everything is derived from the pane's own `tool` and `turn_end` events, so a
 * reload draws what watching live drew. The tools the flow reports through are
 * progress_mcp.py's; the hub keeps their input, the name of each tool and the
 * Agent call a subagent's call belongs to (sessions.py tool_event).
 *
 * What the mod has and this does not: per-agent model requests are not sent to
 * Corral, so there is no per-agent context, token count or cost. A background
 * agent's finish is not reported either: it is read off the turn the hub holds
 * open until the agents it spawned are done (the next `turn_end`). */
const FLOW_TOOL = 'mcp__savvy-progress__progress';
const FLOW_STEP_TOOL = 'mcp__savvy-progress__step';
const FLOW_PHASES = ['plan', 'design', 'delegate', 'review', 'close'];
const FLOW_TIERS = ['fable', 'heavy', 'careful', 'medium', 'light'];
const FLOW_MAX_TASKS = 200;
// What each savvy tier runs on (the savvy-flow plugin's agent files), for a run
// whose Agent call names no model, and for planned tasks with no run yet.
const TIER_MODEL = { fable: 'Fable · high', heavy: 'Opus · xhigh', careful: 'Opus · high',
                     medium: 'Opus · medium', light: 'Opus · low' };
const AGVIEW = new Map();     // paneId -> {key, view}: derived once per event change
const AGHIDE = new Map();     // paneId -> the strip key its × dismissed
const AGDLG = { pane: null, view: null };

function agentNorm(s) {
  return String(s || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
}

/* `savvy-careful`, or `savvy-flow:savvy-careful` when the agents ship in a
 * plugin -> 'careful'; anything else -> 'other'. */
function agentTier(type) {
  const bare = String(type || '').replace(/^[^:]*:/, '');
  const t = bare.replace(/^savvy-/, '').toLowerCase();
  return bare.startsWith('savvy-') && FLOW_TIERS.includes(t) ? t : 'other';
}

function flowBlank() {
  return { title: 'savvy-flow', total: 0, done: 0, running: 0, phase: 'plan',
           finished: false, tasks: [] };
}

function flowIsNew(prev, input) {
  return !prev || prev.finished ||
         (input.title !== undefined && String(input.title).trim() !== prev.title);
}

/* One `progress` call over the flow so far: fields left out keep their value,
 * and a new title is a new flow (its counters never carry over). */
function flowMerge(prev, input) {
  const base = flowIsNew(prev, input) ? flowBlank() : { ...flowBlank(), ...prev };
  const tasks = Array.isArray(input.tasks)
    ? input.tasks.filter(t => t && String(t.title || '').trim()).slice(0, FLOW_MAX_TASKS)
        .map(t => ({ title: String(t.title).trim(),
                     tier: FLOW_TIERS.includes(t.tier) ? t.tier : '',
                     after: (Array.isArray(t.after) ? t.after : [])
                       .filter(n => Number.isInteger(n) && n > 0).slice(0, 20) }))
    : base.tasks;
  const num = v => (Number.isFinite(v) ? Math.round(v) : null);
  const total = Math.min(FLOW_MAX_TASKS, Math.max(0,
    num(input.total) ?? (Array.isArray(input.tasks) ? tasks.length : base.total)));
  const done = Math.min(total || Infinity, Math.max(0, num(input.done) ?? base.done));
  const phase = FLOW_PHASES.includes(input.phase) ? input.phase : base.phase;
  const finished = input.finished === true;
  return { ...base, title: String(input.title || '').trim() || base.title,
           total, done, tasks, finished, phase: finished ? 'close' : phase };
}

/* The first text of a tool event's content, for telling a background launch
 * ("Async agent launched…") from a foreground agent's answer. */
function toolText(d) {
  for (const c of d.content || []) {
    const t = c && c.content && c.content.type === 'text' ? c.content.text : null;
    if (typeof t === 'string' && t) return t;
  }
  return '';
}

/* -> {flow, agents, planned} from a pane's events (after its last /clear).
 * `live` is false for a dead pane: what still ran when it died has stopped. */
function agentView(events, live = true) {
  let from = 0;
  for (let i = events.length - 1; i >= 0; i--) {
    if (events[i].kind === 'cleared') { from = i + 1; break; }
  }
  const tools = new Map(), order = [], ends = [];
  for (let i = from; i < events.length; i++) {
    const ev = events[i], d = ev.data || {};
    const at = Date.parse(ev.at) || 0;
    if (ev.kind === 'turn_end') { ends.push({ at, seq: ev.seq, reason: d.stopReason }); continue; }
    if (ev.kind !== 'tool' || !d.id) continue;
    let r = tools.get(d.id);
    if (!r) {
      r = { id: d.id, name: '', parent: '', input: {}, status: '', title: '', text: '',
            first: at, last: at, seq: ev.seq, endSeq: ev.seq };
      tools.set(d.id, r); order.push(r);
    }
    r.last = at; r.endSeq = ev.seq;
    if (d.name) r.name = d.name;
    if (d.parent) r.parent = d.parent;
    if (d.input) r.input = d.input;            // each report carries the input so far
    if (d.status) r.status = d.status;
    if (d.title) r.title = d.title;
    const t = toolText(d);
    if (t) r.text = t;
  }

  // Children: a subagent's own tool calls, by the Agent call they belong to.
  const kids = new Map();
  for (const r of order) {
    if (!r.parent) continue;
    const k = kids.get(r.parent) || { n: 0, last: 0, lastSeq: 0, title: '', step: null };
    if (r.name === FLOW_STEP_TOOL) {
      if (r.status !== 'failed') {
        const s = k.step || {};
        k.step = { done: r.input.done ?? s.done ?? 0, total: r.input.total ?? s.total ?? 0,
                   note: r.input.note || '' };
      }
    } else if (r.name !== FLOW_TOOL) {          // a worker's progress call is ignored
      k.n++;
      k.title = r.title || r.name || k.title;
    }
    k.last = Math.max(k.last, r.last); k.lastSeq = Math.max(k.lastSeq, r.endSeq);
    kids.set(r.parent, k);
  }

  // The flow: the main session's `progress` calls, in order. A worker's is ignored.
  let flow = null, flowSeq = 0;
  for (const r of order) {
    if (r.name !== FLOW_TOOL || r.parent || r.status === 'failed') continue;
    if (flowIsNew(flow, r.input) && r.input.title !== undefined) flowSeq = r.seq;
    flow = flowMerge(flow, r.input);
  }

  const agents = [];
  for (const r of order) {
    if (!(r.name === 'Agent' || r.name === 'Task') || r.parent) continue;
    const k = kids.get(r.id) || { n: 0, last: 0, lastSeq: 0, title: '', step: null };
    const background = r.input.background === true || /^async agent launched/i.test(r.text);
    const activeSeq = Math.max(r.seq, k.lastSeq);
    const end = ends.find(e => e.seq > activeSeq);
    let status = 'running', endedAt = null;
    if (r.status === 'failed') { status = 'failed'; endedAt = r.last; }
    else if (!background && r.status === 'completed') { status = 'done'; endedAt = r.last; }
    else if (end) {
      // A foreground call still open when its turn ended was cut short.
      status = end.reason === 'cancelled' || !background ? 'stopped' : 'done';
      endedAt = Math.max(r.last, k.last) || end.at;
    } else if (!live) { status = 'stopped'; endedAt = Math.max(r.last, k.last); }
    const description = r.input.description || (r.title !== 'Task' ? r.title : '') || 'subagent';
    const type = r.input.subagent_type || 'general-purpose';
    const tier = agentTier(type);
    agents.push({ id: r.id, type, tier, description, background, status,
                  model: r.input.model || '', tierModel: TIER_MODEL[tier] || '',
                  startedAt: r.first, endedAt, seq: r.seq,
                  tools: k.n, lastTool: k.title, step: k.step,
                  round: 1 + agents.filter(a => agentNorm(a.description) === agentNorm(description)).length });
  }

  // A new flow starts with a clean list: what finished before it is the last flow's.
  const shown = flowSeq ? agents.filter(a => a.seq > flowSeq || a.status === 'running') : agents;
  // Safety net, as the mod's: savvy workers running with no report still draw a flow.
  if (!flow && shown.some(a => a.tier !== 'other')) flow = { ...flowBlank(), phase: 'delegate' };
  if (flow) flow.running = shown.filter(a => a.tier !== 'other' && a.status === 'running').length;
  const started = new Set(shown.map(a => agentNorm(a.description)));
  const planned = flow && !flow.finished
    ? flow.tasks.map((t, i) => ({ ...t, n: i + 1 })).filter(t => !started.has(agentNorm(t.title)))
    : [];
  return { flow, agents: shown, planned };
}

function paneAgents(p) {
  const evs = p.events || [];
  const key = [evs.length, evs.length ? evs[0].seq : 0, evs.length ? evs[evs.length - 1].seq : 0,
               p.state === 'dead' ? 0 : 1].join('|');
  const hit = AGVIEW.get(p.id);
  if (hit && hit.key === key) return hit.view;
  const view = agentView(evs, p.state !== 'dead');
  AGVIEW.set(p.id, { key, view });
  return view;
}

function flowLabel(f) {
  if (f.finished) return 'Done';
  if (f.phase === 'plan') return 'Plan';
  if (f.phase === 'design') return 'Design';
  const count = f.total ? `${f.done}/${f.total}` : `${f.running} running`;
  return `${f.phase === 'review' ? 'Review' : 'Tasks'} ${count}`;
}

function flowRatio(f) { return f.finished ? 1 : f.total ? Math.min(1, f.done / f.total) : 0; }

/* What the strip shows, as one string: the slot rebuilds only when it changes,
 * and a dismissed strip stays away until this moves on. */
function stripKey(v) {
  const running = v.agents.filter(a => a.status === 'running').length;
  if (v.flow) {
    const f = v.flow;
    return ['f', f.title, f.phase, f.total, f.done, f.running, f.finished, v.agents.length].join('|');
  }
  return running ? ['a', running, v.agents.length].join('|') : '';
}

function agentStrip(p, v) {
  const key = stripKey(v);
  if (!key || AGHIDE.get(p.id) === key) return null;
  const running = v.agents.filter(a => a.status === 'running').length;
  const s = el('div', 'agstrip' + (v.flow && v.flow.finished ? ' fin' : ''));
  if (v.flow) {
    const f = v.flow;
    s.appendChild(el('span', 'agdot'));
    const t = el('span', 'agtitle', f.title); t.title = f.title;
    s.appendChild(t);
    const bar = el('div', 'agbar');
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', String(f.total || 1));
    bar.setAttribute('aria-valuenow', String(f.finished ? f.total || 1 : f.done));
    const pct = Math.round(flowRatio(f) * 100);
    // Handed to workers, not yet accepted: a faint second layer.
    const run = el('div', 'agrun');
    run.style.width = (f.total ? Math.min(100, 100 * Math.min(f.total, f.done + f.running) / f.total) : 0) + '%';
    const fill = el('div', 'agfill');
    fill.style.width = pct + '%';
    bar.append(run, fill);
    for (let i = 1; i < f.total && f.total <= 40; i++) {
      const tk = el('i', 'agtick'); tk.style.left = (100 * i / f.total) + '%';
      bar.appendChild(tk);
    }
    bar.appendChild(el('span', 'agpill', flowLabel(f)));
    s.appendChild(bar);
    s.appendChild(el('span', 'agpct', pct + '%'));
  } else {
    s.appendChild(el('span', 'agdot'));
    s.appendChild(el('span', 'agtitle', 'Subagents'));
    s.appendChild(el('span', 'agsum', `${running} running · ${v.agents.length - running} finished`));
  }
  const open = el('button', 'agbtn', `${v.agents.length} agent${v.agents.length === 1 ? '' : 's'}`);
  open.type = 'button';
  open.title = 'running, finished and planned subagents';
  if (running) open.classList.add('live');
  open.onclick = () => openAgents(p);
  const x = el('button', 'agx', '×');
  x.type = 'button'; x.title = 'hide until the flow moves on';
  x.setAttribute('aria-label', 'hide the progress strip');
  x.onclick = () => { AGHIDE.set(p.id, key); render(); };
  s.append(open, x);
  return s;
}

function fmtSpan(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = String(s % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

function agentElapsed(a, now) { return (a.endedAt ?? Math.max(now, a.startedAt)) - a.startedAt; }

const AGENT_GLYPH = { running: '●', done: '✓', failed: '✗', stopped: '■', planned: '◷' };

function agentRow(a, now) {
  const row = el('div', 'agrow s-' + a.status + ' t-' + a.tier);
  row.appendChild(el('span', 'agglyph', AGENT_GLYPH[a.status] || '·'));
  const main = el('div', 'agmain');
  const top = el('div', 'agname');
  top.appendChild(el('span', 'agdesc', a.description));
  if (a.round > 1) top.appendChild(el('span', 'agbadge', `round ${a.round}`));
  if (a.background) top.appendChild(el('span', 'agbadge', 'background'));
  main.appendChild(top);
  const facts = [a.tier !== 'other' ? a.tier : a.type, a.model || a.tierModel,
                 a.tools ? `${a.tools} tool call${a.tools === 1 ? '' : 's'}` : ''].filter(Boolean);
  main.appendChild(el('div', 'agfacts', facts.join(' · ')));
  const note = a.step && a.step.note ? a.step.note : a.status === 'running' ? a.lastTool : '';
  if (note) main.appendChild(el('div', 'agnote', note));
  row.appendChild(main);
  const side = el('div', 'agside');
  const st = a.step;
  const prog = a.status === 'done' ? 1 : st && st.total ? Math.min(1, st.done / st.total) : null;
  if (prog != null) {
    const b = el('div', 'agmini');
    const f = el('div', 'agfill'); f.style.width = Math.round(prog * 100) + '%';
    b.appendChild(f);
    side.appendChild(b);
    if (st && st.total && a.status !== 'done') side.appendChild(el('span', 'agsteps', `${Math.min(st.done, st.total)}/${st.total}`));
  }
  const tm = el('span', 'agtime', fmtSpan(agentElapsed(a, now)));
  if (a.status === 'running') tm.dataset.t0 = String(a.startedAt);
  side.appendChild(tm);
  row.appendChild(side);
  return row;
}

function plannedRow(t) {
  const row = el('div', 'agrow s-planned t-' + (t.tier || 'other'));
  row.appendChild(el('span', 'agglyph', AGENT_GLYPH.planned));
  const main = el('div', 'agmain');
  const top = el('div', 'agname');
  top.appendChild(el('span', 'agdesc', `${t.n}. ${t.title}`));
  main.appendChild(top);
  const facts = [t.tier, TIER_MODEL[t.tier] || '',
                 t.after.length ? `after ${t.after.join(', ')}` : ''].filter(Boolean);
  main.appendChild(el('div', 'agfacts', facts.join(' · ')));
  row.appendChild(main);
  return row;
}

function renderAgents() {
  const p = AGDLG.pane && S.panes.get(AGDLG.pane);
  if (!p || !$('#agentsdlg').open) return;
  const v = paneAgents(p), now = Date.now();
  AGDLG.view = v;
  $('#ag-title').textContent = v.flow ? v.flow.title : 'Agents';
  $('#ag-pane').textContent = p.title || p.label || '';
  const running = v.agents.filter(a => a.status === 'running');
  const finished = v.agents.filter(a => a.status !== 'running');
  const start = Math.min(...v.agents.map(a => a.startedAt));
  const end = Math.max(...v.agents.map(a => a.endedAt ?? Math.max(now, a.startedAt)));
  const tiles = el('div', 'agtiles');
  const tile = (label, value) => {
    const t = el('div', 'agtile');
    t.append(el('span', 'k', label), el('span', 'v', value));
    tiles.appendChild(t);
  };
  if (v.flow) tile('Flow', flowLabel(v.flow));
  tile('Agents', String(v.agents.length));
  tile('Tool calls', String(v.agents.reduce((s, a) => s + a.tools, 0)));
  tile('Time', v.agents.length ? fmtSpan(end - start) : '0:00');
  const body = el('div', 'agbody');
  body.appendChild(tiles);
  const section = (title, rows) => {
    if (!rows.length) return;
    body.appendChild(el('div', 'agsec', `${title} · ${rows.length}`));
    for (const r of rows) body.appendChild(r);
  };
  section('Running', running.map(a => agentRow(a, now)));
  section('Planned', v.planned.map(plannedRow));
  section('Finished', finished.slice().reverse().map(a => agentRow(a, now)));
  if (!v.agents.length && !v.planned.length) body.appendChild(el('div', 'modline', 'No subagents yet.'));
  $('#ag-view').replaceChildren(body);
}

function openAgents(p) {
  AGDLG.pane = p.id;
  const d = $('#agentsdlg');
  if (!d.open) d.showModal();
  renderAgents();
}

/* Once a second while the dialog is open: the running agents' clocks. */
function agentsTick() {
  const d = $('#agentsdlg');
  if (!d || !d.open) return;
  const now = Date.now();
  for (const t of d.querySelectorAll('.agtime[data-t0]'))
    t.textContent = fmtSpan(now - Number(t.dataset.t0));
}

/* ── seats ───────────────────────────────────────────────────────────────
 * A name the operator gives a pane so other panes can address it; bound only
 * here, behind the pairing cookie. Edited in a dialog because the header
 * rebuilds on every event. */
function seatPill(p) {
  let b;
  if (p.seat) {
    b = el('button', 'pill seat', '@' + p.seat);
    b.title = `other panes can address this one as @${p.seat} — click to change or remove`;
  } else if (p.seatWithheld) {
    // Shown for what it is: the meta still says this name, but an open pane
    // created earlier already answers to it, so this one is not reachable.
    b = el('button', 'pill seat withheld', '@' + p.seatWithheld + ' withheld');
    b.title = `another open pane already answers to @${p.seatWithheld} and was `
            + `there first, so this one is not addressable by it — click to rebind`;
  } else {
    b = el('button', 'x seatadd', '＠');
    b.title = 'give this pane a seat — a name other panes can address it by';
  }
  b.type = 'button';
  b.onclick = () => openSeat(p);
  return b;
}

function openSeat(p) {
  const dlg = $('#seatdlg');
  if (!dlg) return toast('this page has no seat dialog', true);
  dlg._pane = p.id;
  $('#seat-for').textContent = p.title || p.label;
  $('#seat-name').value = p.seat || p.seatWithheld || '';
  $('#seat-unbind').disabled = !(p.seat || p.seatWithheld);
  dlg.showModal();
}

function wireSeat() {
  const dlg = $('#seatdlg');
  if (!dlg) return;
  // Enter binds: left to the browser it would submit via the first button (Cancel).
  // reportValidity() shows the grammar's message on a bad name.
  $('#seat-name').addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    if ($('#seat-name').reportValidity()) dlg.close('ok');
  });
  dlg.addEventListener('close', async () => {
    const how = dlg.returnValue;
    if (how !== 'ok' && how !== 'unbind') return;
    // Unbind posts "" -- the server's word for "no seat", not a name.
    const seat = how === 'unbind' ? '' : $('#seat-name').value.trim();
    try {
      const r = await api('/api/session/seat', { pane: dlg._pane, seat });
      toast(r.seat ? `this pane is now @${r.seat}` : 'seat removed');
      await refresh();
    } catch (e) { toast(e.message, true); }
  });
}

/* The pill for a lane whose posture Corral cannot set: harness rail (our adapter
 * asks before every write), chat only (no tools), or the vendor's own policy.
 * The vendor is the label's first word. */
function posturePill(p) {
  const vendor = String(p.label || p.agent || 'the agent')
    .split(/[\s(—-]/)[0] || p.label;
  let text, why;
  if (p.rail) {
    text = 'harness rail';
    why = `Corral cannot set a permission MODE on ${p.label}, but this lane `
        + `runs Corral's own adapter: it asks before every write or command, `
        + `with the exact bytes, and fails closed if nobody answers.`;
  } else if (p.tools === false) {
    text = 'chat only';
    why = `${p.label} has no tools, so it raises no permission requests. `
        + `An empty rail here is the lane's nature, not a rail that stopped `
        + `working.`;
  } else {
    text = `${vendor} policy`;
    why = `Corral cannot set the permission policy for ${p.label}. `
        + `Whatever that agent does by default is what you get.`;
  }
  const q = el('span', 'pill unknown', text);
  q.title = why;
  return q;
}

/* The pane header: one line of identity and controls, one quiet line of
 * facts. The eye needs the title and the state word at a glance; everything
 * else is plain text that reads only when looked for, not a row of badges.
 * Four controls stay visible (find, the ⋯ menu, minimize, close); every other
 * pane action lives in openPaneMenu, which the roster row opens too. */
/* The pinned goal's one line and its tooltip, or null. Pure (Node selftest). */
function goalLine(p) {
  const g = p && p.goal;
  if (!g || !g.task) return null;
  const text = '◎ ' + g.task + (g.done ? `  ·  done when ${g.done}` : '');
  return { text, title: `goal: ${g.task}` + (g.done ? `\ndone when: ${g.done}` : '') };
}

/* One-click destructive buttons ask once. The first click arms (the button
 * repaints to say what a second click does); a second within ARM_MS acts.
 * Keyed, not on the element: a pane head and the roster are rebuilt on every
 * update, and the armed face must survive that. Bounded: one entry per key,
 * dropped when it acts or goes stale. */
const ARMED = new Map();
const ARM_MS = 4000;
function isArmed(key) {
  const t = ARMED.get(key);
  if (t && Date.now() - t >= ARM_MS) ARMED.delete(key);
  return ARMED.has(key);
}
function armOrAct(key) {
  if (isArmed(key)) { ARMED.delete(key); return true; }
  ARMED.set(key, Date.now());
  scheduleRender();
  setTimeout(scheduleRender, ARM_MS + 50);     // the face goes back on its own
  return false;
}

function paneHead(p) {
  const h = el('div', 'ph');
  const row = el('div', 'ph1');
  const dsp = displayState(p);
  row.appendChild(el('span', 'dot d-' + dsp));
  const nm = el('span', 'nm', p.title || p.label);
  nm.title = p.title || p.label;
  row.appendChild(nm);
  // Display state, with the raw enum on the tooltip.
  const st = el('span', 'st d-' + dsp, DISPLAY_LABEL[dsp] || dsp);
  st.title = `${p.state}${p.idleS >= 30 ? ` · quiet ${fmtAge(p.idleS)}` : ''}`;
  row.appendChild(st);
  const ctl = el('span', 'ctl');
  // Literal smart-case find, every match highlighted; Enter/Shift+Enter walk them.
  const fnd = el('button', 'x find' + (FIND.pane === p.id ? ' fon' : ''), '⌕');
  fnd.type = 'button'; fnd.title = 'find in this conversation';
  fnd.onclick = () => toggleFind(p);
  const more = el('button', 'x more', '⋯');
  more.type = 'button'; more.title = 'more — every step, rename, pin, seat, pause…';
  more.setAttribute('aria-haspopup', 'menu');
  more.onclick = e => openPaneMenu(p, e.currentTarget);
  const min = el('button', 'x', '–'); min.type = 'button';
  min.title = 'minimize (keeps running)';
  min.onclick = () => setMin(p, true);
  const sure = isArmed('close:' + p.id);
  const x = el('button', 'x close' + (sure ? ' armed' : ''), sure ? 'close?' : '✕');
  x.type = 'button';
  x.title = sure ? 'click again to close: the agent stops and the pane goes to the archive'
                 : 'close: asks once';
  x.onclick = async () => {
    if (!armOrAct('close:' + p.id)) return;
    try { await api('/api/session/close', { pane: p.id }); await refresh(); }
    catch (e) { toast(e.message, true); } };
  ctl.append(fnd, more, min, x);
  row.appendChild(ctl);
  h.appendChild(row);

  // The goal it was started with, pinned under the title (text, never markup).
  const g = goalLine(p);
  if (g) {
    const gl = el('div', 'goal', g.text); gl.title = g.title;
    h.appendChild(gl);
  }
  // The facts, in the order they are asked for: who, where, on what, how.
  const facts = el('div', 'ph2');
  const fact = node => { node.classList.add('f'); facts.appendChild(node); return node; };
  const sp = seatPill(p);                     // the unseated ＠ lives in the menu instead
  if (p.seat || p.seatWithheld) fact(sp);
  const pm = paneMeta(p);
  const meta = el('span', 'meta', pm.text);
  if (pm.title) meta.title = pm.title;
  fact(meta);
  const wp = wtPillModel(p.worktree);        // own branch: opens review
  if (wp) {
    const b = el('button', wp.cls, wp.text);
    b.type = 'button'; b.title = wp.title;
    b.onclick = () => openReview(p);
    fact(b);
  }
  for (const cid of ['model', 'effort']) {
    const cfg = (p.config || {})[cid];
    if (!cfg || !cfg.value) continue;
    const b = el('button', 'cfg', (cid === 'effort' ? '⚡ ' : '') + cfg.value);
    b.type = 'button';
    b.title = `${cfg.name || cid} — click to change`;
    b.onclick = async () => {
      const opts = cfg.options || [];
      if (!opts.length) return;
      const cur = opts.findIndex(o => o.value === cfg.value);
      const next = opts[(cur + 1) % opts.length];          // cycle; the list is short
      try { await api('/api/session/config', { pane: p.id, configId: cid, value: next.value }); }
      catch (e) { toast(e.message, true); }
    };
    fact(b);
  }
  // Only claim a posture Corral actually imposed.
  if (p.postureEnforced === false) {
    fact(posturePill(p));
  } else {
    const q = el('span', p.posture, p.posture);
    q.title = { auto: 'auto — a classifier handles routine prompts',
                edits: 'edits — file edits auto-accepted, the rest asks',
                strict: 'strict — prompts on dangerous operations' }[p.posture] || p.posture;
    fact(q);
  }
  // ACP usage_update is unstable and may be missing or zero: say "unknown"
  // rather than a misleading "0% ctx", and never hide it.
  const u = p.usage || {};
  const pct = ctxPct(p);
  if (pct !== null) {
    const warn = pct >= CTX_WARN_PCT;
    const c = el('button', 'ctx' + (warn ? ' warn' : ''), `${pct}% ctx`);
    c.type = 'button';
    c.title = `${u.used.toLocaleString()} / ${u.size.toLocaleString()} tokens in context` +
              ' — click to compact or carry to a fresh pane';
    c.onclick = () => openCtxMenu(p, c);
    fact(c);
  } else {
    const c = el('button', 'ctx unk', 'ctx unknown');
    c.type = 'button';
    c.title = 'this lane has not reported its context use yet — click for options';
    c.onclick = () => openCtxMenu(p, c);
    fact(c);
  }
  if (p.remote) {
    // A pane on another hub this one drives (drive_remote.py).
    const r = p.remote;
    const tag = el('span', r.up ? 'remote' : 'remote warn',
                   r.up ? `on ${r.hub}` : `on ${r.hub} — not reachable`);
    tag.title = r.up ? `runs on ${r.hub}, as you; this wall works it over the hub link`
                     : `the link to ${r.hub} is down: ${r.error || 'no answer'}; ` +
                       `the agent keeps working there, and this pane catches up when ` +
                       `the link is back`;
    fact(tag);
  }
  if (p.portedFrom) {
    const pf = p.portedFrom;
    const tag = el('span', 'unknown', `↪ carried from ${pf.agent}`);
    tag.title = `transcript carried from pane ${pf.pane} on ${pf.host} — the model ` +
                `read it, it does not remember it` + (pf.delivered === false ? ' (NOT delivered)' : '');
    fact(tag);
  }
  h.appendChild(facts);
  return h;
}

/* ── the pane menu ───────────────────────────────────────────────────────
 * Every pane action that is not find, minimize or close, in one place. The
 * header's ⋯ drops it; a roster row opens the same menu on right-click or
 * its hover button. Built from fresh state when opened, so nothing in it
 * needs a slot in headSignature. `at` is the button it hangs from, or a
 * {x, y} point for a right-click. */
/* What the context control offers, from the pane's own facts. Compact only
 * when the agent advertises a compact command over ACP (no lane is assumed to
 * have one); Carry for any chat pane. Pure (Node selftest). */
function ctxActions(p) {
  const out = [];
  if (!p || isTerm(p) || p.state === 'dead' || p.state === 'detached') return out;
  const cmd = (p.commands || []).find(c => String(c.name || '').toLowerCase() === 'compact');
  if (cmd) out.push({ kind: 'compact', text: '/' + cmd.name,
                      label: p.state === 'busy' ? 'Compact after this turn' : 'Compact now' });
  if (featOn('port')) out.push({ kind: 'carry', label: 'Carry to a fresh pane…' });
  return out;
}

/* A one-line reading of the context, for the menu head. */
function ctxSummary(p) {
  const pct = ctxPct(p), u = (p && p.usage) || {};
  if (pct === null) return 'context use not reported by this lane';
  return `${pct}% context · ${u.used.toLocaleString()} of ${u.size.toLocaleString()} tokens`;
}

function openCtxMenu(p, at) {
  closePaneMenu();
  p = S.panes.get(p.id) || p;
  const veil = el('div', 'pmenu-veil');
  const m = el('div', 'pmenu');
  m.setAttribute('role', 'menu');
  m.appendChild(el('div', 'mh', ctxSummary(p)));
  const acts = ctxActions(p);
  if (!acts.length) m.appendChild(el('div', 'mh', 'nothing to do here while the agent is not running'));
  for (const a of acts) {
    const b = el('button', 'mi');
    b.type = 'button'; b.setAttribute('role', 'menuitem');
    b.appendChild(el('span', 'chk', ''));
    b.appendChild(el('span', 'ml', a.label));
    if (a.kind === 'compact') b.title = `sends ${a.text} to the agent`;
    else b.title = 'start a new pane that reads this transcript — you see the exact pack before it goes';
    b.onclick = async () => {
      closePaneMenu();
      try {
        if (a.kind === 'compact') {
          await api('/api/session/send', { pane: p.id, text: a.text });
          toast(p.state === 'busy' ? 'compact queued behind this turn' : 'compacting…');
        } else openPort(p);
      } catch (e) { toast(e.message, true); }
    };
    m.appendChild(b);
  }
  veil.onclick = closePaneMenu;
  m.onkeydown = e => { if (e.key === 'Escape') { e.preventDefault(); closePaneMenu(); } };
  document.body.append(veil, m);
  const pad = 8, r = at.getBoundingClientRect();
  const x = Math.max(pad, Math.min(r.left, window.innerWidth - m.offsetWidth - pad));
  const y = Math.max(pad, Math.min(r.bottom + 4, window.innerHeight - m.offsetHeight - pad));
  m.style.left = x + 'px'; m.style.top = y + 'px';
  m.querySelector('.mi')?.focus();
}

function closePaneMenu() {
  for (const n of document.querySelectorAll('.pmenu, .pmenu-veil')) n.remove();
}

function openPaneMenu(p, at) {
  closePaneMenu();
  p = S.panes.get(p.id) || p;
  const veil = el('div', 'pmenu-veil');
  const m = el('div', 'pmenu');
  m.setAttribute('role', 'menu');
  const head = el('div', 'mh', p.title || p.label);
  head.title = p.title || p.label;
  m.appendChild(head);
  const item = (label, run, o = {}) => {
    const b = el('button', 'mi' + (o.danger ? ' danger' : ''));
    b.type = 'button'; b.setAttribute('role', 'menuitem');
    b.appendChild(el('span', 'chk', o.on ? '✓' : ''));
    b.appendChild(el('span', 'ml', label));
    if (o.key) b.appendChild(el('kbd', 'mk', o.key));
    if (o.title) b.title = o.title;
    b.onclick = async () => {
      closePaneMenu();
      try { await run(); } catch (e) { toast(e.message, true); }
    };
    m.appendChild(b);
    return b;
  };
  const sep = () => m.appendChild(el('div', 'msep'));

  const dead = p.state === 'dead', detached = p.state === 'detached';
  const on = S.detail.has(p.id);
  item(on ? 'Showing every step' : 'Show every step', () => {
    on ? S.detail.delete(p.id) : S.detail.add(p.id);
    saveDetail(); render();
  }, { on, title: on ? 'click to collapse tool calls' : 'expand every tool call and thought' });
  if (p.worktree && p.worktree.phase === 'active' && featOn('worktrees')) {
    item('Review changes…', () => openReview(p), { key: 'r' });
  }
  if (!isTerm(p) && !p.remote) item('Ask a panel…', () => openPanel(p),
                        { title: 'the same question to other vendors\' agents, blind; the synthesis reports back here' });


  if (!isTerm(p) && !p.worktree) item('Changes in this folder…', () => openChanges(p),
                        { title: 'what changed since the last commit, read only' });
  if (!isTerm(p) && featOn('port')) item('Carry to a fresh pane…', () => openPort(p),
                        { title: 'start a new pane, on any agent, that reads this transcript' });
  if (!isNarrow()) item(S.wide === p.id ? 'Back to the whole wall' : 'Focus — this pane alone',
                        () => toggleWide(p), { key: 'f', on: S.wide === p.id });
  if (!isTerm(p)) {
    const av = paneAgents(p);
    if (av.agents.length || av.flow) {
      item('Agents…', () => openAgents(p), { title: 'running, finished and planned subagents' });
    }
  }
  sep();
  item('Rename…', () => { S.renaming = p.id; render(); });
  item(p.pinned ? 'Unpin' : 'Pin to the top', async () => {
    await api('/api/session/pin', { pane: p.id, pinned: !p.pinned }); await refresh();
  });
  item(p.seat ? `Seat · @${p.seat}…` : p.seatWithheld ? `Seat · @${p.seatWithheld} withheld…`
                                                      : 'Give it a seat…',
       () => openSeat(p),
       { title: 'a name other panes can address this one by' });
  sep();
  if (!dead && !detached) {
    item('Pause', async () => { await api('/api/session/pause', { pane: p.id }); await refresh(); },
         { title: 'stop the agent, keep the conversation' });
  }
  if ((dead && p.resumable) || detached) {
    item('Resume', () => resumePane(p), { title: 'restart the agent on this conversation' });
  }
  item(p.minimized ? 'Restore' : 'Minimize', () => setMin(p, !p.minimized));
  if (dead) item('Dismiss', () => forgetPane(p), { danger: true, title: 'remove it from the list' });
  item('Close', async () => { await api('/api/session/close', { pane: p.id }); await refresh(); },
       { danger: true, title: 'end the agent and file the conversation' });

  veil.onclick = closePaneMenu;
  veil.oncontextmenu = e => { e.preventDefault(); closePaneMenu(); };
  m.onkeydown = e => {
    const items = [...m.querySelectorAll('.mi')];
    const i = items.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); closePaneMenu(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
  };
  document.body.append(veil, m);
  // Place it, then keep it on screen.
  const pad = 8, vw = window.innerWidth, vh = window.innerHeight;
  let x, y;
  if (at && at.getBoundingClientRect) {
    const r = at.getBoundingClientRect();
    x = r.right - m.offsetWidth; y = r.bottom + 4;
  } else {
    x = at.x; y = at.y;
  }
  x = Math.max(pad, Math.min(x, vw - m.offsetWidth - pad));
  y = Math.max(pad, Math.min(y, vh - m.offsetHeight - pad));
  m.style.left = x + 'px'; m.style.top = y + 'px';
  m.querySelector('.mi')?.focus();
}

/* ── own branches ────────────────────────────────────────────────────────
 * A pane on its own git worktree and branch (docs/worktree-review-plan.md
 * §2.5): the New dialog's row, the header pill, the review dialog and the
 * rail card. Everything here builds nodes with el()/textContent; nothing in
 * this block parses HTML (T-UI-8). */
const WT_KEY = 'corral.ownBranch';         // repo top -> the checkbox, last time
const WT_SEEN_KEY = 'corral.wtSeen';       // pane id -> summary digest last reviewed
const RAE_KEY = 'corral.reviewAtEnd';      // repo top -> "Review at the end", last time
function shortSha(s) { return String(s || '').slice(0, 7); }
function homeTilde(s) {                   // anywhere in the text: warnings embed paths
  return String(s || '').replace(/(^|[\s'"(])\/(?:home|Users)\/[^/\s'"]+/g, '$1~');
}
function shq(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'"; }

function wtStore(key) {
  try {
    const v = JSON.parse(localStorage.getItem(key) || '{}');
    return v && typeof v === 'object' && !Array.isArray(v) ? v : {};
  } catch { return {}; }
}
function wtRemembered(top) { return wtStore(WT_KEY)[top] === true; }
function wtRemember(top, on) {
  const m = wtStore(WT_KEY);
  if (on) m[top] = true; else delete m[top];
  localStorage.setItem(WT_KEY, JSON.stringify(m));
}
function raeRemembered(top) { return wtStore(RAE_KEY)[top] === true; }
function raeRemember(top, on) {
  const m = wtStore(RAE_KEY);
  if (on) m[top] = true; else delete m[top];
  localStorage.setItem(RAE_KEY, JSON.stringify(m));
}
function wtSeen() { return wtStore(WT_SEEN_KEY); }
function wtMarkSeen(id, summary) {
  if (!summary || !summary.digest) return;
  const m = wtSeen();
  m[id] = summary.digest;
  localStorage.setItem(WT_SEEN_KEY, JSON.stringify(m));
}

/* What the New dialog's own-branch row shows. Hidden outside a repo and for a
 * lane that cannot take an own branch; a refused repo shows its reasons where
 * the checkbox would be. */
function wtRowModel(probe, laneRefusal, remembered) {
  if (!probe || !probe.inside || laneRefusal) return { show: false };
  const refusals = probe.refusals || [];
  if (refusals.length) return { show: true, checkbox: false, refusal: refusals.join(' · '),
                                warnings: [] };
  const branch = String(probe.branch || '').replace(/^refs\/heads\//, '');
  const from = probe.detached ? `a detached HEAD @ ${shortSha(probe.head)}`
                              : `${branch || 'HEAD'} @ ${shortSha(probe.head)}`;
  return { show: true, checkbox: true, checked: !!remembered, top: probe.top,
           cut: `cut from ${from}`, warnings: (probe.warnings || []).map(homeTilde) };
}

/* The body's `worktree` key: sent only when the box is checked AND visible,
 * and only for the folder and lane the probe answered about. */
function wtSubmit(model, checked, cwd, agent, rae) {
  if (!checked || !model || !model.show || !model.checkbox) return {};
  if (model.cwd !== cwd || model.agent !== agent)
    return { error: 'the folder or lane changed after it was checked for an own branch; ' +
                    'open New again' };
  // "Review at the end" rides only on an own branch (the hub refuses it alone).
  return rae ? { worktree: true, reviewAtEnd: true } : { worktree: true };
}

const WTP = { t: null, seq: 0 };
function wtProbeSoon(dlg, ms) {
  clearTimeout(WTP.t);
  WTP.t = setTimeout(() => wtProbe(dlg), ms);
}
async function wtProbe(dlg) {
  const cwd = $('#f-cwd').value.trim();
  const agent = dlg._chosenAgent ? dlg._chosenAgent() : '';
  const seq = ++WTP.seq;
  let d = null;
  if (cwd) {
    try { d = await api('/api/session/worktree/probe?cwd=' + encodeURIComponent(cwd)); }
    catch { d = null; }
  }
  if (seq !== WTP.seq) return;              // a newer probe was asked for
  const lanes = (d && d.laneRefusals) || {};
  const pr = d && d.probe;
  const m = wtRowModel(pr, agent in lanes ? lanes[agent] : 'unknown lane',
                       !!(pr && pr.top && wtRemembered(pr.top)));
  m.cwd = cwd; m.agent = agent;
  // Review at the end is per lane (the hub refuses it where its matrix failed).
  const raes = (d && d.raeRefusals) || {};
  m.raeRefusal = agent in raes ? raes[agent] : 'unknown lane';
  m.rae = !m.raeRefusal && !!(pr && pr.top && raeRemembered(pr.top));
  dlg._wt = m;
  paintWtRow(m);
}
function paintWtRow(m) {
  const row = $('#wtrow');
  if (!row) return;
  row.classList.toggle('hide', !m.show);
  $('#wt-check').classList.toggle('hide', !m.checkbox);
  $('#f-wt').checked = !!m.checked;
  $('#f-rae').checked = !!m.rae;
  paintRae();
  $('#wt-cut').textContent = m.cut || '';
  const hint = $('#wthint');
  hint.textContent = m.refusal ? 'Own branch unavailable: ' + m.refusal
                               : (m.warnings || []).join(' ');
  hint.classList.toggle('err', !!m.refusal);
}

/* "Review at the end" shows only under a ticked, visible Own branch box, and
 * only for a lane the hub offers it on. */
function raeShown(rowVisible, boxVisible, ticked, raeRefusal) {
  return !!(rowVisible && boxVisible && ticked && !raeRefusal);
}
/* Review at the end runs only under Strict (the hub refuses it otherwise):
 * ticking it moves the posture to Strict; leaving Strict unticks it. */
function raePosture(raeTicked, posture) {
  // 'strict' mirrors the hub's REVIEW_AT_END_POSTURE (sessions.py).
  if (raeTicked && posture !== 'strict') return { posture: 'strict', rae: true };
  return { posture, rae: !!raeTicked };
}
function raeAfterPosture(raeTicked, posture) { return !!raeTicked && posture === 'strict'; }
function raeSyncPosture() {
  const sel = $('#f-posture');
  if (!sel || sel.disabled || !$('#f-rae').checked) return;
  const r = raePosture(true, sel.value);
  if (r.posture !== sel.value) {
    sel.value = r.posture;
    sel.dispatchEvent(new Event('change'));
  }
}
function paintRae() {
  const row = $('#rae-check');
  if (!row) return;
  const dlg = $('#newdlg');
  const m = (dlg && dlg._wt) || {};
  const on = raeShown(!$('#wtrow').classList.contains('hide'),
                      !$('#wt-check').classList.contains('hide'), $('#f-wt').checked,
                      m.raeRefusal);
  row.classList.toggle('hide', !on);
  if (!on) $('#f-rae').checked = false;
  raeSyncPosture();
}

/* The header pill: `⎇ fix-login · 4 files +120 −8`. */
function wtPillModel(w) {
  if (!w) return null;
  const name = String(w.branch || '').replace(/^corral\//, '') || '(branch)';
  const s = w.summary;
  let text = '⎇ ' + name;
  if (w.phase === 'trashed') text += ' · discarded';
  else if (w.phase !== 'active') text += ' · ' + (w.phase || 'unknown');
  else if (s) text += s.files ? ` · ${s.files} file${s.files === 1 ? '' : 's'} +${s.added} −${s.deleted}`
                              : ' · no changes';
  const odd = w.phase !== 'active' && w.phase !== 'trashed';
  const gone = w.phase === 'trashed';    // discarded on purpose: an end state, not a fault
  const cls = 'pill wt' + ((w.blocked && !gone) || odd ? ' warn' : '') + (gone ? ' gone' : '');
  const title = [`own branch ${w.branch || ''}, cut from ${w.base || 'its base'} @ ${shortSha(w.baseSha)}`,
                 `worktree: ${w.path || '?'}`, w.blocked || '',
                 w.phase === 'active' ? 'click, or press r on the focused pane, to review' : '']
    .filter(Boolean).join('\n');
  return { text, cls, title };
}

/* `.meta`: the repo the user chose, not the worktree it runs in (tooltip). */
function paneMeta(p) {
  const w = p.worktree;
  if (!w || !w.repo) return { text: `${p.label} · ` + homeTilde(p.cwd), title: '' };
  const sub = w.subdir ? '/' + w.subdir : '';
  return { text: `${p.label} · ` + homeTilde(w.repo + sub),
           title: `running on its own branch in ${w.path}${sub}` };
}
function paneDir(p) {
  const w = p.worktree;
  return String((w && w.repo) || p.cwd || '').split('/').pop();
}

/* A worktree pane whose turn it is, with changes the user has not reviewed.
 * With "Review at the end" the hub keeps what was reviewed (so every device
 * agrees) and the card blocks: the approval for in-branch edits moved here.
 * That card must not age away: once the turn has ended it stays through
 * `idle` too (thirty quiet minutes, or a turn a peer started). */
function wtRailCards(panes, seen) {
  return panes.filter(p => {
    const w = p.worktree, s = w && w.summary;
    const last = w && w.reviewAtEnd ? w.reviewedDigest : seen[p.id];
    const shows = w && w.reviewAtEnd ? ['your-turn', 'idle'] : ['your-turn'];
    return !!(w && w.phase === 'active' && s && s.files > 0 &&
              shows.includes(displayState(p)) && s.digest !== last);
  });
}
/* A review that blocks: a "Review at the end" pane with unreviewed changes. */
function wtReviewDue(p) {
  return !!(p.worktree && p.worktree.reviewAtEnd && wtRailCards([p], {}).length);
}

/* `r` opens review: no modifier, not in a text field, not over a dialog. */
function reviewKey(e, target, dialogOpen) {
  return e.key === 'r' && !e.metaKey && !e.ctrlKey && !e.altKey &&
         !isTypingTarget(e.target) && !!target && !dialogOpen;
}
function anyDialogOpen() { return !!document.querySelector('dialog[open]'); }
function reviewTarget() {
  const p = S.panes.get(S.focus);
  return p && p.worktree && p.worktree.phase === 'active' && featOn('worktrees') ? p : null;
}

/* One file's unified patch as hunks of numbered lines. Pure (Node selftest). */
function parseUnified(patch) {
  const out = { head: [], hunks: [], binary: false, rename: null, mode: null };
  if (patch == null) return out;
  const rows = String(patch).split('\n');
  if (rows.length && rows[rows.length - 1] === '') rows.pop();
  let h = null, o = 0, n = 0, from = null;
  for (const raw of rows) {
    const cr = raw.endsWith('\r');
    const line = cr ? raw.slice(0, -1) : raw;
    const m = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@ ?(.*)$/.exec(line);
    if (m) {
      o = +m[1]; n = +m[2];
      h = { header: line, oldStart: o, newStart: n, context: m[3].trim(), lines: [] };
      out.hunks.push(h);
      continue;
    }
    if (!h) {                               // the file header, before any hunk
      out.head.push(line);
      let x;
      if (/^Binary files .* differ$/.test(line) || line === 'GIT binary patch') out.binary = true;
      else if ((x = /^rename from[ ](.*)$/.exec(line))) from = x[1];
      else if ((x = /^rename to[ ](.*)$/.exec(line))) out.rename = { from, to: x[1] };
      else if ((x = /^old mode[ ](\d+)$/.exec(line))) out.mode = { old: x[1], new: null };
      else if ((x = /^new mode[ ](\d+)$/.exec(line)) && out.mode) out.mode.new = x[1];
      continue;
    }
    const c = line[0];
    if (c === '+') h.lines.push({ t: 'add', text: line.slice(1), old: null, new: n++, cr });
    else if (c === '-') h.lines.push({ t: 'del', text: line.slice(1), old: o++, new: null, cr });
    else if (c === '\\') h.lines.push({ t: 'nonl', text: line.slice(2), old: null, new: null, cr: false });
    else h.lines.push({ t: 'ctx', text: line.slice(1), old: o++, new: n++, cr });
  }
  return out;
}

/* Which review buttons work, and why not when they do not. */
function reviewActions(snap, o) {
  const no = why => ({ ok: false, why });
  const yes = { ok: true, why: '' };
  if (!snap) {
    const w = no('waiting for the snapshot');
    return { commit: w, publish: w, discard: w, copy: w, refresh: yes, reviewed: w };
  }
  if (o.busy) {
    const w = no('another action is running');
    return { commit: w, publish: w, discard: w, copy: w, refresh: w, reviewed: w };
  }
  const uncommitted = snap.tree !== snap.head_tree;
  const ahead = snap.head !== snap.base_sha;
  const commit = !uncommitted ? no('nothing to commit: the reviewed files match the last commit')
               : !String(o.message || '').trim() ? no('write a commit message first')
               : { ok: true, why: '', note: 'Commits exactly the files shown, with git commit-tree: ' +
                   "this repo's commit hooks, such as pre-commit and commit-msg, do not run. " +
                   'Its pre-push hooks still run when you push.' };
  const remote = (snap.remotes || [])[o.remote || 0];
  const urls = remote ? remote.pushUrls || [] : [];
  // Left out for size, yet still untracked work: the hub refuses to push past it.
  const big = (snap.too_big || []).map(b => b.path);
  const bigN = big.length + (snap.too_big_omitted || 0);   // the review may have trimmed the list
  const them = bigN === 1 ? 'it' : 'them';
  const publish = uncommitted ? no('commit first: Push sends commits, not uncommitted files')
                : bigN ? no(`${big.length ? big.slice(0, 3).join(', ') : `${bigN} files`}` +
                                  `${bigN > Math.min(big.length, 3) && big.length ? ' and more' : ''} ` +
                                  `${bigN === 1 ? 'is' : 'are'} untracked and too large to ` +
                                  `commit; move ${them} out or add ${them} to .gitignore first`)
                : !ahead ? no('nothing to push: this branch has no commits past its base')
                : !remote ? no('this repo has no remote to push to')
                : urls.length !== 1 ? no(`${remote.name} has ${urls.length} push URLs; publishing needs exactly one`)
                : yes;
  const copy = ahead ? yes : no('nothing to merge yet: commit first');
  // "Review at the end": reading the diff is not the grant; this is, and it
  // is bound to the tree on screen (the hub refuses if the files moved).
  const sum = snap.summary || {};
  const reviewed = !o.reviewAtEnd ? no('this pane approves each edit on its card')
                 : !sum.files ? no('nothing to review: no changes against the base')
                 : o.reviewedDigest && o.reviewedDigest === sum.digest ? no('already reviewed')
                 : { ok: true, why: '', note: 'Lets the agent carry on. Covers exactly the ' +
                     'files shown; anything it changes later needs a new review.' };
  return { commit, publish, discard: yes, copy, refresh: yes, reviewed };
}

/* Request bodies, from the snapshot on screen: the server refuses if the
 * files moved since (409 `changed`), so what is posted is what was shown. */
// `digest` is the review's own (taken around its freeze): Commit and Mark
// reviewed clear the Review-at-the-end card only if the branch still reads so.
function commitBody(pane, snap, message) {
  return { pane, tree: snap.tree, head: snap.head, index_id: snap.index_id, message,
           digest: snap.reviewDigest || '' };
}
function publishBody(pane, snap, remote, pr) {
  return { pane, oid: snap.head, tree: snap.tree, remote: remote.name,
           push_url: remote.pushUrls[0], pr: pr || null };
}
function discardBody(pane, snap) { return { pane, tree: snap.tree }; }
function reviewedBody(pane, snap) {
  return { pane, tree: snap.tree, digest: snap.reviewDigest || '' };
}
function mergeCommand(w) { return `git -C ${shq(w.repo)} merge --no-ff ${shq(w.branch)}`; }

/* Run one action: busy while it runs; a 409 re-freezes the snapshot and keeps
 * the server's reason on screen; anything else is shown as it came. */
async function reviewRun(R, ops) {
  R.busy = true; ops.paint();
  try {
    const r = await ops.call();
    R.reason = '';
    await ops.after(r);
  } catch (e) {
    const why = (e.body && e.body.error) || e.message;
    if (e.status === 409) await ops.reload();
    R.reason = e.status === 409 ? `${why} (refreshed: the review now shows the current files)` : why;
  } finally {
    R.busy = false; ops.paint();
  }
}

function reviewBanners(snap) {
  const out = [];
  const n = (snap.ignored || {}).count || 0;
  if (n) out.push(`${n} ignored file${n === 1 ? ' is' : 's are'} not in this review; ` +
                  `Discard keeps ${n === 1 ? 'it' : 'them'} in trash.`);
  const big = snap.too_big || [];
  const bigN = big.length + (snap.too_big_omitted || 0);
  if (bigN) out.push('Left out for size, untracked and over 512 KiB: ' +
    (big.length ? big.slice(0, 5).map(b => b.path).join(', ') : `${bigN} file${bigN === 1 ? '' : 's'}`) +
    (big.length && bigN > 5 ? ` and ${bigN - Math.min(big.length, 5)} more` : '') +
    '. Commit leaves them out too.');
  const diff = snap.diff || {};
  const tests = (diff.files || []).filter(f => isTestPath(f.path));
  if (tests.length) out.push(`${tests.length} test file${tests.length === 1 ? '' : 's'} changed: ` +
    tests.slice(0, 5).map(f => f.path).join(', ') + (tests.length > 5 ? ` and ${tests.length - 5} more` : '') +
    '. A changed test can make a wrong change pass; read these first.');
  const bin = (diff.files || []).filter(f => f.binary).length;
  if (bin) out.push(`${bin} binary file${bin === 1 ? '' : 's'}, often build output such as ` +
                    '__pycache__; listed first.');
  if (diff.truncated) out.push('The diff hit its size limit, so some files show no lines. ' +
                               'Their changes are still in what you commit.');
  const sd = snap.staged_differs || [];
  if (sd.length) out.push('Staged differently from the file on disk: ' +
    sd.slice(0, 5).join(', ') + (sd.length > 5 ? ` and ${sd.length - 5} more` : '') +
    '. Commit takes the files as they are on disk and keeps the staged version as a recovery ref.');
  if (diff.files_omitted) out.push(`${diff.files_omitted} more changed file` +
    `${diff.files_omitted === 1 ? ' is' : 's are'} not listed: the review hit its size limit, and ` +
    'they are still in what you commit.');
  return out;
}

/* A test or test support file: mirrors sessions.is_test_path (a name or a
 * directory decides). Tagged in the review, since a changed test can make a
 * wrong change pass. Pure. */
function isTestPath(path) {
  const dirs = ['test', 'tests', '__tests__', 'spec', 'specs', 'testdata', 'fixtures', 'testkit'];
  const file = /^(test_.*\.py|.*_test\.(py|go|rs|rb)|conftest\.py|selftest_.*|.*\.(test|spec)\.[a-z0-9]+)$/;
  const parts = String(path || '').toLowerCase().split('/').filter(Boolean);
  if (!parts.length) return false;
  return parts.slice(0, -1).some(x => dirs.includes(x)) || file.test(parts[parts.length - 1]);
}

function fileRow(f, onclick) {
  const b = el('button', 'rrow');
  b.type = 'button';
  b.dataset.path = f.path;
  b.append(el('span', 'rst s-' + f.status, f.status), el('span', 'rpath', f.path));
  if (isTestPath(f.path)) b.append(el('span', 'rtest', 'test'));
  b.append(el('span', 'rnum', f.binary ? 'bin' : f.add == null ? '' : `+${f.add} −${f.del}`));
  b.title = f.old_path ? `${f.old_path} → ${f.path}` : f.path;
  b.onclick = onclick;
  return b;
}

/* One file's section. Binary, over-cap and cut-off files are one placeholder
 * line, never a node per line (T-UI-14). */
function diffNodes(f) {
  const box = el('section', 'rfile');
  box.dataset.path = f.path;
  const h = el('div', 'rfh');
  h.appendChild(el('span', 'rst s-' + f.status, f.status));
  h.appendChild(el('span', 'rpath', f.old_path ? `${f.old_path} → ${f.path}` : f.path));
  if (!f.binary && f.add != null) h.appendChild(el('span', 'rnum', `+${f.add} −${f.del}`));
  box.appendChild(h);
  const note = f.binary ? 'binary file, not shown'
             : f.too_big ? 'too large to show: over 512 KiB'
             : f.patch == null ? 'not shown: the review hit its size limit' : null;
  if (note) { box.appendChild(el('div', 'rnote', note)); return box; }
  const d = parseUnified(f.patch);
  if (d.mode) box.appendChild(el('div', 'rnote', `mode ${d.mode.old} → ${d.mode.new}`));
  if (d.binary) { box.appendChild(el('div', 'rnote', 'binary file, not shown')); return box; }
  if (!d.hunks.length && !d.mode) box.appendChild(el('div', 'rnote', 'no line changes'));
  const sign = { add: '+', del: '-', ctx: ' ', nonl: '\\ ' };
  for (const hk of d.hunks) {
    box.appendChild(el('div', 'rhunk', hk.header));
    for (const l of hk.lines) {
      const row = el('div', 'rl ' + l.t);
      const t = el('span', 'lt', sign[l.t] + l.text);
      if (l.cr) {
        const cr = el('span', 'cr', '␍');
        cr.title = 'this line ends in CRLF (a Windows line ending)';
        t.appendChild(cr);
      }
      row.append(el('span', 'ln', l.old == null ? '' : String(l.old)),
                 el('span', 'ln', l.new == null ? '' : String(l.new)), t);
      if (l.new != null) row.dataset.new = String(l.new);   // a challenge finding's anchor
      box.appendChild(row);
    }
  }
  return box;
}

/* ── the blind challenge (10x UX Part C) ─────────────────────────────────
 * A different vendor's model reviews the frozen diff against the operator's
 * criteria, blind to the author. Its findings are untrusted model output:
 * shown as text, never markup, and never a grant. */

/* Reviewer lanes: every runnable lane but the author's (SSH shells excluded).
 * The hub refuses a same-vendor pick, with its reason. */
function chlLanes(agents, authorLane) {
  return (agents || []).filter(a => a && a.key && a.key !== authorLane &&
                                    !String(a.key).startsWith('host:') && a.available !== false);
}
/* One challenge's head line, state and staleness against the tree on screen. */
function challengeModel(ch, tree) {
  const stale = !!ch.stale || !!(tree && ch.tree && ch.tree !== tree);
  const who = [ch.laneLabel || ch.lane, ch.model].filter(Boolean).join(' · ');
  const n = (ch.findings || []).length;
  const state = ch.state === 'running' ? 'reviewing…'
    : ch.state === 'done' ? `${ch.verdict || 'no verdict'} · ${n} finding${n === 1 ? '' : 's'}`
    : ch.state === 'unparsed' ? 'answered, but not in the asked-for form: its words are below'
    : ch.state === 'timed_out' ? 'timed out' : 'failed';
  const left = (ch.omitted || []).join(', ');
  // How contained the reviewer was, and what it asked to do anyway: a
  // reviewer asking to write or run is a sign the diff tried to steer it.
  const where = ch.sandboxed === false
    ? 'not sandboxed: this host opted out; read-only modes and declines still applied'
    : ch.sandboxed === true ? 'sandboxed, read-only' : '';     // older records: unknown
  const declined = (ch.declined || []).map(d => d.title || d.kind || 'an action');
  // The only network a sandboxed reviewer has: its vendor's API, by name.
  const net = (ch.egress || []).length ? 'network: ' + ch.egress.join(', ') : '';
  const refused = (ch.egressRefused || []).slice();
  return { stale, bad: ch.state === 'failed' || ch.state === 'timed_out', where, declined, net, refused,
           head: `${who} — ${state}` + (stale ? ' · stale: the branch changed since' : ''),
           note: [ch.error, ch.partial ? 'partial: ' + (left ? `left out ${left}`
                                                             : 'the diff was cut at its size limit')
                                       : ''].filter(Boolean).join(' · ') };
}
/* A finding's file as the diff names it: no ./, a/ or b/ prefix. */
function findingPath(f) { return String(f || '').replace(/^\.\//, '').replace(/^[ab]\//, ''); }
/* Findings anchored at a file and line (`path\0line` -> findings), and the rest. */
function anchorFindings(findings) {
  const at = new Map(), loose = [];
  for (const f of findings || []) {
    if (!f) continue;
    if (f.file && Number.isInteger(f.line) && f.line > 0) {
      const k = findingPath(f.file) + '\0' + f.line;
      if (!at.has(k)) at.set(k, []);
      at.get(k).push(f);
    } else loose.push(f);
  }
  return { at, loose };
}
function findingText(f) {
  const where = f.file ? findingPath(f.file) + (f.line ? ':' + f.line : '') + ' · ' : '';
  return `${where}${f.severity || 'unknown'}: ${f.claim || ''}` + (f.evidence ? ` — ${f.evidence}` : '');
}
/* Put the newest done challenge's anchored findings under their diff lines.
 * -> the findings that found no line on screen. */
function markFindings(diff, ch, stale) {
  for (const n of [...diff.querySelectorAll('.rfind')]) n.remove();
  if (!ch || ch.state !== 'done') return [];
  // A stale challenge's line numbers belong to an older tree: placed on
  // today's diff they would sit under unrelated lines. List them instead.
  if (stale) return (ch.findings || []).filter(Boolean);
  const { at, loose } = anchorFindings(ch.findings);
  const placed = new Set();
  for (const box of diff.children) {
    const path = box.dataset && box.dataset.path;
    if (!path) continue;
    for (const row of [...box.querySelectorAll('.rl[data-new]')]) {
      const k = path + '\0' + row.dataset.new;
      if (!at.has(k) || placed.has(k)) continue;
      placed.add(k);
      let after = row;
      for (const f of at.get(k)) {
        const m = el('div', 'rfind ' + (f.severity || '') + (stale ? ' stale' : ''));
        m.append(el('span', null, findingText(f)),
                 el('span', 'cu', ` · ${ch.laneLabel || ch.lane}, untrusted`));
        after.after(m);
        after = m;
      }
    }
  }
  return [...loose, ...[...at].filter(([k]) => !placed.has(k)).flatMap(([, fs]) => fs)];
}
function challengeNode(ch, tree, unplaced) {
  const m = challengeModel(ch, tree);
  const c = el('div', 'chl' + (m.stale ? ' stale' : '') + (m.bad ? ' bad' : ''));
  c.appendChild(el('div', 'ch', m.head));
  c.appendChild(el('div', 'cu', `criteria: ${ch.criteria || ''}`));
  if (m.note) c.appendChild(el('div', 'cu', m.note));
  if (m.where) c.appendChild(el('div', 'cu' + (ch.sandboxed === false ? ' warn' : ''), m.where));
  if (m.net) c.appendChild(el('div', 'cu', m.net));
  if (m.refused.length)
    c.appendChild(el('div', 'fnd warn', `blocked network requests to: ${m.refused.slice(0, 5).join(', ')}` +
                     ' — only its vendor is reachable'));
  if (m.declined.length)
    c.appendChild(el('div', 'fnd warn', `declined ${m.declined.length} request` +
                     `${m.declined.length === 1 ? '' : 's'} by the reviewer to act: ` +
                     m.declined.slice(0, 5).join('; ') +
                     ' — the diff may be trying to steer reviewers'));
  if (ch.state === 'done' || ch.state === 'unparsed')
    c.appendChild(el('div', 'cu', `untrusted output from ${ch.laneLabel || ch.lane}; ` +
                                  'advice only, it approves nothing'));
  for (const f of unplaced || []) c.appendChild(el('div', 'fnd', findingText(f)));
  if (ch.state === 'unparsed' && ch.raw) c.appendChild(el('pre', null, ch.raw));
  const acts = el('div', 'facts');
  if (m.stale || m.bad) {
    const again = el('button', 'fbtn', 'Challenge again');
    again.type = 'button';
    again.onclick = () => startChallenge(ch.lane, ch.criteria);
    acts.appendChild(again);
  }
  const rp = ch.reviewerPane && S.panes.get(ch.reviewerPane);
  if (rp) {
    const open = el('button', 'fbtn', 'Open the reviewer');
    open.type = 'button';
    open.onclick = () => { $('#revdlg').close(); openFromRail(rp); };
    acts.appendChild(open);
  }
  if (acts.children.length) c.appendChild(acts);
  return c;
}
function paintChallenge(p, snap) {
  const out = $('#chl-out');
  if (!out) return;
  const list = (p && p.worktree && p.worktree.challenges) || [];
  const tree = snap && snap.tree;
  const sel = $('#chl-lane'), lanes = chlLanes(S.agents, p && p.agent);
  const sig = lanes.map(a => a.key).join(',');
  if (sel.dataset.sig !== sig) {
    const keep = sel.value;
    sel.replaceChildren(...lanes.map(a => { const o = el('option', null, a.label); o.value = a.key; return o; }));
    sel.dataset.sig = sig;
    if (lanes.some(a => a.key === keep)) sel.value = keep;
  }
  const running = list.some(c => c.state === 'running');
  const start = $('#chl-start');
  start.disabled = R.busy || R.loading || !snap || running || !lanes.length;
  start.title = running ? 'a challenge of this branch is already running'
              : !lanes.length ? 'no other lane is available to review' : '';
  $('#chl-sum').textContent = list[0] ? '· ' + challengeModel(list[0], tree).head : '';
  const newest = list[0];
  const unplaced = markFindings($('#rev-diff'), newest, newest && challengeModel(newest, tree).stale);
  out.replaceChildren(...list.map((ch, i) => challengeNode(ch, tree, i === 0 ? unplaced
                                                                            : ch.findings)));
}
async function startChallenge(lane, criteria) {
  criteria = String(criteria || '').trim();
  if (!criteria) return toast('write the acceptance criteria first: the reviewer checks the change against them', true);
  if (!lane) return toast('pick a reviewer', true);
  $('#rev-chl').open = true;
  try {
    await api('/api/session/worktree/challenge', { pane: R.pane, lane, criteria });
    await refresh();
  } catch (e) {
    toast((e.body && e.body.error) || e.message, true);
  }
  paintReview();
}

/* ── the test badge (docs/test-runner-plan.md) ───────────────────────────
 * The operator's configured test command, run sandboxed on the frozen tree
 * on screen. Information only: nothing in reviewActions reads it, so it can
 * never hold back a commit or a push. A pass means the command exited 0 on
 * this tree, not that the change is safe. */
const TEST_GAPS = 'Runs the branch as frozen here, not merged with the base. ' +
  'Submodules, LFS content and export-ignore files are not in the tested copy.';
/* The badge for the tree on screen: its state, words and whether Run is offered. */
function testBadgeModel(t, tree, files) {
  t = t || {};
  const list = t.attempts || [];
  const last = list[0] || null;
  const active = !!last && (last.state === 'queued' || last.state === 'running');
  const stale = !!last && !active && (!!last.stale || !!(tree && last.tree !== tree));
  const cmd = (t.argv || []).join(' ');
  let state, text, note = '';
  if (active) {
    state = last.state;
    text = last.state === 'queued' ? 'tests: queued' : 'tests: running…';
  } else if (t.configError) {
    state = 'unconfigured'; text = 'tests: command refused'; note = t.configError;
  } else if (!t.configured) {
    state = 'unconfigured'; text = 'tests: no command configured';
    note = `Add an argv for ${t.repo || 'this repository'} to ${t.configPath || 'test-commands.json'} on the hub.`;
  } else if (t.available === false) {
    state = 'unavailable'; text = 'tests: sandbox unavailable'; note = t.why || '';
  } else if (!last) {
    state = 'none'; text = 'tests: not run on this tree';
  } else if (stale) {
    state = 'stale'; text = 'tests: stale';
    note = `The last run, ${testStateWords(last)}, was of an older tree or command.`;
  } else {
    state = last.state; text = 'tests: ' + testStateWords(last); note = last.error || '';
  }
  const touched = (files || []).some(f => /(^|\/)\.gitattributes$/.test(String(f.path || '')));
  const earlier = !active && !stale && last
    ? list.filter(a => a !== last && a.key === last.key && a.state !== last.state).length : 0;
  return { state, text, note, stale, active, last, cmd,
           history: earlier ? `${earlier} earlier run${earlier === 1 ? '' : 's'} of this tree ended differently` : '',
           gaps: TEST_GAPS + (touched ? ' This change edits .gitattributes, which can leave files out.' : ''),
           canRun: !!tree && !!t.configured && !t.configError && t.available !== false && !active };
}
/* One attempt in words. A pass is worded as what it is: an exit code. */
function testStateWords(a) {
  const secs = a.seconds != null ? ` in ${a.seconds}s` : '';
  const nth = a.n > 1 ? ` on retry ${a.n}` : '';
  return a.state === 'passed' ? `command exited 0${nth}${secs}`
    : a.state === 'failed' ? `failed, exit ${a.exit}${nth}${secs}`
    : a.state === 'timed_out' ? `timed out after ${a.timeout}s`
    : a.state === 'unavailable' ? 'sandbox unavailable, nothing ran'
    : a.state === 'error' ? 'could not run' : String(a.state || '');
}
function paintTests(p, snap) {
  const box = $('#rev-tests');
  if (!box) return;
  const m = testBadgeModel(p && p.worktree && p.worktree.tests, snap && snap.tree,
                           snap && (snap.diff || {}).files);
  const badge = $('#tst-badge');
  badge.textContent = m.text;
  badge.className = 'tstbadge ' + m.state;
  $('#tst-note').textContent = [m.note, m.history].filter(Boolean).join(' · ');
  $('#tst-gaps').textContent = (m.cmd ? `Command: ${m.cmd}. ` : '') + m.gaps +
    ' Information only: it never blocks commit or push.';
  const run = $('#tst-run');
  run.disabled = R.busy || R.loading || !m.canRun;
  run.textContent = m.last && !m.stale ? 'Run again' : 'Run tests';
  const show = $('#tst-show'), log = $('#tst-log');
  const has = !!m.last && !m.active && m.last.logBytes > 0;
  show.classList.toggle('hide', !has);
  show.dataset.id = has ? m.last.id : '';
  if (!has || log.dataset.id !== m.last.id) { log.classList.add('hide'); log.textContent = ''; log.dataset.id = ''; }
}
async function runTests() {
  if (!R.snap) return;
  try {
    await api('/api/session/worktree/test', { pane: R.pane, tree: R.snap.tree });
    await refresh();
  } catch (e) {
    toast((e.body && e.body.error) || e.message, true);
  }
  paintReview();
}
async function showTestLog() {
  const log = $('#tst-log'), id = $('#tst-show').dataset.id;
  if (!id) return;
  if (!log.classList.contains('hide') && log.dataset.id === id) { log.classList.add('hide'); return; }
  try {
    const q = new URLSearchParams({ pane: R.pane, id });
    const r = await api('/api/session/worktree/testlog?' + q);
    // Untrusted output from the code under test: plain text, never markup.
    log.textContent = r.log || '';
    log.dataset.id = id;
    log.classList.remove('hide');
  } catch (e) {
    toast(e.message, true);
  }
}

/* The review dialog. R.snap is what is on screen; every action posts from it. */
const R = { pane: null, snap: null, busy: false, loading: false, reason: '', done: null,
            painted: null };

// Dismiss a dead pane. An own-branch pane asks first (F7): the hub answers
// 409 own_branch, and the user picks review (to Discard) or keep-and-dismiss.
async function forgetPane(p) {
  try { await api('/api/session/forget', { pane: p.id }); await refresh(); return; }
  catch (err) {
    if (!(err.status === 409 && err.body && err.body.reason === 'own_branch')) {
      toast(err.message, true); return;
    }
    // Review opens only on an active branch; any other phase goes straight to keep-and-dismiss.
    if (p.worktree && p.worktree.phase === 'active' &&
        confirm(err.message + '\n\nOpen review to discard the branch?')) { openReview(p); return; }
    if (!confirm('Dismiss the pane and keep the branch? Reopen it from the archive to get back to it.')) return;
    try { await api('/api/session/forget', { pane: p.id, keep_branch: true }); await refresh(); }
    catch (e2) { toast(e2.message, true); }
  }
}

async function openReview(p) {
  const dlg = $('#revdlg');
  if (!dlg || !p || !p.worktree) return;
  if (p.worktree.phase !== 'active')
    return toast(p.worktree.blocked || 'this branch is not active, so there is nothing to review', true);
  Object.assign(R, { pane: p.id, snap: null, busy: false, reason: '', done: null, painted: null });
  $('#rev-msg').value = '';
  $('#rev-filter').value = '';
  $('#rev-pr').checked = false;
  $('#rev-prtitle').value = p.title || '';
  // Criteria are remembered per pane: the newest challenge's, if any.
  const last = (p.worktree.challenges || [])[0];
  $('#chl-criteria').value = (last && last.criteria) || '';
  if (!dlg.open) dlg.showModal();
  await loadReview();
}

async function loadReview() {
  R.loading = true; paintReview();
  try {
    R.snap = await api('/api/session/worktree/snapshot', { pane: R.pane });
    wtMarkSeen(R.pane, R.snap.summary);
    scheduleRender();                      // the rail card goes once reviewed
  } catch (e) {
    R.snap = null;
    R.reason = (e.body && e.body.error) || e.message;
  } finally {
    R.loading = false; paintReview();
  }
}

function applyReviewFilter() {
  const q = $('#rev-filter').value.trim().toLowerCase();
  for (const box of [$('#rev-list'), $('#rev-diff')])
    for (const c of box.children)
      c.classList.toggle('hide', !!q && !String(c.dataset.path || '').toLowerCase().includes(q));
}

function paintReview() {
  const dlg = $('#revdlg');
  if (!dlg) return;
  const p = S.panes.get(R.pane);
  const w = (p && p.worktree) || {};
  const snap = R.snap;
  $('#rev-title').textContent = 'Review ⎇ ' + String(w.branch || '').replace(/^corral\//, '');
  const files = snap ? [...((snap.diff || {}).files || [])]
    .sort((a, b) => (b.binary ? 1 : 0) - (a.binary ? 1 : 0)) : [];
  $('#rev-sub').textContent = R.loading ? 'freezing a snapshot…'
    : snap ? `${files.length} file${files.length === 1 ? '' : 's'} against ` +
             `${w.base || 'the base'} @ ${shortSha(snap.base_sha)} · ` +
             (snap.tree !== snap.head_tree ? 'not committed yet'
              : (snap.too_big || []).length ? 'committed, except files left out for size'
              : 'all committed')
    : '';
  const rr = $('#rev-reason');
  rr.textContent = R.reason;
  rr.classList.toggle('hide', !R.reason);
  const done = $('#rev-done');
  done.replaceChildren();
  if (R.done) {
    done.appendChild(el('span', null, R.done.text));
    if (R.done.url && /^https:\/\//.test(R.done.url)) {
      const a = el('a', null, R.done.url);
      a.href = R.done.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      done.append(el('span', null, ' · '), a);
    }
  }
  $('#rev-banners').replaceChildren(...(snap ? reviewBanners(snap) : [])
    .map(t => el('p', 'revbanner', t)));
  if (R.painted !== snap) {                 // rebuild the diff only for a new snapshot
    R.painted = snap;
    const diff = $('#rev-diff');
    $('#rev-list').replaceChildren(...files.map(f => fileRow(f, () => {
      const box = [...diff.children].find(c => c.dataset.path === f.path);
      if (box) box.scrollIntoView({ block: 'start' });
    })));
    diff.replaceChildren(...files.map(diffNodes));
    if (snap && !files.length) diff.appendChild(el('div', 'rnote', 'no changes against the base'));
    const sel = $('#rev-remote');
    sel.replaceChildren(...((snap && snap.remotes) || []).map((r, i) => {
      const o = el('option', null, r.name); o.value = String(i); return o;
    }));
    applyReviewFilter();
  }
  const remotes = (snap && snap.remotes) || [];
  const remote = remotes[+$('#rev-remote').value || 0];
  $('#rev-remoterow').classList.toggle('hide', !remotes.length);
  $('#rev-url').textContent = !remote ? 'this repo has no remote to push to'
    : remote.pushUrls.length === 1 ? remote.pushUrls[0] : `${remote.pushUrls.length} push URLs`;
  const gh = remote && remote.pushUrls.length === 1 ? remote.githubRepo : null;
  $('#rev-prrow').classList.toggle('hide', !gh);
  $('#rev-prrepo').textContent = gh || '';
  const prOn = !!gh && $('#rev-pr').checked;
  $('#rev-prtitlerow').classList.toggle('hide', !prOn);
  $('#rev-publish').textContent = prOn ? 'Push & open PR' : 'Push';
  const ra = reviewActions(snap, { message: $('#rev-msg').value, busy: R.busy || R.loading,
                                   remote: +$('#rev-remote').value || 0,
                                   reviewAtEnd: !!w.reviewAtEnd, reviewedDigest: w.reviewedDigest });
  $('#rev-reviewed').classList.toggle('hide', !w.reviewAtEnd);
  for (const [id, k] of [['#rev-commit', 'commit'], ['#rev-publish', 'publish'],
                         ['#rev-discard', 'discard'], ['#rev-copy', 'copy'],
                         ['#rev-refresh', 'refresh'], ['#rev-reviewed', 'reviewed']]) {
    $(id).disabled = !ra[k].ok;
    $(id).title = ra[k].ok ? ra[k].note || '' : ra[k].why;
  }
  $('#rev-why').textContent = snap && !R.busy
    ? [!ra.commit.ok && `Commit: ${ra.commit.why}.`, !ra.publish.ok && `Push: ${ra.publish.why}.`]
        .filter(Boolean).join(' ')
    : '';
  paintChallenge(p, snap);
  paintTests(p, snap);
}

function wireReview() {
  const dlg = $('#revdlg');
  if (!dlg) return;
  const run = (call, after) => reviewRun(R, { call, after, reload: loadReview, paint: paintReview });
  // Enter in a field must not submit the form (its first submit button is Close).
  for (const id of ['#rev-msg', '#rev-filter', '#rev-prtitle']) {
    $(id).addEventListener('keydown', e => {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      if (id === '#rev-msg' && !$('#rev-commit').disabled) $('#rev-commit').click();
    });
  }
  $('#rev-msg').oninput = paintReview;
  $('#rev-filter').oninput = applyReviewFilter;
  $('#rev-remote').onchange = paintReview;
  $('#rev-pr').onchange = paintReview;
  $('#chl-start').onclick = () => startChallenge($('#chl-lane').value, $('#chl-criteria').value);
  $('#tst-run').onclick = runTests;
  $('#tst-show').onclick = showTestLog;
  $('#rev-refresh').onclick = () => { R.reason = ''; R.done = null; loadReview(); };
  $('#rev-commit').onclick = () => run(
    () => api('/api/session/worktree/commit',
              commitBody(R.pane, R.snap, $('#rev-msg').value.trim())),
    async r => {
      R.done = { text: r.noop ? 'nothing to commit: the files match the last commit'
                              : `committed ${shortSha(r.commit)}` };
      $('#rev-msg').value = '';
      await loadReview();
    });
  $('#rev-reviewed').onclick = () => run(
    () => api('/api/session/worktree/reviewed', reviewedBody(R.pane, R.snap)),
    async r => {
      const p = S.panes.get(R.pane);
      if (p && p.worktree) p.worktree.reviewedDigest = r.reviewed;
      dlg.close();
      toast('reviewed: the agent carries on');
      await refresh();
    });
  $('#rev-publish').onclick = () => {
    const remote = ((R.snap && R.snap.remotes) || [])[+$('#rev-remote').value || 0];
    if (!remote) return;
    const pr = remote.githubRepo && $('#rev-pr').checked
      ? { repo: remote.githubRepo, title: $('#rev-prtitle').value.trim(), body: '' } : null;
    run(() => api('/api/session/worktree/publish', publishBody(R.pane, R.snap, remote, pr)),
        async r => {
          R.done = { text: `pushed ${shortSha(r.pushed)} to ${remote.name}`,
                     url: r.pr_url || r.compare_url || null };
          await loadReview();
        });
  };
  $('#rev-copy').onclick = e => {
    const p = S.panes.get(R.pane);
    if (p && p.worktree) copyText(mergeCommand(p.worktree), e.clientX, e.clientY);
  };
  $('#rev-discard').onclick = () => {
    if (!confirm('Discard this branch? Its agent stops. The branch is kept as a recovery ' +
                 'ref and its files move to trash; nothing is deleted.')) return;
    run(() => api('/api/session/worktree/discard', discardBody(R.pane, R.snap)),
        async r => {
          dlg.close();
          toast(`branch discarded: kept as ${r.recovery_ref}`);
          await refresh();
        });
  };
}
/* ── end own branches ─────────────────────────────────────────────────── */

/* ── copy & find ─────────────────────────────────────────────────────────
 * Release-to-copy, double-click word copy, selections that survive live output
 * (the hold in updatePane), and highlighted find. */
const SEL = { down: null };            // paneId a drag started in, until mouseup

// The element-or-null a node's enclosing pane log, for scoping copy-on-select
// to transcripts (never the composer, the rail, or the library article).
function logOf(n) {
  const e = n && (n.nodeType === 1 ? n : n.parentElement);
  return e && e.closest ? e.closest('.pane > .log') : null;
}

function liveLogSelection() {
  const s = window.getSelection();
  if (!s || s.isCollapsed || !s.rangeCount) return null;
  const log = logOf(s.getRangeAt(0).commonAncestorContainer);
  return log ? { sel: s, log } : null;
}

/* The fence's info word ("```python title" -> "python"), or ''. Shown as a
 * label only; nothing is highlighted, so nothing has to parse the code. */
function codeLang(fence) {
  const m = /^```\s*([\w+#.-]{1,20})/.exec(String(fence || ''));
  return m ? m[1].toLowerCase() : '';
}

/* A fenced block with a Copy button: selecting a long block by hand is awkward
 * on a desktop and impossible on a phone. Text only (textContent). */
function codeBlock(text, lang) {
  const wrap = el('div', 'codeblk');
  const pre = el('pre'); pre.append(el('code', null, text));
  const bar = el('div', 'codebar');
  if (lang) bar.appendChild(el('span', 'codelang', lang));
  const b = el('button', 'codecopy', 'Copy');
  b.type = 'button'; b.title = 'copy this block';
  b.onclick = e => {
    e.stopPropagation();
    copyExact(text).then(ok => {
      b.textContent = ok ? 'Copied' : 'Copy failed';
      setTimeout(() => { b.textContent = 'Copy'; }, 1200);
    });
  };
  bar.appendChild(b);
  wrap.append(bar, pre);
  return wrap;
}

/* Copy exactly `text`. The async clipboard needs a secure context, and the wall
 * is usually plain http on the LAN, so fall back to a throwaway textarea. */
async function copyExact(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text); return true;
    }
  } catch { /* fall through */ }
  const ta = el('textarea');
  ta.value = text; ta.setAttribute('readonly', '');
  ta.style.position = 'fixed'; ta.style.top = '-1000px'; ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove();
  return ok;
}

async function copyText(text, x, y) {
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; }
  catch { try { ok = document.execCommand('copy'); } catch { /* stays false */ } }
  if (ok) copyFlash(x, y); else toast('copy failed — clipboard unavailable', true);
}

// A small "copied" that drifts up from the cursor and fades; toasts are for problems.
function copyFlash(x, y) {
  const f = el('div', 'copyflash', 'copied');
  f.style.left = x + 'px'; f.style.top = y + 'px';
  document.body.appendChild(f);
  requestAnimationFrame(() => f.classList.add('go'));
  setTimeout(() => f.remove(), 900);
}

function wireCopySelect() {
  document.addEventListener('mousedown', e => {
    const log = logOf(e.target);
    SEL.down = log ? log.parentElement.dataset.pane : null;
  });
  document.addEventListener('mouseup', e => {
    SEL.down = null;
    // Let the browser finish building the selection first — on a double-click
    // the word is not selected yet when mouseup fires.
    setTimeout(() => {
      const live = liveLogSelection();
      if (!live) {                     // drag ended empty — release any hold
        if (document.querySelector('.pane.selhold')) render();
        return;
      }
      const text = live.sel.toString();
      if (text.trim()) copyText(text, e.clientX, e.clientY);
    }, 0);
  });
  document.addEventListener('selectionchange', () => {
    // The held pane catches up the moment the selection stops existing.
    if (document.querySelector('.pane.selhold') && !liveLogSelection() && !SEL.down)
      render();
  });
}

/* Find-in-pane. One find at a time — CSS.highlights is a page-global
 * registry, and two panes fighting over 'find' would highlight lies. */
const FIND = { pane: null };
const FIND_CAP = 2000;                 // bound the ranges

// Smart case: any capital in the query makes it case-sensitive.
function smartCase(q) { return q !== q.toLowerCase(); }

// Every start offset of literal needle q in hay. Non-overlapping, so "aa" in
// "aaa" is one match, same as a terminal search walks it.
function findOffsets(hay, q, cs) {
  if (!q) return [];
  const h = cs ? hay : hay.toLowerCase(), n = cs ? q : q.toLowerCase();
  const out = [];
  for (let i = h.indexOf(n); i !== -1; i = h.indexOf(n, i + n.length)) out.push(i);
  return out;
}

function clearFindPaint() {
  if (window.CSS && CSS.highlights) {
    CSS.highlights.delete('find'); CSS.highlights.delete('findcur');
  }
}

function toggleFind(p) {
  const rec = PANES.get(p.id); if (!rec) return;
  if (FIND.pane === p.id) return closeFind();
  if (FIND.pane) closeFind();
  FIND.pane = p.id;
  if (!rec.findbar) {
    // Built once and kept: a rebuild under the SSE stream would eat the query.
    const bar = el('div', 'findbar');
    const inp = el('input'); inp.type = 'search'; inp.placeholder = 'find in transcript…';
    const ct = el('span', 'fct');
    const prev = el('button', 'x', '↑'); prev.title = 'previous match (Shift+Enter)';
    const next = el('button', 'x', '↓'); next.title = 'next match (Enter)';
    const shut = el('button', 'x', '✕'); shut.title = 'close (Esc)';
    prev.onclick = () => findStep(p.id, -1);
    next.onclick = () => findStep(p.id, 1);
    shut.onclick = closeFind;
    inp.oninput = () => { rec.findQ = inp.value; rec.findCur = 0; applyFind(p.id); };
    inp.onkeydown = e => {
      if (e.key === 'Enter') { e.preventDefault(); findStep(p.id, e.shiftKey ? -1 : 1); }
      if (e.key === 'Escape') { e.preventDefault(); closeFind(); }
    };
    bar.append(inp, ct, prev, next, shut);
    rec.findbar = bar;
  }
  rec.root.insertBefore(rec.findbar, rec.log);
  rec.findbar.classList.remove('hide');
  rec.findbar.querySelector('input').focus();
  applyFind(p.id);
  render();                            // the ⌕ in the head lights up
}

function closeFind() {
  const rec = FIND.pane && PANES.get(FIND.pane);
  FIND.pane = null;
  clearFindPaint();
  if (rec && rec.findbar) rec.findbar.classList.add('hide');
  render();
}

function applyFind(id) {
  const rec = PANES.get(id); if (!rec || FIND.pane !== id) return;
  const q = rec.findQ || '';
  const ct = rec.findbar.querySelector('.fct');
  rec.findRanges = [];
  clearFindPaint();
  if (!q) { ct.textContent = ''; return; }
  const cs = smartCase(q);
  const walker = document.createTreeWalker(rec.log, NodeFilter.SHOW_TEXT);
  let n, capped = false;
  outer: while ((n = walker.nextNode())) {
    for (const i of findOffsets(n.data, q, cs)) {
      const r = document.createRange();
      r.setStart(n, i); r.setEnd(n, i + q.length);
      rec.findRanges.push(r);
      if (rec.findRanges.length >= FIND_CAP) { capped = true; break outer; }
    }
  }
  rec.findCur = Math.min(rec.findCur || 0, Math.max(0, rec.findRanges.length - 1));
  paintFind(rec, ct, capped);
}

function paintFind(rec, ct, capped) {
  const rs = rec.findRanges;
  ct.textContent = rs.length
    ? `${rec.findCur + 1}/${rs.length}${capped ? '+' : ''}` : 'no matches';
  // No Custom Highlight API (old engine): count and jump still work — the
  // search degrades, it does not vanish.
  if (!(window.CSS && CSS.highlights)) return;
  CSS.highlights.set('find', new Highlight(...rs));
  if (rs.length) CSS.highlights.set('findcur', new Highlight(rs[rec.findCur]));
  else CSS.highlights.delete('findcur');
}

function findStep(id, delta) {
  const rec = PANES.get(id);
  if (!rec || !rec.findRanges || !rec.findRanges.length) return;
  rec.findCur = (rec.findCur + delta + rec.findRanges.length) % rec.findRanges.length;
  paintFind(rec, rec.findbar.querySelector('.fct'));
  const r = rec.findRanges[rec.findCur];
  (r.startContainer.parentElement || rec.log)
    .scrollIntoView({ block: 'center' });   // scrolling up unpins
}

// A shell composer: one line, ↑/↓ history, and Ctrl-C on an empty input cancels
// the running command. No slash-completer: "/tmp" is a path, not a skill.
const TERMHIST = new Map();   // pane id -> {cmds, ix, draft}; survives rebuilds
function termComposer(p) {
  const c = el('div', 'composer term');
  const h = TERMHIST.get(p.id) ||
    { cmds: p.events.filter(e => e.kind === 'user')
                    .map(e => (e.data || {}).text || '')
                    // Multi-line commands stay out of ↑/↓ history.
                    .filter(t => t && !t.includes('\n')),
      ix: null, draft: '' };
  TERMHIST.set(p.id, h);
  c.appendChild(el('span', 'pr', '❯'));
  const inp = el('input');
  inp.type = 'text'; inp.autocomplete = 'off'; inp.spellcheck = false;
  inp.placeholder = `runs on ${p.agent.slice(5)} as you`;
  let sending = false;
  // A multi-line paste is held here, since <input> would join its lines with
  // spaces. Enter runs it as one command; Esc discards. Never run on paste.
  let block = null;
  const holdBlock = (text) => {
    block = text;
    const lines = text.split('\n');
    inp.value = `${lines[0]}   … +${lines.length - 1} more pasted lines — Enter runs all, Esc discards`;
    inp.readOnly = true;
  };
  const dropBlock = () => { block = null; inp.readOnly = false; inp.value = ''; };
  const send = async () => {
    if (sending) return;
    const t = block !== null ? block : inp.value.trim(); if (!t) return;
    sending = true;
    try {
      // Clear only once the server accepted it, so a failure leaves it for retry.
      await api('/api/session/send', { pane: p.id, text: t });
      if (!t.includes('\n') && h.cmds[h.cmds.length - 1] !== t) h.cmds.push(t);
      h.ix = null; h.draft = '';
      if (block !== null) dropBlock(); else inp.value = '';
    } catch (e) { toast(e.message, true); }
    finally { sending = false; }
  };
  inp.onpaste = e => {
    const raw = String((e.clipboardData || window.clipboardData).getData('text') || '');
    const text = raw.replace(/\r\n?/g, '\n').trim();
    if (!text.includes('\n')) return;            // one line: the default paste is right
    e.preventDefault();
    if (inp.value.trim() && block === null) {
      toast('clear the prompt line before pasting a multi-line command', true);
      return;
    }
    holdBlock(text);
  };
  const recall = v => {
    inp.value = v;
    requestAnimationFrame(() => inp.setSelectionRange(v.length, v.length));
  };
  inp.onkeydown = e => {
    if (e.key === 'Enter') { e.preventDefault(); send(); return; }
    if (block !== null) {
      // The held block is all-or-nothing: Enter above, Esc here, nothing else.
      if (e.key === 'Escape') dropBlock();
      e.preventDefault();
      return;
    }
    if (e.key === 'ArrowUp') {
      if (!h.cmds.length) return;
      e.preventDefault();
      if (h.ix === null) { h.draft = inp.value; h.ix = h.cmds.length; }
      h.ix = Math.max(0, h.ix - 1);
      recall(h.cmds[h.ix]);
      return;
    }
    if (e.key === 'ArrowDown') {
      if (h.ix === null) return;
      e.preventDefault();
      h.ix += 1;
      if (h.ix >= h.cmds.length) { h.ix = null; recall(h.draft); }
      else recall(h.cmds[h.ix]);
      return;
    }
    if (e.key === 'c' && e.ctrlKey && !inp.value &&
        !String(window.getSelection() || '')) {
      e.preventDefault();
      api('/api/session/cancel', { pane: p.id })
        .catch(err => toast(err.message, true));
    }
  };
  c.appendChild(inp);
  return c;
}

/* ── drafts and history for the chat box ─────────────────────────────────
 * An unsent draft survives a reload or a hub restart (localStorage, keyed by
 * pane id, pruned to live panes). History is derived from the transcript's
 * own user turns, so nothing extra is stored for it. */
const DRAFT_KEY = 'corral.drafts';
const DRAFT_MAX = 20000;                 // chars kept per draft
const CHAT_HIST_MAX = 50;
function draftsLoad() {
  try { return JSON.parse(localStorage.getItem(DRAFT_KEY) || '{}') || {}; }
  catch { return {}; }
}
/* The stored map after saving `text` for `id`: empty deletes, gone panes drop. */
function draftsWith(m, id, text, liveIds) {
  const live = new Set(liveIds), out = {};
  for (const [k, v] of Object.entries(m || {})) if (live.has(k) && k !== id) out[k] = v;
  const t = String(text || '');
  if (t.trim()) out[id] = t.slice(0, DRAFT_MAX);
  return out;
}
function draftSave(id, text) {
  try {
    localStorage.setItem(DRAFT_KEY,
      JSON.stringify(draftsWith(draftsLoad(), id, text, [...S.panes.keys()])));
  } catch { /* storage full or off: the draft just isn't kept */ }
}
/* What you typed into this pane before, oldest first: only your own turns
 * (not peers, rigs, challenges or panels), consecutive repeats collapsed. */
function chatHistory(events) {
  const out = [];
  for (const e of events || []) {
    if (e.kind !== 'user') continue;
    const d = e.data || {};
    if (WAIT_SKIP_VIAS.includes(d.via)) continue;
    const t = String(d.text || '').trim();
    if (t && out[out.length - 1] !== t) out.push(t);
  }
  return out.slice(-CHAT_HIST_MAX);
}

/* ── Dictate (dictate.py) ────────────────────────────────────────────────
 * The composer's 🎙 starts the dictation tool of the device you are at; that
 * tool types into the composer, which keeps focus throughout. At the hub's
 * own machine the hub runs it (VoiceInk via Shortcuts, or voxtype). Another
 * Mac or Linux box is started by URL on that box; a phone or tablet gets the
 * composer focused, so the keyboard's own mic is one tap away. */
let DICTATE = null;                     // GET /api/dictate, fetched once
function dictatePlatform() {
  const ua = navigator.userAgent || '';
  const touchMac = /Macintosh/.test(ua) && navigator.maxTouchPoints > 1;   // iPadOS
  if (/iPhone|iPad|iPod|Android/.test(ua) || touchMac) return 'touch';
  if (/Macintosh|Mac OS X/.test(ua)) return 'mac';
  if (/Linux|X11|CrOS/.test(ua)) return 'linux';
  return 'other';
}
function dictateButton(ta) {
  const b = el('button', 'dictate', '🎙');
  b.type = 'button';
  b.title = 'Dictate into this message — click again to stop';
  b.setAttribute('aria-label', 'Dictate into this message');
  // Keep focus in the composer: the dictation tool types into whatever has it.
  b.onmousedown = e => e.preventDefault();
  b.onclick = async () => {
    ta.focus();
    const plat = dictatePlatform();
    if (plat === 'touch') { toast('Tap the mic on your keyboard to dictate'); return; }
    try {
      if (!DICTATE) DICTATE = await api('/api/dictate');
    } catch (e) { toast(e.message, true); return; }
    if (DICTATE.local) {
      try {
        await api('/api/dictate', {});
        b.classList.toggle('on');
      } catch (e) { toast(e.message, true); }
      ta.focus();
      return;
    }
    if (plat === 'mac') {
      location.href = 'shortcuts://run-shortcut?name=' + encodeURIComponent(DICTATE.macShortcut);
    } else if (plat === 'linux') {
      location.href = DICTATE.linuxScheme + '://toggle';
    } else {
      toast('No dictation tool known for this device', true); return;
    }
    b.classList.toggle('on');
    setTimeout(() => ta.focus(), 300);
  };
  return b;
}

// Built once per pane. Never rebuilt while you are typing in it — a
// composer rebuilt under an agent's event stream eats the draft mid-word.
function composer(p, kind) {
  if (kind === 'live' && isTerm(p)) return termComposer(p);
  const c = el('div', 'composer');
  if (kind === 'detached') {
    const note = el('div', 'sys', 'Saved. The agent is not running — send a message or resume to pick it up.');
    note.style.flex = '1'; note.style.textAlign = 'left';
    const b = el('button', 'send', 'Resume');
    b.onclick = async () => {
      b.textContent = 'resuming…'; b.disabled = true;
      try { await api('/api/session/resume', { pane: p.id }); await refresh(); }
      catch (e) { toast(e.message, true); b.textContent = 'Resume'; b.disabled = false; }
    };
    c.append(note, b);
    return c;
  }
  const ta = el('textarea'); ta.placeholder = 'Message…  (/ for skills, ↑ for history)'; ta.rows = 1;
  ta.value = draftsLoad()[p.id] || '';
  // Pasted or dropped images, uploaded at once and sent with the next message.
  const shots = [];
  const att = el('div', 'attachrow hide');
  const paintShots = () => {
    att.replaceChildren(...shots.map((sh, i) => {
      const chip = el('span', 'shot');
      const img = el('img'); img.src = sh.url; img.alt = 'pasted image';
      const x = el('button', 'shotx', '✕'); x.type = 'button'; x.title = 'remove this image';
      x.onclick = () => { URL.revokeObjectURL(sh.url); shots.splice(i, 1); paintShots(); ta.focus(); };
      chip.append(img, x);
      return chip;
    }));
    att.classList.toggle('hide', !shots.length);
  };
  const addShots = async files => {
    for (const f of files) {
      const why = shotRefusal(S.panes.get(p.id) || p, f, shots.length);
      if (why) { toast(why, true); continue; }
      try {
        const r = await fetch('/api/session/image?pane=' + encodeURIComponent(p.id),
                              { method: 'POST', headers: { 'Content-Type': f.type }, body: f });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || `${r.status} ${r.statusText}`);
        shots.push({ sha: d.sha, url: URL.createObjectURL(f) });
        paintShots();
      } catch (e) { toast('image not attached: ' + e.message, true); }
    }
  };
  ta.addEventListener('paste', e => {
    const items = [...((e.clipboardData && e.clipboardData.items) || [])];
    const files = items.filter(i => i.kind === 'file' && /^image\//.test(i.type))
                       .map(i => i.getAsFile()).filter(Boolean);
    if (!files.length) return;
    // Text on the clipboard too (copied from a page): let the text paste go in.
    if (!items.some(i => i.type === 'text/plain')) e.preventDefault();
    addShots(files);
  });
  ta.addEventListener('dragover', e => {
    if ([...(e.dataTransfer && e.dataTransfer.items || [])].some(i => i.kind === 'file')) e.preventDefault();
  });
  ta.addEventListener('drop', e => {
    const files = [...((e.dataTransfer && e.dataTransfer.files) || [])].filter(f => /^image\//.test(f.type));
    if (!files.length) return;
    e.preventDefault();
    addShots(files);
  });
  // ↑/↓ walk: ix indexes the history, null when not walking; `held` is the
  // draft that was there when the walk began.
  const walk = { list: [], ix: null, held: '' };
  // Clear only after the server accepts, so a failed send keeps the text.
  // `sending` also ignores a rapid double Enter.
  let sending = false;
  const send = async () => {
    if (sending) return;
    const t = ta.value.trim(); if (!t && !shots.length) return;
    // Fresh state: the composer outlives the snapshot it was built from.
    if (isLoginCommand(S.panes.get(p.id) || p, t)) {   // a sign-in, not a message
      ta.value = '';
      await startLogin('composer', p.id);
      return;
    }
    hide();
    sending = true;
    try {
      await api('/api/session/send', shots.length
        ? { pane: p.id, text: t, images: shots.map(sh => sh.sha) } : { pane: p.id, text: t });
      ta.value = ''; ta.style.height = 'auto';
      walk.ix = null; draftSave(p.id, '');
      for (const sh of shots) URL.revokeObjectURL(sh.url);
      shots.length = 0; paintShots();
    } catch (e) {
      toast(e.message, true);
    } finally {
      sending = false;
    }
  };

  // Slash-command completion from the commands the agent advertises over ACP.
  // `@` completes a file path from the pane's folder (file_mention.py); the
  // path goes in as text, which every agent reads.
  const ac = el('div', 'ac hide');
  let hits = [], sel = 0, mode = 'slash', at = null, askSeq = 0;
  const hide = () => { ac.className = 'ac hide'; hits = []; at = null; };
  const paint = () => {
    ac.replaceChildren();
    hits.forEach((cmd, i) => {
      const row = el('div', 'acrow' + (i === sel ? ' on' : ''));
      row.appendChild(el('span', 'acn', (mode === 'file' ? '@' : '/') + cmd.name));
      if (cmd.description) row.appendChild(el('span', 'acd', cmd.description));
      row.onmousedown = e => { e.preventDefault(); accept(i); };
      ac.appendChild(row);
    });
    ac.className = 'ac';
  };
  const accept = i => {
    const cmd = hits[i]; if (!cmd) return;
    if (mode === 'file' && at) {
      // Read the word at the caret now: typing may have gone on since the ask.
      const r = mentionInsert(ta.value, mentionAt(ta.value, ta.selectionStart) || at, cmd.name);
      ta.value = r.value;
      hide(); ta.focus();
      ta.setSelectionRange(r.caret, r.caret);
      draftSave(p.id, ta.value);
      return;
    }
    ta.value = '/' + cmd.name + ' ';
    hide(); ta.focus();
  };
  const askFiles = async m => {
    const mine = ++askSeq;
    try {
      const r = await api('/api/session/files?pane=' + encodeURIComponent(p.id) + '&q=' + encodeURIComponent(m.q));
      if (mine !== askSeq) return;                 // a newer keystroke asked since
      mode = 'file'; at = m;
      hits = (r.files || []).slice(0, 8).map(f => ({ name: f }));
      sel = 0;
      hits.length ? paint() : hide();
    } catch { if (mine === askSeq) hide(); }
  };
  const refit = () => { ta.style.height = 'auto';
                        ta.style.height = Math.min(ta.scrollHeight, 130) + 'px'; };
  if (ta.value) requestAnimationFrame(refit);      // a restored draft
  ta.oninput = () => {
    refit();
    walk.ix = null;
    draftSave(p.id, ta.value);
    // Only while typing the NAME. Once there is a space the argument is being
    // written and a popup over it is in the way.
    const fm = !isTerm(p) ? mentionAt(ta.value, ta.selectionStart) : null;
    if (fm) return askFiles(fm);
    askSeq++;                                     // a pending file ask is now stale
    const m = /^\/([\w-]*)$/.exec(ta.value);
    if (!m) return hide();
    mode = 'slash';
    const q = m[1].toLowerCase();
    const all = (S.panes.get(p.id) || {}).commands || [];
    hits = all.filter(x => x.name.toLowerCase().includes(q))
              .sort((a, b) => (a.name.toLowerCase().startsWith(q) ? 0 : 1) -
                              (b.name.toLowerCase().startsWith(q) ? 0 : 1))
              .slice(0, 8);
    sel = 0;
    hits.length ? paint() : hide();
  };
  ta.onkeydown = e => {
    if (hits.length) {
      if (e.key === 'ArrowDown') { e.preventDefault(); sel = (sel + 1) % hits.length; return paint(); }
      if (e.key === 'ArrowUp') { e.preventDefault(); sel = (sel + hits.length - 1) % hits.length; return paint(); }
      if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) { e.preventDefault(); return accept(sel); }
      if (e.key === 'Escape') { e.preventDefault(); return hide(); }
    }
    // History: ↑ from an empty box (or mid-walk) recalls what you sent before;
    // ↓ walks forward and finally restores the draft. A multi-line recall is
    // still editable: once you type, the walk ends and arrows move the caret.
    if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && !e.shiftKey &&
        !e.metaKey && !e.ctrlKey && !e.altKey &&
        (walk.ix !== null || (ta.value === '' && e.key === 'ArrowUp'))) {
      if (walk.ix === null) {
        walk.list = chatHistory((S.panes.get(p.id) || p).events);
        if (!walk.list.length) return;
        walk.held = ta.value; walk.ix = walk.list.length;
      }
      e.preventDefault();
      walk.ix += e.key === 'ArrowUp' ? -1 : 1;
      if (walk.ix < 0) walk.ix = 0;
      if (walk.ix >= walk.list.length) { ta.value = walk.held; walk.ix = null; }
      else ta.value = walk.list[walk.ix];
      refit();
      ta.setSelectionRange(ta.value.length, ta.value.length);
      return;
    }
    // Native dialog keys, on an empty composer only: with exactly one permission
    // pending, 1..9 answers by number and Esc refuses; otherwise Esc on a busy
    // pane interrupts. Ignores repeats and chords; reads fresh state from S.panes.
    if (ta.value === '' && !e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const cur = S.panes.get(p.id) || p;
      const d = (cur.pending || []).length === 1 ? pendingPerm(cur) : null;
      const answer = o => {
        api('/api/session/permission',
            { pane: p.id, requestId: d.requestId, optionId: o.optionId,
              digest: d.digest, card: d.card, via: 'wall' })
          .catch(err => toast(err.message, true));
      };
      if (d && /^[1-9]$/.test(e.key)) {
        const o = permOptions(d)[+e.key - 1];
        if (o) { e.preventDefault(); return answer(o); }
      }
      if (e.key === 'Escape') {
        if (d) {
          const rej = permOptions(d).find(o => String(o.kind || '').startsWith('reject'));
          if (rej) { e.preventDefault(); return answer(rej); }
        }
        if (cur.state === 'busy') {
          e.preventDefault();
          return api('/api/session/cancel', { pane: p.id })
            .catch(err => toast(err.message, true));
        }
      }
    }
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      // Broadcast to every pane that can take a prompt; explicit chord only.
      e.preventDefault();
      const t = ta.value.trim(); if (!t || sending) return;
      const ids = composablePanes().map(x => x.id);
      if (!ids.includes(p.id)) ids.unshift(p.id);
      if (ids.length < 2) return toast('only this pane can take a prompt right now — open another lane to fan out', true);
      sending = true;
      api('/api/session/send', { panes: ids, text: t })
        .then(r => {
          const bad = Object.entries(r.results || {}).filter(([, err]) => err);
          if (r.sent) { ta.value = ''; ta.style.height = 'auto'; }
          toast(bad.length
            ? `sent to ${r.sent} of ${ids.length} — ` + bad.map(([id, err]) =>
                `${(S.panes.get(id) || {}).title || id}: ${err}`).join('; ')
            : `sent to ${r.sent} panes`, !!bad.length);
        })
        .catch(err => toast(err.message, true))
        .finally(() => { sending = false; });
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
  };
  ta.onblur = hide;
  const b = el('button', 'send', 'Send'); b.onclick = send;
  // The Stop button. Esc on an empty composer was the only way to interrupt a
  // turn: invisible, and impossible on a phone. Shown only while the pane is
  // working (CSS keys off the pane's `working` class, because the composer is
  // built once and outlives every state change). First press is the polite
  // one, session/cancel, which also drops whatever was queued behind the turn.
  // An agent that ignores it for STOP_FORCE_MS gets a second offer: force stop
  // = pause, which ends the process and keeps the conversation to resume.
  function stopButton(p) {
    const STOP_FORCE_MS = 6000;
    const b = el('button', 'stop', '■ Stop');
    b.type = 'button';
    b.title = 'stop the running turn and anything queued behind it (Esc)';
    let forceAt = 0, timer = null;
    const reset = () => {
      forceAt = 0; clearTimeout(timer); timer = null;
      b.textContent = '■ Stop'; b.classList.remove('force'); b.disabled = false;
    };
    b.onclick = async () => {
      const cur = S.panes.get(p.id) || p;
      if (forceAt && Date.now() >= forceAt) {
        b.disabled = true; b.textContent = 'stopping…';
        try { await api('/api/session/pause', { pane: p.id }); await refresh(); }
        catch (e) { toast(e.message, true); }
        return reset();
      }
      b.disabled = true; b.textContent = 'stopping…';
      try { await api('/api/session/cancel', { pane: p.id }); }
      catch (e) { toast(e.message, true); return reset(); }
      b.disabled = false;
      forceAt = Date.now() + STOP_FORCE_MS;
      clearTimeout(timer);
      timer = setTimeout(() => {
        const now = S.panes.get(p.id) || cur;
        if (now.state === 'busy' || now.state === 'uncertain') {
          b.textContent = '■ Force stop'; b.classList.add('force');
          b.title = 'the agent ignored the interrupt — end its process; the '
                  + 'conversation stays and resumes when you type';
        } else reset();
      }, STOP_FORCE_MS);
    };
    b._reset = reset;
    return b;
  }
  c.append(att, ac, ta, dictateButton(ta), b, stopButton(p));
  return c;
}

// Formats an age in seconds as s/m/h.
function fmtAge(s) {
  s = Math.max(0, Math.round(s || 0));
  if (s < 90) return `${s}s`;
  if (s < 5400) return `${Math.round(s / 60)}m`;
  return `${Math.round(s / 3600)}h`;
}

/* ── the display projection ──────────────────────────────────────────────
 * Mirrors corral_core/sessions.py display_state(): the browser reduces events
 * locally, so a server-computed value would lag. Both sides are pinned to
 * corral_core/display_cases.json by tests. */
const IDLE_DISPLAY_S = 1800;
// How often to re-check whether any pane has aged into `idle`; renders only on change.
const DISPLAY_TICK_MS = 60000;

/* Seconds since this pane last emitted, on this browser's own clock (hub idleS at
 * snapshot plus local elapsed), so hub/browser clock skew cannot age panes early. */
function paneAge(p, nowMs) {
  const base = p.idleS || 0;
  if (!p._idleAt) return base;
  return base + Math.max(0, (nowMs - p._idleAt) / 1000);
}

function displayState(p, nowMs) {
  const now = nowMs === undefined ? Date.now() : nowMs;
  const state = p.state || 'starting';
  const pending = ((p.pending || []).length) > 0;
  const held = !!p.gateHold;
  // An agent's open ask_human question: needs-you whatever else is true,
  // including a pane paused by a hub restart (the question is still open).
  const asked = !!p.question;
  if (pending || held || asked || state === 'needs-you') return 'needs-you';
  if (state === 'dead') return 'dead';
  if (state === 'starting' || state === 'busy' || state === 'uncertain') return 'working';
  // A detached pane never becomes ready on its own; a human must resume it.
  if (state === 'detached') return 'paused';
  // A turn another pane's agent or a rig started is not the human's turn.
  if (state === 'ready' && AGENT_ORIGIN_VIAS.includes(p.turnVia)) return 'idle';
  if (state === 'ready') return paneAge(p, now) < IDLE_DISPLAY_S ? 'your-turn' : 'idle';
  return 'idle';                       // anything unrecognised
}

const DISPLAY_LABEL = {
  'needs-you': 'needs you', 'working': 'working',
  'your-turn': 'your turn', 'idle': 'idle', 'paused': 'paused', 'dead': 'dead',
};

/* Turn origins that are not the human's (mirrors the core's AGENT_ORIGIN_VIAS);
 * a `ready` pane whose last turn came this way is `idle`. */
const AGENT_ORIGIN_VIAS = ['peer', 'rig', 'challenge'];
const ASK_PREVIEW_CHARS = 80;           // the roster line; the banner shows it all

/* ask_human: the agent's open question as the pane's banner, labelled as the
 * agent's words. textContent only. null when none is open. */
function questionBanner(p) {
  const q = p.question;
  if (!q || !q.text) return null;
  // `source: hop-limit` is the HUB's own words (a loop stopped at the
  // pane-to-pane message limit), never the agent's -- labelled as such.
  const hub = q.source === 'hop-limit';
  const b = el('div', 'qbanner' + (hub ? ' hub' : ''));
  const who = p.seat ? '@' + p.seat : 'the agent';
  b.appendChild(el('div', 'qwho', hub
    ? 'Corral paused this loop — send any message to let it continue'
    : `${who} asks you — answer by sending a message`));
  b.appendChild(el('div', 'qtext', q.text));
  // Shown instead of the above while the transcript's own copy is on screen
  // (questionInView), so the question is never drawn twice in one view.
  const j = el('button', 'qjump', hub ? 'Corral paused this loop ↓' : 'Question awaiting your reply ↓');
  j.type = 'button';
  j.title = 'it is in the transcript below; click to show it';
  b.appendChild(j);
  b.title = hub
    ? 'Raised by Corral, not by the agent: a message between panes was refused '
      + 'at the limit. It stays until you send this pane a message.'
    : 'Raised by this pane\'s agent with ask_human. It stays until you '
      + 'send this pane a message, or the pane closes or stops.';
  return b;
}

/* The open question's own bubble in the transcript, watched: while at least
 * half of it (or half the log, for a tall one) is on screen, the banner above
 * shrinks to a one-line jump, so the question is not drawn twice in one view;
 * scrolled away, the full banner is back. Re-found every update (the log is
 * rebuilt), observed only when it changed. */
function questionInView(rec, p) {
  const q = p.question;
  const bubble = q && q.text && rec.log && rec.ask
    ? [...rec.log.querySelectorAll('.msg.question')].filter(b => b.dataset.qat === String(q.at || '')).pop() || null
    : null;
  const jump = rec.ask && rec.ask.querySelector('.qjump');
  if (jump) jump.onclick = () => rec.qBubble && rec.qBubble.scrollIntoView({ block: 'center', behavior: 'smooth' });
  if (bubble === rec.qBubble) return;
  if (rec.qObs && rec.qBubble) rec.qObs.unobserve(rec.qBubble);
  rec.qBubble = bubble;
  if (rec.ask) rec.ask.classList.remove('inview');
  if (!bubble || typeof IntersectionObserver === 'undefined') return;
  rec.qObs = rec.qObs || new IntersectionObserver(es => {
    for (const e of es) {
      if (e.target !== rec.qBubble) continue;
      rec.ask.classList.toggle('inview', questionShown(e));
    }
  }, { root: rec.log, threshold: [0, 0.25, 0.5, 0.75, 1] });
  rec.qObs.observe(bubble);
}
/* Pure (selftest): enough of the bubble is visible to count as seen. */
function questionShown(e) {
  if (!e.isIntersecting || !e.rootBounds) return false;
  const need = Math.min(e.boundingClientRect.height, e.rootBounds.height) * 0.5;
  return e.intersectionRect.height >= need;
}

/* The roster's one-line preview of the same question. */
/* What a working pane is doing right now, from its own events: the plan's
 * in-progress step or the latest tool title, whichever came last in this
 * turn. Code-derived, never the model's summary. '' when idle or unknown.
 * Bounded: looks back at most NOW_SCAN events. Pure (Node selftest). */
const NOW_SCAN = 400, NOW_CHARS = 90;
function nowLine(p) {
  if (!['busy', 'uncertain', 'needs-you', 'starting'].includes(p.state)) return '';
  const evs = p.events || [];
  // The newest tool event may be a title-less tool_call_update: then the
  // answer is that call's own earlier title, and anything between is older.
  let wantId = null;
  for (let i = evs.length - 1, n = 0; i >= 0 && n < NOW_SCAN; i--, n++) {
    const e = evs[i], d = e.data || {};
    if (e.kind === 'user' || e.kind === 'peer' || e.kind === 'cleared' ||
        e.kind === 'turn_end') break;                  // the turn began here
    let text = '';
    if (e.kind === 'tool') {
      if (wantId) { if (d.id !== wantId || !d.title) continue; text = d.title; }
      else if (d.title) text = d.title;
      else if (d.id) { wantId = d.id; continue; }
    } else if (e.kind === 'plan' && !wantId) {
      const es = d.entries || [];
      const step = es.find(x => x && x.status === 'in_progress') ||
                   es.find(x => x && x.status === 'pending');
      text = step ? String(step.content || '') : '';
    }
    const flat = String(text).replace(/\s+/g, ' ').trim();
    if (flat) return flat.length > NOW_CHARS ? flat.slice(0, NOW_CHARS - 1) + '…' : flat;
  }
  return '';
}

function askLine(p) {
  const q = p.question;
  if (!q || !q.text) return null;
  const flat = String(q.text).replace(/\s+/g, ' ').trim();
  const short = flat.length > ASK_PREVIEW_CHARS
    ? flat.slice(0, ASK_PREVIEW_CHARS - 1) + '…' : flat;
  const line = el('div', 'ask', (q.source === 'hop-limit' ? 'paused: ' : 'asks: ') + short);
  line.title = q.text;
  return line;
}

/* The projection of every pane as one string, so the tick can tell "nothing
 * changed" from "a pane aged into idle" without touching the DOM. */
let displaySig = '';
function displaySignature(panes, nowMs) {
  return panes.map(p => p.id + ':' + displayState(p, nowMs)).join('|');
}

function displayTick() {
  const panes = [...S.panes.values()];
  if (displaySignature(panes) !== displaySig) render();
}

/* Renders coalesce to one per animation frame. A streamed answer arrives as
 * many events a second across several panes; painting the wall once per event
 * was what froze it. Hidden tabs get no frames, so a slow timer stands in and
 * keeps the title's counts current. */
const HIDDEN_RENDER_MS = 1000;
let renderQueued = false;
/* ?perf in the address: time every render and print a summary to the console
 * every PERF_REPORT_MS (docs/PERF-REVIEW-2026-10-04.md item 5: measure frame
 * cost before changing how the roster or a log is rebuilt). Bounded: the
 * samples array is cleared at each report. Also readable as window.corralPerf. */
const PERF = new URLSearchParams(location.search).has('perf');
const PERF_REPORT_MS = 5000;
const perfStat = { samples: [], over16: 0, frames: 0, worst: 0 };
if (PERF) {
  window.corralPerf = perfStat;
  setInterval(() => {
    const xs = perfStat.samples.sort((a, b) => a - b);
    if (!xs.length) return;
    const pct = q => xs[Math.min(xs.length - 1, Math.floor(xs.length * q))].toFixed(1);
    console.log(`[corral perf] renders ${xs.length} in ${PERF_REPORT_MS / 1000}s · ` +
                `p50 ${pct(0.5)} ms · p95 ${pct(0.95)} ms · max ${xs[xs.length - 1].toFixed(1)} ms · ` +
                `over 16 ms: ${perfStat.over16} (all time) · panes ${S.panes.size}`);
    perfStat.samples = [];
  }, PERF_REPORT_MS);
}
function timedRender() {
  const t = performance.now();
  render();
  const ms = performance.now() - t;
  perfStat.frames++;
  perfStat.worst = Math.max(perfStat.worst, ms);
  if (ms > 16) perfStat.over16++;
  if (perfStat.samples.length < 10000) perfStat.samples.push(ms);
}
function scheduleRender() {
  if (renderQueued) return;
  renderQueued = true;
  const run = () => { renderQueued = false; if (PERF) timedRender(); else render(); };
  if (document.visibilityState === 'hidden') setTimeout(run, HIDDEN_RENDER_MS);
  else requestAnimationFrame(run);
}

/* The tab title: needs-you count, else your-turn count, else plain. */
function setTitle(panes) {
  let need = 0, turn = 0;
  for (const p of panes) {
    const d = displayState(p);
    // A due "Review at the end" review is the approval, so it needs you.
    if (d === 'needs-you' || (p.worktree && p.worktree.reviewAtEnd && wtReviewDue(p))) need++;
    else if (d === 'your-turn') turn++;
  }
  document.title = need ? `${need} need you · Corral`
                 : turn ? `${turn} your turn · Corral`
                 : 'Corral';
  setBadge(need > 0);
}
/* The tab's icon carries a red dot while something needs you: a pinned or
 * crowded tab hides its title. Built once from icon.svg's own text; until it
 * loads (or if it cannot) the plain icon stays. */
const ICON = { dot: null, on: null, loading: false };
async function setBadge(on) {
  if (ICON.on === on) return;
  ICON.on = on;
  const link = document.querySelector('link[rel="icon"]');
  if (!link) return;
  if (on && !ICON.dot) {
    if (ICON.loading) return;
    ICON.loading = true;
    try {
      const r = await fetch('/static/icon.svg');
      const svg = await r.text();
      ICON.dot = 'data:image/svg+xml,' + encodeURIComponent(svg.replace('</svg>',
        '<circle cx="78" cy="22" r="20" fill="#e5484d" stroke="#1d1a16" stroke-width="5"/></svg>'));
    } catch { ICON.loading = false; ICON.on = null; return; }
    ICON.loading = false;
  }
  link.href = ICON.on && ICON.dot ? ICON.dot : '/static/icon.svg';
}

function render() {
  const panes = [...S.panes.values()];
  setTitle(panes);
  displaySig = displaySignature(panes);
  markSeen();                  // whatever this render shows, a human can see
  rigRefreshHints();           // an open Rigs dialog tracks seats and states

  // roster
  const r = $('#roster');
  // Hold the roster still while the rename box is open, so the name isn't eaten.
  if (!(S.renaming && r.querySelector('.ren'))) {
  r.innerHTML = '';
  // Pinned panes and the focused pane always show; the rest roll up under
  // "Other", open by default.
  const paneRow = p => {
    const disp = displayState(p);
    // Both classes: `rit needs-you` is what the eye reads, and the raw state
    // class stays so every rule style.css already had keeps working.
    const it = el('div', 'rit d-' + disp + ' ' + p.state +
                        (p.minimized ? ' min' : '') +
                        (S.focus === p.id ? ' on' : ''));
    // The folded rail shows a lettered tile; the open rail hides it.
    it.appendChild(el('span', 'ini', [...(p.title || p.label || '?').trim()][0] || '?'));
    it.appendChild(el('span', 'dot'));
    const t = el('div', 'txt');

    if (S.renaming === p.id) {
      const inp = el('input', 'ren'); inp.value = p.title || p.label;
      inp.onkeydown = async e => {
        if (e.key === 'Escape') { S.renaming = null; render(); }
        if (e.key === 'Enter') {
          const v = inp.value.trim(); S.renaming = null;
          if (v) { try { await api('/api/session/rename', { pane: p.id, title: v }); }
                   catch (err) { toast(err.message, true); } }
          await refresh();
        }
      };
      inp.onblur = () => { S.renaming = null; render(); };
      t.appendChild(inp);
      it.appendChild(t);
      requestAnimationFrame(() => { inp.focus(); inp.select(); });
      return it;
    }

    t.appendChild(el('div', 't', p.title || p.label));
    // Time since the pane last emitted separates "working" from "wedged".
    const quietFor = (p.state === 'busy' || p.state === 'uncertain') && p.idleS >= 30
      ? fmtAge(p.idleS) : '';
    // Second line: what it is doing now (agent-authored text, set as text).
    const doing = nowLine(p);
    // Tag the agent for every lane but the default, so a directory name is never
    // mistaken for an agent badge.
    const agentTag = p.agent !== 'claude' ? p.label + ' · ' : '';
    // One line on the rail: state, agent and folder are the row's tooltip
    // (the pane header shows them too), and the raw state is in it.
    const sub = (DISPLAY_LABEL[disp] || disp) +
      (quietFor ? ` · quiet ${quietFor}` : '') + ' · ' + agentTag + paneDir(p);
    it.title = `${p.title || p.label}\n${sub}\nstate: ${p.state}`;
    const ask = askLine(p);            // ask_human: the question, on the row
    if (ask) t.appendChild(ask);
    else if (doing) {
      const nl = el('div', 'now', doing); nl.title = doing;
      t.appendChild(nl);
    }
    it.appendChild(t);
    // A turn gone quiet earns room on the line; context always does (managing
    // it is the operator's job, so it is never hidden), warn-coloured when full.
    // `uncertain` (the hub thinks it may be wedged) says so in words: it still
    // reads "working" by state, so without the tag it looked healthy.
    if (p.state === 'uncertain') {
      const f = el('span', 'flag quiet', quietFor ? `quiet ${quietFor}` : 'quiet');
      f.title = 'mid-turn and silent: it may be stuck' + (quietFor ? ` (no output for ${quietFor})` : '');
      it.appendChild(f);
    } else if (quietFor) {
      const f = el('span', 'flag', quietFor); f.title = `no output for ${quietFor}`;
      it.appendChild(f);
    }
    const ctx = ctxPct(p);
    {
      const f = el('span', 'flag ctxf' + (ctx === null ? ' unk' : ctx >= CTX_WARN_PCT ? ' warn' : ''),
                   ctx === null ? '–%' : `${ctx}%`);
      f.title = ctx === null ? 'this lane has not reported its context use'
                             : `${ctx}% of the context window used`;
      it.appendChild(f);
    }

    // A minimized pane blocked on a permission still shows its count.
    if (p.pending.length) it.appendChild(el('span', 'badge', String(p.pending.length)));

    if (p.pinned) {
      const pm = el('span', 'pinmark', '★'); pm.title = 'pinned';
      it.appendChild(pm);
    }
    // One hover button, and the right-click, open the pane's menu: every
    // action the row used to carry lives there, beside the header's.
    const more = el('button', 'more', '⋯');
    more.type = 'button'; more.title = 'more — rename, pin, pause, resume…';
    more.onclick = e => { e.stopPropagation(); openPaneMenu(p, e.currentTarget); };
    it.appendChild(more);
    it.oncontextmenu = e => {
      e.preventDefault(); openPaneMenu(p, { x: e.clientX, y: e.clientY });
    };

    // Drag to reorder.
    it.draggable = true;
    it.dataset.pid = p.id;
    it.ondragstart = e => { S.drag = p.id; it.classList.add('dragging');
                            e.dataTransfer.effectAllowed = 'move'; };
    it.ondragend = () => { it.classList.remove('dragging'); S.drag = null; };
    it.ondragover = e => { e.preventDefault(); it.classList.add('over'); };
    it.ondragleave = () => it.classList.remove('over');
    it.ondrop = async e => {
      e.preventDefault(); it.classList.remove('over');
      if (!S.drag || S.drag === p.id) return;
      const ids = [...S.panes.keys()];
      ids.splice(ids.indexOf(S.drag), 1);
      ids.splice(ids.indexOf(p.id), 0, S.drag);
      try { await api('/api/session/order', { ids }); await refresh(); }
      catch (err) { toast(err.message, true); }
    };

    it.onclick = () => {
      if (p.minimized) return setMin(p, false);
      focusPane(p.id);
    };
    it.ondblclick = e => { e.stopPropagation(); S.renaming = p.id; render(); };
    return it;
  };

  // With nothing pinned the list is flat: a group header over every row says nothing.
  if (!panes.some(p => p.pinned)) {
    for (const p of panes) r.appendChild(paneRow(p));
  } else {
    const pinned = panes.filter(p => p.pinned || S.focus === p.id);
    const others = panes.filter(p => !p.pinned && S.focus !== p.id);
    for (const p of pinned) r.appendChild(paneRow(p));
    if (others.length) {
      // "Other", not "Recent": the roster already has a "Recent" group.
      const lab = el('div', 'lab clicky',
                     `Other · ${others.length} ${S.hideOther ? '▸' : '▾'}`);
      lab.onclick = () => { S.hideOther = !S.hideOther; render(); };
      r.appendChild(lab);
      if (!S.hideOther) for (const p of others) r.appendChild(paneRow(p));
    }
  }
  if (!panes.length) r.appendChild(el('div', 'calm', 'None yet.'));
  // Say what the restore cap left off the roster.
  if (S.notRestored) {
    const n = el('div', 'calm',
      `${S.notRestored} saved conversation${S.notRestored > 1 ? 's' : ''} not ` +
      `restored — ${12} is the cap. Their transcripts are still on disk.`);
    n.title = 'Close or archive a pane and restart to bring one back.';
    r.appendChild(n);
  }

  // Archive: closed conversations, reopenable. Collapsed by default.
  const arc = S.archived || [];
  if (arc.length) {
    const lab = el('div', 'lab clicky',
                   `Archive · ${arc.length} ${S.showArc ? '▾' : '▸'}`);
    lab.onclick = () => { S.showArc = !S.showArc; render(); };
    r.appendChild(lab);
    if (S.showArc) {
      for (const a of arc.slice(0, 25)) {
        const it = el('div', 'rit arc');
        it.appendChild(el('span', 'dot'));
        const t = el('div', 'txt');
        t.appendChild(el('div', 't', a.title));
        t.appendChild(el('div', 's', `${a.agent} · ${a.cwd.split('/').pop()}`));
        it.appendChild(t);
        it.title = 'reopen this conversation';
        it.onclick = async () => {
          try { await api('/api/session/reopen', { pane: a.id }); await refresh(); }
          catch (e) { toast(e.message, true); }
        };
        r.appendChild(it);
      }
    }
  }

  // Panel runs (panel.py): running ones, and done ones until acknowledged.
  // Click focuses the synthesis pane (its transcript is the readable packet),
  // else the first arm; ✓ acknowledges.
  const panels = (S.panels || []).filter(p => p.status === 'running' || p.needs_ack || p.status === 'failed');
  if (panels.length) {
    r.appendChild(el('div', 'lab', `Panels · ${panels.length}`));
    for (const p of panels) {
      const need = p.needs_ack || p.status === 'failed';
      const it = el('div', 'rit arc' + (need ? ' needs-you' : '') + (p.status === 'failed' ? ' dead' : ''));
      it.appendChild(el('span', 'dot'));
      const t = el('div', 'txt');
      t.appendChild(el('div', 't', p.topic || p.id));
      const arms = (p.arms || []).map(a => {
        const rs = Object.keys(a.rounds || {}).sort();
        const last = rs.length ? a.rounds[rs[rs.length - 1]] : null;
        return a.lane + (last ? ':' + (last.verdict || last.status) : '');
      }).join(' · ');
      const line = p.status === 'running'
        ? `round ${p.round + 1} running · ${arms}`
        : p.status === 'failed' ? `failed: ${p.error || ''}` : `done r${p.round} · ${arms}`;
      t.appendChild(el('div', 's', line));
      it.appendChild(t);
      it.title = `${p.topic}\n${p.id} · ${p.status}` + (p.packet_path ? `\npacket: ${p.packet_path}` : '');
      it.onclick = () => {
        const target = (p.synth && p.synth.pane && S.panes.has(p.synth.pane)) ? p.synth.pane
          : ((p.arms || []).map(a => a.pane).find(id => id && S.panes.has(id)));
        if (target) focusPane(target);
      };
      const acts = el('div', 'acts');
      if (need) {
        const ok = el('button', 'a', '✓'); ok.title = 'acknowledge: the packet is read';
        ok.onclick = async e => {
          e.stopPropagation();
          try { await api('/api/session/panels/ack', { id: p.id }); await refresh(); }
          catch (err) { toast(err.message, true); }
        };
        acts.appendChild(ok);
      } else {
        const sure = isArmed('panel:' + p.id);
        const x = el('button', 'a' + (sure ? ' armed' : ''), sure ? 'cancel?' : '✕');
        x.title = sure ? 'click again to cancel this panel' : 'cancel this panel: asks once';
        x.onclick = async e => {
          e.stopPropagation();
          if (!armOrAct('panel:' + p.id)) return;
          try { await api('/api/session/panels/cancel', { id: p.id }); await refresh(); }
          catch (err) { toast(err.message, true); }
        };
        acts.appendChild(x);
      }
      it.appendChild(acts);
      r.appendChild(it);
    }
  }

  // Scheduled jobs, plus failed or missed one-shots kept until dismissed.
  const jobs = featOn('schedule') ? S.schedule || [] : [];
  if (jobs.length) {
    const lab = el('div', 'lab clicky', `Scheduled · ${jobs.length}`);
    lab.title = 'open the Scheduled jobs page: turn jobs on, off, or delete them';
    lab.onclick = openSched;
    r.appendChild(lab);
    for (const j of jobs) {
      const it = el('div', 'rit arc' + (j.failed || j.last_error ? ' dead' : '')
                           + (j.paused ? ' off' : ''));
      it.appendChild(el('span', 'dot'));
      const t = el('div', 'txt');
      t.appendChild(el('div', 't', j.title || j.prompt.slice(0, 60)));
      t.appendChild(el('div', 's', schedLine(j)));
      it.appendChild(t);
      // Deleting a live job asks once, as the Scheduled jobs page does; a failed
      // one-shot is only a record, so dismissing it does not.
      const sure = !j.failed && isArmed('sched:' + j.id);
      const x = el('button', 'a' + (sure ? ' armed' : ''), sure ? 'delete?' : '✕');
      x.title = j.failed ? 'dismiss' : sure ? 'click again to delete this scheduled job'
                                            : 'delete this scheduled job: asks once';
      x.onclick = async e => {
        e.stopPropagation();
        if (!j.failed && !armOrAct('sched:' + j.id)) return;
        try { await api('/api/session/schedule/remove', { id: j.id }); await refresh(); }
        catch (err) { toast(err.message, true); }
      };
      const acts = el('div', 'acts'); acts.appendChild(x); it.appendChild(acts);
      r.appendChild(it);
    }
  }
  renderSched();
  }

  // grid. On a phone, an opened pane shows alone (client-side only: nothing
  // is minimized, so fan-out membership is untouched).
  const g = $('#grid');
  const narrow = isNarrow();
  if (!narrow || (S.solo && !S.panes.has(S.solo))) S.solo = null;
  S.wide = widePane(panes, S.wide, narrow);
  const solo = soloPane(panes, S.solo, narrow) || S.wide;
  const mins = solo ? [] : panes.filter(p => p.minimized);
  // The quiet shelf: idle and paused panes fold to chips on a wide screen
  // (client-side only, like solo: nothing is minimized on the hub).
  // Not on a phone, where an opened pane already shows alone.
  const sh = solo ? { cells: panes.filter(p => p.id === solo), shelf: [], held: 0 }
           : narrow ? { cells: panes.filter(p => !p.minimized), shelf: [], held: 0 }
           : shelfSplit(panes, { on: shelfOn(), keep: shelfKeep(panes) });
  const shown = sh.cells;
  g.className = 'grid' + (shown.length === 1 ? ' one' : '');

  // Clear only the disposable children (minbar, empty state); panes reconcile by identity.
  for (const c of [...g.children]) {
    if (!c.dataset.pane) c.remove();
  }

  if (mins.length) {
    const bar = el('div', 'minbar');
    for (const p of mins) {
      // A <button> so keyboard focus can reach it.
      const cdisp = displayState(p);
      const c = el('button', 'minchip d-' + cdisp + ' ' + p.state);
      c.type = 'button';
      c.appendChild(el('span', 'd'));
      c.appendChild(el('span', 'mt', p.title || p.label));
      if (p.pending.length) c.appendChild(el('span', 'badge', String(p.pending.length)));
      // Full title and state in the name: the label ellipsizes and colour alone
      // is not enough. Display state first, raw state in parentheses.
      const full = `${p.title || p.label} — ${DISPLAY_LABEL[cdisp] || cdisp}`
                 + ` (${p.state})`
                 + (p.background ? ', in the background until it needs you' : '')
                 + ', click to restore';
      c.title = full;
      c.setAttribute('aria-label', full);
      c.onclick = () => setMin(p, false);
      bar.appendChild(c);
    }
    g.insertBefore(bar, g.firstChild);          // above the panes, which stay put
  }
  if (sh.shelf.length || sh.held) {
    const minbar = g.querySelector(':scope > .minbar');
    g.insertBefore(shelfBar(sh), minbar ? minbar.nextSibling : g.firstChild);
  }
  if (solo) {
    const bar = el('div', 'solobar');
    const back = el('button', 'fbtn', narrow ? '‹ Needs you' : '‹ All panes');
    back.type = 'button';
    back.title = narrow ? 'back to the Needs-you list and the whole wall'
                        : 'back to the whole wall: f or Esc';
    back.onclick = () => { S.solo = null; S.wide = null; render(); };
    bar.appendChild(back);
    g.insertBefore(bar, g.firstChild);
  }

  // Reconcile panes by id: drop gone panes, update the rest in place, and move a
  // node only when its position changed (moving blurs focus). Minimized panes
  // keep their record so the draft, find query and scroll survive.
  const exists = new Set(panes.map(p => p.id));
  const want = new Set(shown.map(p => p.id));
  for (const [id, rec] of [...PANES]) {
    if (!exists.has(id)) { rec.root.remove(); PANES.delete(id); }
    else if (!want.has(id)) { rec.root.remove(); }
  }
  // A retired pane must not leave its find highlights registered page-wide.
  if (FIND.pane && !PANES.has(FIND.pane)) { FIND.pane = null; clearFindPaint(); }
  // After the last bar (minimized, quiet shelf, solo): the panes follow it.
  const bars = g.querySelectorAll(':scope > .minbar, :scope > .solobar');
  let prev = bars.length ? bars[bars.length - 1] : null;
  for (const p of shown) {
    let rec = PANES.get(p.id);
    if (!rec) { PANES.set(p.id, rec = buildPane(p)); }
    // Attach before updating: a detached log has no layout, so updatePane's
    // pin-to-bottom (scrollTop = scrollHeight) is a no-op and a reloaded pane
    // opened at its first message. Detaching also drops scroll position, so a
    // pinned pane coming back (reload, un-minimize) re-pins to the last message.
    const attached = rec.root.isConnected;
    const slot = prev ? prev.nextSibling : g.firstChild;
    if (rec.root !== slot) g.insertBefore(rec.root, slot);
    updatePane(rec, p);
    if (!attached && rec.pinned) rec.log.scrollTop = rec.log.scrollHeight;
    // Full-size state as a class on the persistent root; CSS renders the tag.
    rec.root.classList.toggle('solo', shown.length === 1);
    prev = rec.root;
  }

  if (!shown.length) {
    const e = el('div', 'empty');
    if (!panes.length) {
      // First-run screen: what to press, how to get around, and where transcripts
      // live. createElement only: `dataDir` comes off the wire.
      e.appendChild(el('h2', null, 'Nothing running.'));
      const start = el('button', 'btn go emptygo', '＋ New conversation');
      start.type = 'button';
      start.onclick = () => $('#new').click();
      e.appendChild(start);
      const l2 = el('div', 'emptyline');
      l2.appendChild(el('kbd', null, '⌘K'));
      l2.appendChild(el('span', null, ' search and jump to any conversation · '));
      l2.appendChild(el('kbd', null, '?'));
      l2.appendChild(el('span', null, ' every shortcut'));
      e.appendChild(l2);
      const where = S.dataDir;
      const l3 = el('div', 'emptyline dim');
      l3.appendChild(el('span', null, where
        ? 'Transcripts stay on this machine, in '
        : 'Transcripts stay on this machine. Nothing is uploaded.'));
      if (where) {
        l3.appendChild(el('code', null, where));
        l3.appendChild(el('span', null, '. Nothing is uploaded.'));
      }
      e.appendChild(l3);
    } else {
      e.appendChild(el('h2', null, 'All minimized.'));
      e.appendChild(el('div', null, 'They are still running. Click one above to bring it back.'));
    }
    g.appendChild(e);
  }

  // THE rail. Built directly from the panes; permissions are answered here with
  // their exact bytes, so a minimized pane can still be unblocked.
  // Built into a fragment and swapped in at the end (see railSig).
  const needs = $('#needs'), n = document.createDocumentFragment();
  let items = 0;
  // The Claude login, ahead of the pane it would kill: expired renders as a dead
  // card, expiring as a plain one, each with the remedy. Hidden when fine.
  const ca = S.claudeAuth;
  const claudeLane = (S.agents || []).some(a => a.key === 'claude');
  if (ca && (ca.ok === false || ca.warn || (ca.ok === null && claudeLane))) {
    const c = el('div', 'ncard' + (ca.ok === false ? ' dead' : ''));
    c.appendChild(el('div', 't', ca.ok === false ? 'Claude login expired'
                                 : ca.ok === null ? 'Claude login unknown'
                                 : 'Claude login expiring'));
    c.appendChild(el('div', 'm', ca.why || ''));
    const said = loginLine(S.claudeLogin);
    if (said) c.appendChild(el('div', 'fnote', said));
    const acts = el('div', 'facts');
    acts.appendChild(signInButton('rail'));
    if ((S.claudeLogin || {}).state === 'running') acts.appendChild(cancelLoginButton('claude'));
    c.appendChild(acts);
    n.appendChild(c); items++;
  }
  for (const p of panes) {
    for (const rid of p.pending) {
      // Newest card for this id, scanning back from the tail (no copy of the ring).
      let ev = null;
      for (let i = p.events.length - 1; i >= 0; i--) {
        const e = p.events[i];
        if (e.kind === 'permission' && e.data.requestId === rid) { ev = e; break; }
      }
      const c = el('div', 'ncard');
      c.appendChild(el('div', 't', p.title || p.label));
      c.appendChild(el('div', 'm', `${p.label} · ${paneDir(p)}` + ctxTag(p) +
                                   (p.minimized ? ' · minimized' : '')));
      if (ev) {
        c.appendChild(permCard(p, ev.data, null, true));
      } else {
        // The payload aged out of the ring: never offer buttons for a request
        // whose contents can no longer be shown.
        c.appendChild(el('div', 'fnote',
          'this request is older than the kept transcript — open the pane'));
      }
      const go = el('button', 'fbtn',
                    p.minimized && !narrow ? 'Restore the pane' : 'Open the pane');
      go.onclick = () => openFromRail(p);
      const acts = el('div', 'facts'); acts.appendChild(go);
      c.appendChild(acts);
      n.appendChild(c); items++;
    }
  }
  // Open ask_human questions: blocking, like a permission, with the full text.
  const { asked, paused } = railExtras(panes);
  for (const p of asked) { n.appendChild(questionCard(p, narrow)); items++; }
  // A pane that died on its own stays until dismissed; closed panes never appear.
  for (const p of panes) {
    if (p.state !== 'dead') continue;
    const c = el('div', 'ncard dead');
    c.appendChild(el('div', 't', `${p.title || p.label} — agent stopped`));
    if (p.stop && p.stop.say) c.appendChild(el('div', 'stopsay', p.stop.say));
    c.appendChild(el('div', 'm', p.error || 'click to dismiss'));
    c.onclick = async () => {
      await forgetPane(p);
    };
    const more = stopButtons(p);
    if (p.resumable || p.deadCause === 'auth' || p.signIn || more.length) {
      const acts = el('div', 'facts');
      // A login death: Sign in first; the pane resumes by itself after it.
      if (p.deadCause === 'auth' && p.agent === 'claude') acts.appendChild(signInButton('banner', p.id));
      if (p.signIn) acts.appendChild(laneSignInButton(p.signIn, 'banner', p.id));
      if (p.resumable) {
        const rb = el('button', 'fbtn', 'Resume');
        rb.onclick = async e => { e.stopPropagation(); await resumePane(p); };
        acts.appendChild(rb);
      }
      acts.append(...more);
      c.appendChild(acts);
    }
    n.appendChild(c); items++;
  }
  // An `uncertain` pane is alive, mid-turn, and silent for minutes: surfaced with
  // no action, since whether it is wedged is the operator's call.
  for (const p of panes) {
    if (p.state !== 'uncertain') continue;
    const c = el('div', 'ncard');
    c.appendChild(el('div', 't', `${p.title || p.label} — quiet ${fmtAge(p.idleS)}`));
    c.appendChild(el('div', 'm',
      'alive and mid-turn, but nothing has come out of it. Still attached — ' +
      'pause or stop it if it looks wedged.'));
    const acts = el('div', 'facts');
    const go = el('button', 'fbtn', 'Open the pane');
    go.onclick = () => focusPane(p.id);
    acts.appendChild(go);
    c.appendChild(acts);
    n.appendChild(c); items++;
  }
  // Own branches with changes not yet reviewed. Quiet, except on a "Review at
  // the end" pane: its edits ran without cards, so this card is the approval
  // and blocks (counted by blockedCount), with no Not now.
  let quiet = 0;
  const wtCards = featOn('worktrees') ? wtRailCards(panes, wtSeen()) : [];
  // Turns that ended on the operator: quiet, oldest first, past the idle decay.
  const waits = waitingTurns(panes, waitSeen(), Date.now(), new Set(wtCards.map(p => p.id)));
  if (waits.length) {
    n.appendChild(el('div', 'lab rwait', `Waiting on you · ${waits.length}`));
    for (const w of waits.slice(0, WAIT_SHOWN)) {
      n.appendChild(waitCard(w, narrow)); items++; quiet++;
    }
    if (waits.length > WAIT_SHOWN) n.appendChild(el('div', 'fnote nmore',
      `${waits.length - WAIT_SHOWN} more waiting: the oldest are shown first`));
  }
  for (const p of wtCards) {
    const due = !!p.worktree.reviewAtEnd;
    const c = el('div', 'ncard wt' + (due ? ' due' : ''));
    c.appendChild(el('div', 't', `${p.title || p.label} — ready to review`));
    c.appendChild(el('div', 'm', wtPillModel(p.worktree).text));
    if (due) c.appendChild(el('div', 'm',
      'its in-branch edits ran without cards; approve or discard the whole change here'));
    const acts = el('div', 'facts');
    const go = el('button', 'fbtn', 'Review');
    go.onclick = () => openReview(p);
    acts.append(go);
    if (!due) {
      const later = el('button', 'fbtn', 'Not now');
      later.title = 'hide this card until the branch changes again';
      later.onclick = () => { wtMarkSeen(p.id, p.worktree.summary); render(); };
      acts.append(later);
    }
    c.appendChild(acts);
    n.appendChild(c); items++;
    if (!due) quiet++;
  }
  // Module notices (plan §4.7): information, never a request. Quiet like the
  // review cards: they open the rail on a wide screen, never pop it on a phone,
  // never count as blocking.
  // Scheduled runs that failed or were missed: the receipt a run that worked
  // gets from its pane's Waiting-on-you card. Quiet, one per job.
  for (const m of scheduleMisses(S.schedule, missSeen())) { n.appendChild(missCard(m)); items++; quiet++; }
  const mn = railNotices(S.moduleNotices, noticeSeen());
  for (const nt of mn.shown) { n.appendChild(noticeCard(nt)); items++; quiet++; }
  if (mn.more) n.appendChild(el('div', 'fnote nmore',
    `${mn.more} more module notice${mn.more === 1 ? '' : 's'}: open the module to see them`));
  // Paused panes: a quiet list under the cards, one Resume each (no Resume-all:
  // waking many at once can stampede new cards). Never blocking.
  if (paused.length) {
    n.appendChild(el('div', 'lab rpaused', `Paused · ${paused.length}`));
    for (const p of paused) { n.appendChild(pausedRow(p)); items++; quiet++; }
  }
  if (!items) n.appendChild(el('div', 'calm', 'Nothing. Quiet is the steady state.'));
  // Drafts for panes that are gone are dropped (bounded).
  for (const id of Object.keys(railDrafts())) if (!S.panes.has(id)) delete railDrafts()[id];
  const typing = document.activeElement && document.activeElement.dataset &&
                 needs.contains(document.activeElement) ? document.activeElement : null;
  const sig = railSig([...n.children]);
  if (!(typing && typing.dataset.reply && needs.dataset.sig === sig)) {
    const caret = typing && typing.dataset.reply
      ? [typing.dataset.reply, typing.selectionStart, typing.selectionEnd] : null;
    needs.replaceChildren(n);
    needs.dataset.sig = sig;
    if (caret) {
      const box = needs.querySelector(`[data-reply="${caret[0]}"]`);
      if (box) { box.focus({ preventScroll: true }); box.setSelectionRange(caret[1], caret[2]); }
    }
  }
  const mobilePane = $('#mobile-pane');
  if (mobilePane) {
    const selected = S.focus;
    mobilePane.textContent = '';
    if (!panes.length) {
      const option = document.createElement('option');
      option.textContent = 'No conversations';
      option.disabled = true;
      option.selected = true;
      mobilePane.appendChild(option);
    } else {
      for (const p of panes) {
        const option = document.createElement('option');
        option.value = p.id;
        option.textContent = p.title || p.label;
        mobilePane.appendChild(option);
      }
      if (panes.some(p => p.id === selected)) mobilePane.value = selected;
    }
  }
  railFold(items, blockedCount(panes), quiet, !!solo);
}

/* ── module notices in the rail (plan §4.7; selftest_inbox.mjs) ──────────
 * The hub has validated, bounded and expired them; this side checks shape
 * again and renders text only. A level reaches the page only through the
 * fixed table. Not now remembers one content key per notice id, so a notice
 * whose level or title changes comes back. */
const NOTICE_SEEN_KEY = 'corral.noticeSeen';
const NOTICE_LEVEL_CLASS = { info: 'info', warn: 'warn', bad: 'bad' };
function noticeSlot(n) { return String(n.module) + '\u0001' + String(n.id); }
function noticeKey(n) {
  return [n.module, n.id, n.level, n.title].map(x => String(x ?? '')).join('\u0001');
}
function noticeSeen() { return wtStore(NOTICE_SEEN_KEY); }
function noticeMarkSeen(n) {
  const m = noticeSeen();
  m[noticeSlot(n)] = noticeKey(n);
  const keys = Object.keys(m);                      // bounded: oldest go first
  for (const k of keys.slice(0, Math.max(0, keys.length - 200))) delete m[k];
  localStorage.setItem(NOTICE_SEEN_KEY, JSON.stringify(m));
}
/* -> { shown, more }: the notices to draw, minus those put off with Not
 * now, at most NOTICE_CARDS; `more` counts the rest, the hub's overflow too.
 * Not now is applied first, so hiding one lets the next one in. */
const NOTICE_CARDS = 8;
function railNotices(mn, seen) {
  const raw = mn && Array.isArray(mn.items) ? mn.items.slice(0, 64) : [];
  let more = mn && Number.isFinite(mn.more) && mn.more > 0 ? Math.floor(mn.more) : 0;
  const shown = [];
  for (const x of raw) {
    if (!x || typeof x.module !== 'string' || typeof x.id !== 'string' ||
        typeof x.title !== 'string' || !x.title) continue;
    const n = { module: x.module, id: x.id, title: x.title,
                moduleTitle: typeof x.moduleTitle === 'string' && x.moduleTitle ? x.moduleTitle : x.module,
                text: typeof x.text === 'string' ? x.text : '',
                level: Object.prototype.hasOwnProperty.call(NOTICE_LEVEL_CLASS, x.level) ? x.level : 'info' };
    if (seen && seen[noticeSlot(n)] === noticeKey(n)) continue;
    if (shown.length >= NOTICE_CARDS) { more++; continue; }
    shown.push(n);
  }
  return { shown, more };
}
function noticeCard(nt) {
  const c = el('div', 'ncard nmod ' + NOTICE_LEVEL_CLASS[nt.level]);
  c.appendChild(el('div', 't', `${nt.moduleTitle} — ${nt.title}`));
  if (nt.text) c.appendChild(el('div', 'm', nt.text));
  const acts = el('div', 'facts');
  const go = el('button', 'fbtn', 'Open');
  go.title = 'open ' + nt.moduleTitle;
  go.onclick = () => openModule(nt.module);
  const later = el('button', 'fbtn', 'Not now');
  later.title = 'hide this notice until it changes';
  later.onclick = () => { noticeMarkSeen(nt); render(); };
  acts.append(go, later);
  c.appendChild(acts);
  return c;
}

/* ── scheduled runs that did not happen (selftest_inbox.mjs T-SR) ─────────
 * A run that worked reports through its pane (a Waiting-on-you card when its
 * turn ends). One that failed or was missed has no pane to report through,
 * so it gets a quiet card here, one per job, newest run only, until Got it.
 * `seen`: job id → the `last` stamp dismissed. Bounded by MISS_SHOWN. */
const MISS_SHOWN = 5;
function scheduleMisses(jobs, seen) {
  return (jobs || []).filter(j => j && j.last_error && j.last && seen[j.id] !== j.last)
    .sort((a, b) => String(b.last).localeCompare(String(a.last)))
    .slice(0, MISS_SHOWN);
}
function missSeen() {
  try { return JSON.parse(localStorage.getItem('corral.missSeen') || '{}') || {}; }
  catch { return {}; }
}
function missDismiss(j, liveIds) {
  const s = missSeen(), keep = {};
  for (const k of Object.keys(s)) if (liveIds.includes(k)) keep[k] = s[k];
  keep[j.id] = j.last;
  localStorage.setItem('corral.missSeen', JSON.stringify(keep));
}
function missCard(j) {
  const c = el('div', 'ncard smiss');
  c.dataset.key = 'm:' + j.id + ':' + j.last;
  const name = j.title || String(j.prompt || '').slice(0, 60) || j.id;
  c.appendChild(el('div', 't', `Scheduled — ${name} did not run`));
  c.appendChild(el('div', 'm', `${new Date(j.last).toLocaleString()} · ${j.repeat || 'once'}` +
                               (j.repeat ? ' · it will try again at its next time' : '')));
  c.appendChild(el('div', 'qtext', j.last_error));
  const acts = el('div', 'facts');
  const ok = el('button', 'fbtn', 'Got it');
  ok.type = 'button';
  ok.title = 'hide this until the job misses again';
  ok.onclick = () => { missDismiss(j, (S.schedule || []).map(x => x.id)); render(); };
  acts.appendChild(ok);
  c.appendChild(acts);
  return c;
}

/* ── the Scheduled jobs page (selftest_inbox.mjs T-SP) ────────────────────
 * Every scheduled job in one dialog: a switch per job (off keeps the job and
 * skips its runs), and Delete. A failed or missed one-shot is a record: it
 * has no switch, only Delete. */
function schedLine(j) {
  if (j.failed) return `failed: ${j.last_error}`;
  const when = new Date(j.at).toLocaleString();
  // A repeat keeps running after a failed run: say so, or it fails silently each day.
  const tail = ` · ${j.agent}` + (j.last_error ? ` · last run failed: ${j.last_error}` : '');
  // Off: a repeat's stored time may be behind us, so name the rhythm, not a date.
  if (j.paused) return `off · ${j.action} · ${j.repeat || when}${tail}`;
  return `${j.action} · ${when}${j.repeat ? ' · ' + j.repeat : ''}${tail}`;
}
function schedSummary(jobs) {
  jobs = jobs || [];
  if (!jobs.length) return 'Nothing is scheduled.';
  const failed = jobs.filter(j => j.failed).length;
  const off = jobs.filter(j => !j.failed && j.paused).length;
  const on = jobs.length - failed - off;
  return [`${on} on`, off ? `${off} off` : '', failed ? `${failed} did not run` : '']
    .filter(Boolean).join(' · ');
}
/* This machine's own scheduler (hostjobs.py): Seed's jobs, which never open
 * a pane. Fetched when the page opens, not carried in /state. */
const CRON_DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
function cronText(expr) {
  const f = String(expr || '').trim().split(/\s+/);
  if (f.length !== 5) return String(expr || '');
  const [m, h, dom, mon, dow] = f;
  const num = x => /^\d{1,2}$/.test(x);
  const hm = () => `${h.padStart(2, '0')}:${m.padStart(2, '0')}`;
  if (dom !== '*' || mon !== '*') return expr;
  const every = /^\*\/(\d+)$/.exec(m);
  if (every && h === '*' && dow === '*') return `every ${every[1]} min`;
  if (num(m) && h === '*' && dow === '*') return `hourly at :${m.padStart(2, '0')}`;
  if (num(m) && num(h) && dow === '*') return `daily ${hm()}`;
  if (num(m) && num(h) && /^[0-7]$/.test(dow)) return `${CRON_DAYS[+dow]} ${hm()}`;
  return expr;
}
function hostLine(j) {
  const last = !j.last ? 'never ran'
    : `last run ${new Date(j.last).toLocaleString()}` + (j.last_ok === false ? ' failed' : '');
  if (j.paused) return `off · ${cronText(j.schedule)}` + (j.until ? ` · quiet until ${j.until}` : '')
                       + (j.why ? ` · ${j.why}` : '');
  return `${cronText(j.schedule)} · ${last}` +
    (j.last_ok === false && j.last_note ? `: ${j.last_note}` : '');
}
let SCHED_HOST = null;                  // the last /api/session/hostjobs answer
function hostRow(j) {
  const key = 'host:' + j.name;
  const row = el('div', 'schedrow' + (j.paused ? ' off' : j.last_ok === false ? ' bad' : ''));
  const sw = el('label', 'schedsw');
  const box = el('input'); box.type = 'checkbox'; box.checked = !j.paused;
  box.setAttribute('aria-label', `${j.name}: on`);
  box.onchange = () => schedAct('/api/session/hostjobs/pause', { name: j.name, paused: !box.checked });
  sw.append(box, el('span', 'knob'), el('span', 'swtxt', j.paused ? 'off' : 'on'));
  sw.title = j.paused ? 'off: its runs are skipped until turned on' : 'on: turn it off to skip its runs';
  row.appendChild(sw);
  const t = el('div', 'txt');
  t.appendChild(el('div', 't', j.name));
  t.appendChild(el('div', 's', hostLine(j)));
  t.title = j.command || '';
  row.appendChild(t);
  const rm = el('button', 'btn', SCHED_ARMED === key ? 'Delete — sure?' : 'Delete');
  rm.type = 'button';
  // Two clicks: this takes the job out of the machine's scheduler.
  rm.onclick = () => {
    if (SCHED_ARMED !== key) { SCHED_ARMED = key; renderSched(true); return; }
    SCHED_ARMED = null;
    schedAct('/api/session/hostjobs/remove', { name: j.name });
  };
  row.appendChild(rm);
  return row;
}
async function loadHostJobs() {
  try { SCHED_HOST = await api('/api/session/hostjobs'); }
  catch (e) { SCHED_HOST = { available: true, jobs: [], error: e.message }; }
}
let SCHED_ARMED = null, SCHED_KEY = null;
function schedRow(j) {
  const row = el('div', 'schedrow' + (j.failed ? ' bad' : j.paused ? ' off' : ''));
  if (j.failed) {
    row.appendChild(el('span', 'pill', 'did not run'));
  } else {
    const sw = el('label', 'schedsw');
    const box = el('input'); box.type = 'checkbox'; box.checked = !j.paused;
    box.setAttribute('aria-label', `${j.title || j.id}: on`);
    box.onchange = () => schedAct('/api/session/schedule/pause', { id: j.id, paused: !box.checked });
    sw.append(box, el('span', 'knob'), el('span', 'swtxt', j.paused ? 'off' : 'on'));
    sw.title = j.paused ? 'off: it will not run until turned on' : 'on: turn it off to skip its runs';
    row.appendChild(sw);
  }
  const t = el('div', 'txt');
  t.appendChild(el('div', 't', j.title || String(j.prompt || '').slice(0, 60) || j.id));
  t.appendChild(el('div', 's', schedLine(j)));
  const more = [j.cwd, j.last && !j.failed ? `last run ${new Date(j.last).toLocaleString()}` : '']
    .filter(Boolean).join(' · ');
  if (more) t.appendChild(el('div', 's dim', more));
  row.appendChild(t);
  const rm = el('button', 'btn', SCHED_ARMED === j.id ? 'Delete — sure?' : 'Delete');
  rm.type = 'button';
  // Two clicks: a deleted job is gone, and there is no undo.
  rm.onclick = () => {
    if (SCHED_ARMED !== j.id) { SCHED_ARMED = j.id; renderSched(true); return; }
    SCHED_ARMED = null;
    schedAct('/api/session/schedule/remove', { id: j.id });
  };
  row.appendChild(rm);
  return row;
}
async function schedAct(path, body) {
  $('#sched-error').textContent = '';
  try { await api(path, body); }
  catch (e) { $('#sched-error').textContent = e.message; }
  try { await refresh(); } catch { /* the page keeps its last list */ }
  if (path.includes('/hostjobs/')) await loadHostJobs();
  renderSched(true);                       // a refused switch snaps back
}
/* Rebuilt only when the jobs (or the armed Delete) change: render() calls
 * this on every event, and a rebuild would drop focus mid-click. */
function renderSched(force) {
  const dlg = $('#scheddlg');
  if (!dlg || !dlg.open) return;
  const jobs = S.schedule || [];
  const host = SCHED_HOST || {};
  const key = JSON.stringify([jobs, SCHED_ARMED, host]);
  if (!force && key === SCHED_KEY) return;
  SCHED_KEY = key;
  const hj = host.jobs || [];
  const kids = [];
  if (host.available) {
    kids.push(el('div', 'lab', `Corral · ${jobs.length}`));
    if (!jobs.length) kids.push(el('div', 'hint', 'Nothing is scheduled to open a pane.'));
  }
  kids.push(...jobs.map(schedRow));
  if (host.available) {
    kids.push(el('div', 'lab', `This machine · ${hj.length}`));
    if (host.error) kids.push(el('div', 'hint err', host.error));
    kids.push(...hj.map(hostRow));
  }
  $('#sched-sum').textContent = host.available
    ? schedSummary([...jobs, ...hj.map(j => ({ paused: j.paused }))])
    : schedSummary(jobs);
  $('#sched-hosthint').textContent = host.available
    ? "This machine's jobs are AI-OS Seed's scheduler. Off skips a job's runs and keeps " +
      'its freshness check quiet until the date shown. Delete takes it out of the manifest ' +
      'and the scheduler; the entry is kept in Corral\'s data folder under hostjobs-removed.'
    : '';
  $('#sched-list').replaceChildren(...kids);
}
function openSched() {
  const dlg = $('#scheddlg');
  if (!dlg) return;
  SCHED_ARMED = null; SCHED_KEY = null;
  $('#sched-error').textContent = '';
  if (!dlg.open) dlg.showModal();
  renderSched(true);
  refresh().then(() => renderSched(), () => {});
  loadHostJobs().then(() => renderSched());
}
/* ── feature switches (features.py) ─────────────────────────────────────── */
function featRow(f) {
  const row = el('div', 'schedrow' + (f.on ? '' : ' paused'));
  const sw = el('label', 'schedsw');
  const box = el('input'); box.type = 'checkbox'; box.checked = !!f.on;
  box.setAttribute('aria-label', `${f.label}: on`);
  box.onchange = () => featAct(f.name, box.checked);
  sw.append(box, el('span', 'knob'), el('span', 'swtxt', f.on ? 'on' : 'off'));
  sw.title = f.on ? 'on: turn it off to live without it' : 'off: ' + (f.why || 'switched off');
  row.appendChild(sw);
  const t = el('div', 'txt');
  t.appendChild(el('div', 't', f.label));
  t.appendChild(el('div', 'hint', f.on ? f.desc : (f.why || f.desc)));
  row.appendChild(t);
  return row;
}
function renderFeatures(list) {
  const box = $('#feat-list');
  if (!box) return;
  box.replaceChildren(...list.map(featRow));
  applyFeatOff(list.filter(f => !f.on).map(f => f.name));
}
/* Switched-off features (features.py) leave the wall: a `feat-off-<name>` class
 * on <html> hides the static controls marked data-feat="<name>" (style.css), and
 * featOn() keeps the built ones (menus, ⌘K rows, rail cards) from being made.
 * The hub refuses their routes either way; this is only what you see. */
function featOn(name) { return !(S.featOff && S.featOff.has(name)); }
function applyFeatOff(names) {
  const next = new Set(names || []);
  const same = S.featOff && next.size === S.featOff.size && [...next].every(n => S.featOff.has(n));
  S.featOff = next;
  const root = document.documentElement;
  for (const c of [...root.classList]) if (c.startsWith('feat-off-')) root.classList.remove(c);
  for (const n of next) root.classList.add('feat-off-' + n);
  // A hidden field never rides along on Start.
  if (next.has('schedule') && $('#f-when')) $('#f-when').value = '';
  // The hub blanks an off feature's data (schedule, module notices) in the
  // full state: re-read it rather than filter here.
  if (!same && S.featSeen) refresh().catch(() => {});
  S.featSeen = true;
}
async function featAct(name, on) {
  $('#feat-error').textContent = '';
  try {
    const d = await api('/api/features', { name, on });
    renderFeatures(d.features || []);
    toast(`${name} ${on ? 'on' : 'off'}`);
  } catch (e) {
    $('#feat-error').textContent = e.message;
    openFeatures();
  }
}
async function openFeatures() {
  const dlg = $('#featdlg');
  if (!dlg) return;
  $('#feat-error').textContent = '';
  if (!dlg.open) dlg.showModal();
  try { renderFeatures((await api('/api/features')).features || []); }
  catch (e) { $('#feat-error').textContent = e.message; }
}
function wireFeatures() {
  const b = $('#featbtn');
  if (b) b.onclick = openFeatures;
}
/* Settings: one labelled footer button opens a list whose rows are the old
 * footer buttons (same ids, wired where they always were). A row closes the
 * list first (capture, so before the row's own handler opens its dialog). */
function wireSettings() {
  const dlg = $('#setdlg'), b = $('#setbtn');
  if (!dlg || !b) return;
  b.onclick = () => { if (!dlg.open) dlg.showModal(); };
  dlg.querySelector('.setlist').addEventListener('click', e => {
    if (e.target.closest('.setrow') && dlg.open) dlg.close();
  }, true);
}

/* ── what gets in the way (friction.py) ─────────────────────────────────────
 * One tap on ☹ saves at once, with where you were; words are optional and come
 * after, so a passing annoyance costs one tap. */
const FRIC = { note: null };
function annoyWhere(p) {
  const bad = S.lastBad && Date.now() - S.lastBad.at < 120000 ? S.lastBad.text : '';
  const dlg = document.querySelector('dialog[open]');
  return { agent: p ? p.agent : '', state: p ? p.state : '',
           screen: dlg ? dlg.id : isNarrow() ? 'phone' : 'wall', said: bad };
}
async function annoyed() {
  try {
    const p = keyPane();
    FRIC.note = (await api('/api/friction/note', { where: annoyWhere(p) })).id;
    await openFriction();
  } catch (e) { toast(e.message, true); }
}
async function saveAnnoyWords() {
  const t = $('#fric-text'), text = t.value.trim();
  if (!FRIC.note || !text) return;
  try {
    await api('/api/friction/note', { id: FRIC.note, text });
    FRIC.note = null; t.value = '';
    await renderFriction();
  } catch (e) { $('#fric-error').textContent = e.message; }
}
function fricRow(title, sub, bad) {
  const row = el('div', 'schedrow' + (bad ? ' bad' : '')), t = el('div', 'txt');
  t.append(el('div', 't', title), el('div', 's', sub));
  row.appendChild(t);
  return row;
}
function fricRows(r) {
  const rows = r.items.map(i => fricRow(`${i.label} · ${i.count}`,
    `${i.lost} never picked up again · ${i.before} in the ${r.days} days before · ` +
    Object.keys(i.agents).join(', '), i.cause === r.top));
  for (const n of r.notes) {
    const w = n.where || {};
    const row = fricRow(n.text || 'Annoying, no words',
      ['you said', new Date(n.at).toLocaleDateString(), w.agent, w.said].filter(Boolean).join(' · '));
    const b = el('button', 'fbtn', 'Done');
    b.type = 'button'; b.title = 'take it off the list';
    b.onclick = async () => {
      try { await api('/api/friction/note', { id: n.id, done: true }); await renderFriction(); }
      catch (e) { $('#fric-error').textContent = e.message; }
    };
    row.appendChild(b); rows.push(row);
  }
  for (const f of r.fixes) rows.push(fricRow(`Fix: ${f.what}`, `${f.shipped} · ${f.verdict}`));
  return rows;
}
/* The switch for drafted fixes (drafts.py), and the draft now open. */
function draftRow(d) {
  const row = el('div', 'schedrow' + (d.on ? '' : ' paused'));
  const sw = el('label', 'schedsw'), box = el('input');
  box.type = 'checkbox'; box.checked = !!d.on;
  box.setAttribute('aria-label', 'Draft fixes for me');
  box.onchange = async () => {
    try { await api('/api/friction/drafts', { on: box.checked }); await renderFriction(); }
    catch (e) { box.checked = !box.checked; $('#fric-error').textContent = e.message; }
  };
  sw.append(box, el('span', 'knob'), el('span', 'swtxt', d.on ? 'on' : 'off'));
  const t = el('div', 'txt');
  t.append(el('div', 't', 'Draft fixes for me'), el('div', 'hint',
    d.current ? `drafting: ${d.current.what}` : d.why || d.limits));
  row.append(sw, t);
  if (d.current) {
    const b = el('button', 'fbtn', 'Open');
    b.type = 'button';
    b.onclick = () => { $('#fricdlg').close(); focusPane(d.current.pane); };
    row.appendChild(b);
  }
  return row;
}
async function renderFriction() {
  const r = await api('/api/friction');
  $('#fric-new').classList.toggle('hide', !FRIC.note);
  const top = r.items.find(i => i.cause === r.top);
  $('#fric-top').textContent = top ? `Fix first: ${top.label.toLowerCase()}.`
    : `Nothing has stopped you often enough in ${r.days} days to single out.`;
  $('#fric-list').replaceChildren(...fricRows(r));
  $('#fric-draft').replaceChildren(...(r.drafts ? [draftRow(r.drafts)] : []));
}
async function openFriction() {
  const dlg = $('#fricdlg');
  $('#fric-error').textContent = '';
  if (!dlg.open) dlg.showModal();
  try { await renderFriction(); } catch (e) { $('#fric-error').textContent = e.message; }
  if (FRIC.note) $('#fric-text').focus();
}
function wireFriction() {
  const b = $('#annoybtn'), s = $('#fricbtn'), t = $('#fric-text'), dlg = $('#fricdlg');
  if (!b || !s || !t || !dlg) return;
  b.onclick = annoyed;
  s.onclick = () => { FRIC.note = null; openFriction(); };
  t.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); saveAnnoyWords(); } };
  // Words typed and not entered are kept, not lost, when the dialog closes.
  dlg.addEventListener('close', async () => { await saveAnnoyWords(); FRIC.note = null; });
}
function wireSched() {
  const b = $('#schedbtn');
  if (b) b.onclick = openSched;
}

/* ── the rail's pure parts (selftest_inbox.mjs) ─────────────────────────── */
function isNarrow() {
  return !!(window.matchMedia && window.matchMedia('(max-width: 820px)').matches);
}
/* Panes with an open question (blocking cards), and paused panes without one
 * (the quiet list). A paused pane that asked shows once, as its question. */
function railExtras(panes) {
  const q = p => !!(p.question && p.question.text);
  return { asked: panes.filter(q),
           paused: panes.filter(p => p.state === 'detached' && !q(p)) };
}
/* Turns that ended on the operator: an agent finished a turn a human started
 * ("Want me to start on step 1?") and nobody has written to it since. Quiet,
 * never blocking, and kept past the 30-minute your-turn → idle decay until the
 * operator replies or dismisses it (`seen`: pane id → the turn_end seq
 * dismissed). Oldest wait first. Bounded by WAIT_MAX_AGE_S and, in the rail,
 * WAIT_SHOWN. A pane with a permission, a question or a review card is left to
 * that card (`skip`). Panel and agent-started turns are not the human's. */
const WAIT_MAX_AGE_S = 72 * 3600;
const WAIT_SHOWN = 5;
const WAIT_EXCERPT = 220;
const WAIT_SKIP_VIAS = [...AGENT_ORIGIN_VIAS, 'panel'];
function waitingTurns(panes, seen, nowMs, skip = new Set()) {
  const out = [];
  for (const p of panes) {
    if (p.state !== 'ready' || skip.has(p.id)) continue;
    if ((p.pending || []).length || (p.question && p.question.text)) continue;
    if (WAIT_SKIP_VIAS.includes(p.turnVia)) continue;
    const evs = p.events || [];
    let end = null, text = '', inText = false;
    for (let i = evs.length - 1; i >= 0; i--) {
      const e = evs[i];
      if (e.kind === 'user') break;              // the human wrote after it
      if (!end) { if (e.kind === 'turn_end') end = e; continue; }
      // The answer is the run of text chunks that closes the turn.
      if (e.kind === 'text') { inText = true; text = ((e.data || {}).text || '') + text;
                               if (text.length > 4 * WAIT_EXCERPT) break; continue; }
      if (inText) break;
    }
    if (!end || (end.data || {}).stopReason === 'cancelled') continue;
    if (seen[p.id] === end.seq) continue;
    const at = Date.parse(end.at);
    const age = Number.isFinite(at) ? Math.max(0, (nowMs - at) / 1000) : paneAge(p, nowMs);
    if (age > WAIT_MAX_AGE_S) continue;
    out.push({ p, seq: end.seq, age, excerpt: waitExcerpt(text) });
  }
  return out.sort((a, b) => b.age - a.age);
}
/* The end of an agent's answer, where the ask usually is: its last paragraph,
 * cut from the front to WAIT_EXCERPT characters. */
function waitExcerpt(text) {
  const paras = String(text || '').trim().split(/\n\s*\n/).map(s => s.trim()).filter(Boolean);
  const last = (paras[paras.length - 1] || '').replace(/\s+/g, ' ');
  return last.length > WAIT_EXCERPT ? '…' + last.slice(last.length - WAIT_EXCERPT + 1) : last;
}
function waitSeen() {
  try { return JSON.parse(localStorage.getItem('corral.waitSeen') || '{}') || {}; }
  catch { return {}; }
}
/* Dismiss one wait, and drop records for panes that are gone (bounded). */
function waitDismiss(id, seq, liveIds) {
  const s = waitSeen(), keep = {};
  for (const k of Object.keys(s)) if (liveIds.includes(k)) keep[k] = s[k];
  keep[id] = seq;
  localStorage.setItem('corral.waitSeen', JSON.stringify(keep));
}
/* " · 42% ctx" for a rail card's meta line, or " · ctx unknown" when the lane
 * did not say: context is always on screen. */
function ctxTag(p) {
  const c = ctxPct(p);
  return c === null ? ' · ctx unknown' : ` · ${c}% ctx`;
}
/* Got it: hide this turn's card until the pane ends another turn. */
function dismissWait(w) {
  waitDismiss(w.p.id, w.seq, [...S.panes.keys()]);
  render();
}
/* One waiting turn as a quiet rail card: who, how long, the end of the answer,
 * Reply (opens the pane, composer ready) and Got it (dismiss this turn). */
function waitCard(w, narrow) {
  const p = w.p;
  const c = el('div', 'ncard wait');
  c.dataset.key = 'w:' + p.id + ':' + w.seq;
  c.appendChild(el('div', 't', p.title || p.label));
  c.appendChild(el('div', 'm', `${p.label} · ${paneDir(p)} · waiting ${fmtAge(w.age)}` +
                               ctxTag(p) + (p.minimized ? ' · minimized' : '')));
  if (w.excerpt) c.appendChild(el('div', 'qtext', w.excerpt));
  const inline = canReplyFromCard(p);
  if (inline) c.appendChild(replyBox(p, cardTarget(p, w)));
  const acts = el('div', 'facts');
  const go = el('button', 'fbtn', inline ? 'Open' : 'Reply');
  go.type = 'button';
  go.title = 'open the pane with its message box ready';
  go.onclick = () => answerInPane(p, narrow);
  const ok = el('button', 'fbtn', 'Got it');
  ok.type = 'button';
  ok.title = 'hide this until the agent finishes another turn';
  ok.onclick = () => dismissWait(w);
  acts.append(go, ok);
  c.appendChild(acts);
  return c;
}
/* Everything that blocks an agent on the human: pending permissions and open
 * questions. Drives the hot count on the folded strip and the phone's pop-open. */
function blockedCount(panes) {
  return panes.reduce((a, p) => a + (p.pending || []).length +
                                 (p.question && p.question.text ? 1 : 0) +
                                 (p.worktree && p.worktree.reviewAtEnd && wtReviewDue(p) ? 1 : 0), 0);
}
/* The pane shown alone on a phone, or null: only at phone width and only while
 * the pane exists. */
function soloPane(panes, solo, narrow) {
  return narrow && solo && panes.some(p => p.id === solo) ? solo : null;
}
/* Desktop focus mode: one pane across the wall, client-side only (nothing is
 * minimized, so fan-out membership is untouched). Ends on a phone, where the
 * solo view already does this, and when the pane goes. */
function widePane(panes, wide, narrow) {
  return !narrow && wide && panes.some(p => p.id === wide) ? wide : null;
}
/* Alt+N: the Nth pane in the order the wall draws them (minimized ones are
 * not on the wall). n is 1-based; null when there is no such pane. */
function nthPane(panes, n) {
  const shown = panes.filter(p => !p.minimized);
  return n >= 1 && n <= shown.length ? shown[n - 1] : null;
}
/* Which digit an Alt/Option+digit chord names. e.code, because Option+1 on a
 * Mac types "¡" into e.key. */
function altDigit(e) {
  if (!e.altKey || e.metaKey || e.ctrlKey || e.shiftKey) return null;
  const m = /^Digit([1-9])$/.exec(e.code || '');
  return m ? +m[1] : null;
}
/* The pane a bare key acts on: the one you last worked in, else the focused one. */
function keyPane() {
  return S.panes.get(S.active) || S.panes.get(S.focus) || null;
}
function toggleWide(p) {
  if (!p) return;
  S.wide = S.wide === p.id ? null : p.id;
  S.active = p.id;
  render();
}
function jumpToPane(n) {
  const p = nthPane([...S.panes.values()], n);
  if (!p) return toast(`there is no pane ${n} on the wall`, true);
  if (S.wide) S.wide = p.id;             // focus mode follows the jump
  focusPane(p.id);
  requestAnimationFrame(() =>
    document.querySelector(`#grid > .pane[data-pane="${p.id}"] .composer textarea, ` +
                           `#grid > .pane[data-pane="${p.id}"] .composer input`)?.focus());
}
/* Ids of panes a human can actually see: drawn in the grid, overlapping the
 * viewport, not minimized (unless shown alone), and not under the phone's
 * full-width rail. `rectOf(id)` is the pane's box or null when not drawn. */
function seenPanes(panes, rectOf, vh, covered, solo) {
  if (covered) return [];
  return panes.filter(p => {
    if (p.minimized && p.id !== solo) return false;
    const r = rectOf(p.id);
    return !!(r && r.height > 0 && r.bottom > 0 && r.top < vh);
  }).map(p => p.id);
}

/* A rail card's question: the agent's words, in full, as text. A hop-limit stop
 * is the hub's words and says so. */
function questionCard(p, narrow) {
  const q = p.question, hub = q.source === 'hop-limit';
  const c = el('div', 'ncard q' + (hub ? ' hub' : ''));
  c.dataset.key = 'q:' + p.id + ':' + (q.id || q.at || '');
  c.appendChild(el('div', 't', `${p.title || p.label} — ` +
                               (hub ? 'Corral paused this loop' : 'asks you')));
  c.appendChild(el('div', 'm', `${p.label} · ${paneDir(p)}` + ctxTag(p) +
                               (p.minimized ? ' · minimized' : '') +
                               (p.state === 'detached' ? ' · paused' : '')));
  c.appendChild(el('div', 'qtext', q.text));
  if (canReplyFromCard(p)) c.appendChild(replyBox(p, cardTarget(p)));
  const acts = el('div', 'facts');
  const go = el('button', 'fbtn', hub ? 'Open the pane' : 'Answer in pane');
  go.type = 'button';
  go.title = hub ? 'send the pane any message to let the loop continue'
                 : 'open the pane with its message box ready';
  go.onclick = () => answerInPane(p, narrow);
  acts.appendChild(go);
  c.appendChild(acts);
  return c;
}
/* One paused pane in the rail's quiet list: its name opens it, Resume wakes it. */
function pausedRow(p) {
  const row = el('div', 'prow');
  const t = el('div', 'pt', p.title || p.label);
  t.title = 'saved, not running: resume to pick it up, or open it';
  t.onclick = () => focusPane(p.id);
  const rb = el('button', 'fbtn', 'Resume');
  rb.type = 'button';
  rb.onclick = async () => { rb.disabled = true; rb.textContent = 'resuming…';
                             await resumePane(p); };
  row.append(t, rb);
  return row;
}
/* Open a pane from the rail. On a phone the solo view shows it even when
 * minimized, so nothing is restored; on a wide screen a minimized pane is. */
async function openFromRail(p, narrow = isNarrow()) {
  if (p.minimized && !narrow) await setMin(p, false);
  focusPane(p.id);
}
async function answerInPane(p, narrow = isNarrow()) {
  await openFromRail(p, narrow);
  requestAnimationFrame(() =>
    document.querySelector(`[data-pane="${p.id}"] .composer textarea`)
      ?.focus({ preventScroll: true }));
}

/* ── reply from the card (selftest_inbox.mjs T-RR) ─────────────────────────
 * A short answer to a question or a waiting turn without leaving the rail.
 * The card's target rides with the send (`expect`, sessions.reply_target):
 * `q:<question id>` or `t:<turn_end seq>`. If the pane moved on, the hub refuses
 * with 409 before recording anything and the draft is kept. Drafts live in
 * S.railDrafts (pane id → {text, target}), since the rail is rebuilt. */
const RAIL_REPLY_MAX = 4000;
function cardTarget(p, w) {
  if (p.question && p.question.text) return 'q:' + (p.question.id || p.question.at || '');
  return w ? 't:' + w.seq : null;
}
/* A hop-limit stop is the hub's, not a question: it opens the pane. A pane
 * on another hub replies through that hub's own `reply` command, which checks
 * the same target there (an older hub refuses it, loudly). */
function canReplyFromCard(p) {
  return !(p.question && p.question.source === 'hop-limit');
}
/* The card under a draft changed since the last keystroke. */
function replyMoved(d, target) {
  return !!(d && (d.text || '').trim() && d.target && d.target !== target);
}
/* What identifies the rail's cards, in order: the rail is kept as it is while
 * a reply box there has focus unless this changes (a rebuild would close a
 * phone's keyboard mid-word). */
function railSig(cards) {
  return cards.map(c => (c.dataset && c.dataset.key) ||
    (c.className + ':' + ((c.querySelector && c.querySelector('.t') || c).textContent || '').slice(0, 80)))
    .join('|');
}
function railDrafts() { return S.railDrafts || (S.railDrafts = {}); }
function replyBox(p, target) {
  const wrap = el('div', 'rreply');
  const d = railDrafts()[p.id];
  if (replyMoved(d, target)) wrap.appendChild(el('div', 'fnote rmoved',
    'this changed since you typed: read it again, then send'));
  const ta = el('textarea');
  ta.rows = 1; ta.maxLength = RAIL_REPLY_MAX; ta.dataset.reply = p.id;
  ta.placeholder = 'Reply here…';
  ta.setAttribute('aria-label', `reply to ${p.title || p.label}`);
  ta.value = d ? d.text : '';
  ta.oninput = () => {
    if (ta.value) railDrafts()[p.id] = { text: ta.value, target };
    else delete railDrafts()[p.id];
  };
  const b = el('button', 'fbtn go', 'Send');
  b.type = 'button';
  b.title = 'send this to the pane as your reply; Shift+Enter for a new line';
  const send = () => sendFromCard(p, target, ta, b);
  b.onclick = send;
  ta.onkeydown = e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  };
  const row = el('div', 'rrow');
  row.append(ta, b);
  wrap.appendChild(row);
  return wrap;
}
async function sendFromCard(p, target, ta, b) {
  const t = ta.value.trim();
  if (!t || b.disabled) return;
  if (isLoginCommand(S.panes.get(p.id) || p, t)) {
    return toast('sign in from the pane, not from the card', true);
  }
  b.disabled = true; b.textContent = 'sending…';
  try {
    await api('/api/session/send', { pane: p.id, text: t, expect: target });
    delete railDrafts()[p.id];
    ta.value = '';
    toast(`sent to ${p.title || p.label}`);
  } catch (e) {
    if (e.status === 409 && (e.body || {}).reason === 'moved') {
      // Kept, and marked: the card redraws with what it says now.
      railDrafts()[p.id] = { text: ta.value, target: 'moved' };
      await refresh().catch(() => {});
      if (!document.querySelector(`[data-reply="${p.id}"]`)) {
        // No card to answer any more: the pane's own box keeps the words.
        delete railDrafts()[p.id];
        insertIntoComposer(p.id, t, 'not sent: the pane moved on. Your reply is in its box');
      } else toast('not sent: the pane moved on. Read the card again, then send', true);
    } else toast(e.message, true);
  } finally {
    b.disabled = false; b.textContent = 'Send';
  }
}

// Minimize/restore, shared by the roster row, pane header, minbar chip and rail.
async function setMin(p, flag) {
  try {
    await api('/api/session/minimize', { pane: p.id, minimized: flag });
    p.minimized = flag; p.background = false; render();
  } catch (e) { toast(e.message, true); }
}

/* ── the quiet shelf (build item 8; selftest_daily.mjs T-DD-12) ────────────
 * Idle and paused panes fold to one-line chips above the grid on a wide
 * screen, so the live work gets the room. Needs-you, working, your-turn and
 * dead panes keep their cells, and so do pinned panes, the one you are in,
 * one opened from a chip, the roster or Alt+N (until it next works), and any
 * pane with unsent text in its box. Nothing moves when you click elsewhere: a
 * pane joins the shelf only when it goes quiet. Client-side only (nothing is
 * minimized), off on a phone, and "Keep them in the grid" turns it off. */
function quietPane(p, nowMs) {
  const d = displayState(p, nowMs);
  return d === 'idle' || d === 'paused';
}
/* {cells, shelf, held}: `held` counts quiet panes left in the grid because the
 * shelf is off. A wall that is all quiet keeps its cells: there is no live
 * work to give the room to. Order is the roster's, so nothing reshuffles. */
function shelfSplit(panes, o, nowMs) {
  const vis = panes.filter(p => !p.minimized);
  const fold = vis.filter(p => quietPane(p, nowMs) && !p.pinned && !o.keep.has(p.id));
  if (!fold.length || fold.length === vis.length) return { cells: vis, shelf: [], held: 0 };
  if (!o.on) return { cells: vis, shelf: [], held: fold.length };
  const out = new Set(fold.map(p => p.id));
  return { cells: vis.filter(p => !out.has(p.id)), shelf: fold, held: 0 };
}
function shelfOn() { return localStorage.getItem('corral.shelf') !== 'off'; }
function shelfSet(on) {
  if (on) localStorage.removeItem('corral.shelf'); else localStorage.setItem('corral.shelf', 'off');
  render();
}
/* Opened panes stay in the grid until they next work (then a later quiet
 * shelves them again). Pruned here, so the set never outgrows the wall. */
function shelfOpen(id) { (S.unshelved || (S.unshelved = new Set())).add(id); }
function shelfKeep(panes, nowMs) {
  const open = S.unshelved || (S.unshelved = new Set());
  const byId = new Map(panes.map(p => [p.id, p]));
  for (const id of [...open]) {
    const p = byId.get(id);
    if (!p || !quietPane(p, nowMs)) open.delete(id);
  }
  const keep = new Set(open);
  for (const id of [S.active, S.focus]) if (id) keep.add(id);
  const drafts = draftsLoad();
  for (const p of panes) if ((drafts[p.id] || '').trim()) keep.add(p.id);
  return keep;
}
function shelfBar(sh) {
  const bar = el('div', 'minbar shelfbar' + (sh.held ? ' off' : ''));
  if (sh.held) {
    const b = el('button', 'fbtn', `Fold ${sh.held} quiet pane${sh.held === 1 ? '' : 's'}`);
    b.type = 'button';
    b.title = 'move idle and paused panes to one-line chips here, so the live ones get the room';
    b.onclick = () => shelfSet(true);
    bar.appendChild(b);
    return bar;
  }
  for (const p of sh.shelf) {
    const d = displayState(p);
    const c = el('button', 'minchip shelfchip d-' + d + ' ' + p.state);
    c.type = 'button';
    c.appendChild(el('span', 'd'));
    c.appendChild(el('span', 'mt', p.title || p.label));
    c.appendChild(el('span', 'sa', d === 'paused' ? 'paused' : fmtAge(paneAge(p, Date.now()))));
    const full = `${p.title || p.label} — ${DISPLAY_LABEL[d] || d}, on the quiet shelf; click to open it`;
    c.title = full;
    c.setAttribute('aria-label', full);
    c.onclick = () => focusPane(p.id);
    bar.appendChild(c);
  }
  const off = el('button', 'fbtn shelfoff', 'Keep them in the grid');
  off.type = 'button';
  off.title = 'turn the quiet shelf off on this browser';
  off.onclick = () => shelfSet(false);
  bar.appendChild(off);
  return bar;
}

/* ── the needs-you rail folds ─────────────────────────────────────────────
 * Empty folds itself. Folded is a strip that still shows the count (hot when an
 * agent is blocked), never display:none. A hand-fold is sticky; an auto-fold
 * follows the contents. */
/* Whether the rail shows: a hand-fold wins; otherwise open when it holds
 * something. On a narrow screen the rail covers the pane, so review cards
 * (`quiet`, never blocking) count but do not pop it open there. */
function railOpens(items, quiet, narrow, shut, solo = false) {
  // A pane open alone on a phone folds the rail for that view, never stickily.
  if (narrow && solo) return false;
  if (shut !== null) return !shut;
  return (narrow ? items - quiet : items) > 0;
}
function railFold(items, blocked, quiet = 0, solo = false) {
  const narrow = isNarrow();
  const open = railOpens(items, quiet, narrow, S.railShut, solo);
  $('#app').classList.toggle('railshut', !open);
  $('#rrail').classList.toggle('shut', !open);
  // The number is what needs you; quiet rows (waiting turns, paused panes,
  // review and module notices) carry their own section counts.
  const urgent = Math.max(0, items - quiet);
  $('#railhead').textContent = `Needs you${urgent ? ' · ' + urgent : ''} ▾`;
  // Always a digit, including 0, so an empty rail is distinguishable when collapsed.
  const tab = $('#railtabnum');
  tab.textContent = String(urgent);
  const mn = $('#mobile-needsnum');
  tab.className = 'railtabnum' + (blocked ? ' hot' : '') + (urgent ? '' : ' zero') +
                  (!urgent && quiet ? ' soft' : '');
  if (mn) { mn.textContent = tab.textContent; mn.className = tab.className; }
  $('#railtab').title = blocked
    ? `${blocked} agent${blocked > 1 ? 's are' : ' is'} blocked waiting on you`
    : urgent ? `${urgent} waiting` : quiet ? `${quiet} quiet item${quiet > 1 ? 's' : ''}` : 'nothing waiting';
}

/* Context used, in whole percent, or null when the lane did not say. */
const CTX_WARN_PCT = 75;                     // matches CLAUDE_AUTOCOMPACT_PCT_OVERRIDE
/* The per-turn meter's text, from what the lane itself reported. Context and
 * cost come from the agent's own ACP usage_update (Claude lanes send them; most
 * lanes send nothing), so a field that is absent is left out, never shown as
 * zero. `cost` is the agent's running session total, an API-equivalent figure,
 * not a bill. Elapsed is counted here. Nothing at all to say: null. Pure. */
const METER_TITLE = 'after this turn: context in use, the session\'s API-equivalent cost ' +
  'as the agent reports it (a subscription is not billed this), and how long the turn took';
function meterText(usage, secs) {
  const u = usage && typeof usage === 'object' ? usage : {};
  const parts = [];
  const pct = ctxPct({ usage: u });
  if (pct !== null) parts.push(`ctx ${fmtTokens(u.used)}/${fmtTokens(u.size)} (${pct}%)`);
  const c = u.cost && typeof u.cost === 'object' ? u.cost : {};
  const amt = Number(c.amount);
  if (c.amount != null && Number.isFinite(amt) && amt >= 0) {
    const cur = !c.currency || c.currency === 'USD' ? '$' : c.currency + ' ';
    parts.push(`session \u2248${cur}${amt.toFixed(2)}`);
  }
  if (secs != null && Number.isFinite(secs)) parts.push(fmtElapsed(secs));
  return parts.length ? '\u2500 ' + parts.join(' \u00b7 ') : null;
}

/* Token counts in human units: 950, 42k, 1.2M. Pure. */
function fmtTokens(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  if (v < 1000) return String(v);
  if (v < 1e6) return `${Math.round(v / 1000)}k`;
  return `${(v / 1e6).toFixed(1).replace(/\.0$/, '')}M`;
}

function ctxPct(p) {
  const u = p.usage || {};
  return u.size > 0 && Number.isFinite(u.used) ? Math.round(100 * u.used / u.size) : null;
}

/* ── the left rail: open or a strip ──────────────────────────────────────
 * Folding by hand is remembered. Until then the viewport decides: a strip
 * below LEFT_STRIP_BELOW px, where the panes need the width. */
const LEFT_STRIP_BELOW = 1600;
function leftShut(saved, width) {
  return saved === null ? width < LEFT_STRIP_BELOW : saved;
}
function wireLeftRail() {
  const saved = () => {
    const v = localStorage.getItem('corral.leftShut');
    return v === null ? null : v === '1';
  };
  const apply = () => {
    const shut = leftShut(saved(), window.innerWidth);
    $('#app').classList.toggle('lshut', shut);
    $('#lrailopen').setAttribute('aria-expanded', String(!shut));
    $('#lrailopen').tabIndex = shut ? 0 : -1;
  };
  S.toggleLeft = () => {
    localStorage.setItem('corral.leftShut',
                         $('#app').classList.contains('lshut') ? '0' : '1');
    apply();
  };
  S.applyLeft = apply;
  $('#lrailopen').onclick = () => { if ($('#app').classList.contains('lshut')) S.toggleLeft(); };
  $('#lrailfold').onclick = () => S.toggleLeft();
  window.addEventListener('resize', apply);
  apply();
}

function wireRail() {
  // Folding by hand is remembered; folding because it is empty is not.
  const saved = localStorage.getItem('corral.railShut');
  S.railShut = saved === null ? null : saved === '1';
  const set = v => {
    S.railShut = v;
    if (v === null) localStorage.removeItem('corral.railShut');
    else localStorage.setItem('corral.railShut', v ? '1' : '0');
    render();
  };
  $('#railhead').onclick = () => set(true);
  // From a phone's solo view the strip goes back to the list: leave the solo
  // view, and undo a hand-fold so the list actually shows.
  $('#railtab').onclick = () => {
    if (S.solo && isNarrow()) { S.solo = null; return set(S.railShut === true ? false : S.railShut); }
    set(false);
  };
}

/* ── data ────────────────────────────────────────────────────────────── */
let refreshSeq = 0;
/* ── seen ────────────────────────────────────────────────────────────────
 * Report seqs a human actually had on screen (page visible and focused), so the
 * hub can skip notifying them. Throttled to one batch per SEEN_MS. */
const SEEN = new Map();
const SEEN_MS = 1000;
let seenTimer = null;
function looking() { return document.visibilityState === 'visible' && document.hasFocus(); }
function markSeen() {
  if (!looking() || seenTimer) return;
  seenTimer = setTimeout(() => {
    seenTimer = null;
    if (!looking()) return;
    // One POST for every pane that moved, not one per pane per tick.
    const seen = {};
    let any = false;
    // Only panes on screen: an off-screen pane keeps its notifications.
    const panes = [...S.panes.values()];
    const rail = $('#rrail');
    const covered = isNarrow() && !!rail && !rail.classList.contains('shut');
    const vis = new Set(seenPanes(panes,
      id => document.querySelector(`#grid > .pane[data-pane="${id}"]`)
              ?.getBoundingClientRect() || null,
      window.innerHeight, covered, S.solo || S.wide));
    for (const p of panes) {
      if (!vis.has(p.id)) continue;
      const seq = p.seq || 0;
      if (seq > (SEEN.get(p.id) || 0)) {
        SEEN.set(p.id, seq);
        seen[p.id] = seq;
        any = true;
      }
    }
    if (any) api('/api/session/seen', { seen }).catch(() => {});
  }, SEEN_MS);
}

async function refresh() {
  // Ask only for events past what we already hold, so a snapshot cannot clobber
  // newer locally received events.
  const since = {};
  for (const [id, p] of S.panes) since[id] = p.seq || 0;
  // Only the most recently started call applies its result: concurrent /api/state
  // responses can resolve out of order.
  const seq = ++refreshSeq;
  let d;
  try {
    // full=1: the browser reads the host-wide fields and every pane's commands
    // and config; without it a cursor gets a poller's light delta (hub state()).
    d = await api('/api/state?full=1&since=' + encodeURIComponent(JSON.stringify(since)));
  } catch (e) { if (e.status === 401) return relock(); throw e; }
  if (seq !== refreshSeq) return;      // a newer refresh() has since been issued
  // A field the response leaves out keeps its previous value (never emptied).
  if ('agents' in d) S.agents = d.agents || [];
  if ('claudeAuth' in d) S.claudeAuth = d.claudeAuth || null;
  if ('moduleNotices' in d) S.moduleNotices = d.moduleNotices || null;
  if ('featuresOff' in d) applyFeatOff(d.featuresOff);
  S.claudeLogin = d.claudeLogin || null;
  // A light delta leaves out `saved` and `installed`: keep the last ones.
  for (const [k, v] of Object.entries(d.laneLogins || {}))
    S.laneLogins = { ...S.laneLogins, [k]: { ...(S.laneLogins || {})[k], ...v } };
  const was = (S.repair || {}).state;
  S.repair = d.repair || null;
  if (was === 'running' && S.repair && S.repair.state !== 'running')
    toast(S.repair.state === 'done' ? 'installed; you can resume now' : S.repair.why, S.repair.state !== 'done');
  renderLogins();
  followLogins();
  S.agentGroups = d.agentGroups || S.agentGroups || {};
  S.catalog = d.catalog || S.catalog || {};
  S.defaultCwd = d.defaultCwd || S.defaultCwd || '';
  S.dataDir = d.dataDir || S.dataDir || '';
  S.cwdSuggestions = d.cwdSuggestions || S.cwdSuggestions || [];
  // Paired hubs this one may drive (the dialog's Machine row); full state only.
  if ('remoteHosts' in d) S.remoteHosts = d.remoteHosts || [];
  if ('archived' in d) S.archived = d.archived || [];
  S.notRestored = d.notRestored || 0;
  if ('schedule' in d) S.schedule = d.schedule || [];
  if ('panels' in d) S.panels = d.panels || [];
  const next = new Map();
  const rxAt = Date.now();
  for (const np of (d.panes || [])) {
    np._idleAt = rxAt;                 // idleS is as of NOW (paneAge)
    const prev = S.panes.get(np.id);
    if (!prev) { next.set(np.id, np); continue; }
    const events = prev.events || [];
    for (const ev of (np.events || [])) {
      if (!events.length || ev.seq > events[events.length - 1].seq) events.push(ev);
    }
    if (events.length > 4000) events.splice(0, events.length - 4000);
    Object.assign(prev, np);
    prev.events = events;                       // keep ours; np.events was a delta
    next.set(prev.id, prev);
  }
  S.panes = next;
  render();
}

function connect() {
  if (S.es) S.es.close();
  const es = new EventSource('/api/stream');
  S.es = es;
  es.onopen = () => {
    $('#conn').textContent = 'live'; $('#conn').className = 'conn on';
    // Fill anything emitted while the stream was down. Without this a
    // reconnect silently loses every event from the gap.
    refresh().catch(() => {});
  };
  es.onerror = () => {
    $('#conn').textContent = 'reconnecting…'; $('#conn').className = 'conn off';
    // A 401 on reconnect closes EventSource for good: check once whether we are
    // still paired rather than showing "reconnecting…" forever.
    if (es.readyState === EventSource.CLOSED) {
      api('/api/state').catch(e => { if (e.status === 401) relock(); });
    }
  };
  // The hub re-verifies the cookie behind an open stream and says so when it
  // expires. Named SSE events never reach onmessage — listen for it by name.
  es.addEventListener('expired', () => relock());
  es.onmessage = m => {
    let ev; try { ev = JSON.parse(m.data); } catch (e) { return; }
    // Layout events are shared UI state, not transcript events. They carry no
    // pane sequence, so apply them before the normal sequence deduplication.
    if (ev.kind === 'layout') {
      const layoutPane = S.panes.get(ev.pane);
      if (!layoutPane) { refresh(); return; }
      Object.assign(layoutPane, ev.data || {});
      const ordered = [...S.panes.values()].sort((a, b) => {
        const ak = [a.pinned ? 0 : 1, a.order == null ? 10000 : a.order,
                    a.created || ''];
        const bk = [b.pinned ? 0 : 1, b.order == null ? 10000 : b.order,
                    b.created || ''];
        for (let i = 0; i < ak.length; i++) {
          if (ak[i] < bk[i]) return -1;
          if (ak[i] > bk[i]) return 1;
        }
        return 0;
      });
      S.panes = new Map(ordered.map(p => [p.id, p]));
      scheduleRender();
      return;
    }
    // The server dropped our backlog because this browser fell behind: refetch,
    // since anything after a drop is untrustworthy.
    if (ev.kind === 'resync') { refresh().catch(() => {}); return; }
    const p = S.panes.get(ev.pane);
    if (!p) { refresh(); return; }        // a pane we don't know yet
    const last = p.events.length ? p.events[p.events.length - 1].seq : (p.seq || 0);
    if (ev.seq <= last) return;                 // already have it
    // A gap means events went missing: refetch rather than derive state from a
    // partial story. Debounced so a burst does not fire one refresh per event.
    if (last && ev.seq > last + 1) {
      if (!S.refreshing) { S.refreshing = true; refresh().catch(() => {}).finally(() => { S.refreshing = false; }); }
      return;
    }
    p.events.push(ev);
    // It just spoke: its age restarts on this browser's clock (paneAge).
    p.idleS = 0; p._idleAt = Date.now();
    // Cap live growth without dropping history just loaded from disk; bounded.
    const cap = Math.min(20000, Math.max(4000, p.events.length - 1));
    if (p.events.length > cap) p.events.splice(0, p.events.length - cap);
    p.seq = ev.seq || p.seq || 0;
    const d = ev.data || {};
    if (ev.kind === 'permission') { p.pending.push(d.requestId); p.state = 'needs-you'; }
    if (ev.kind === 'permission_answered') {
      p.pending = p.pending.filter(x => x !== d.requestId);
      p.state = p.pending.length ? 'needs-you' : 'busy';
    }
    // Mirror the server: an expired request is no longer pending.
    if (ev.kind === 'permission_expired') {
      p.pending = p.pending.filter(x => x !== d.requestId);
      refresh().catch(() => {});          // server owns what the state is now
    }
    if (ev.kind === 'paused') { p.state = 'detached'; p.pending = []; }
    // /clear ended the old conversation server-side (fresh agent session):
    // nothing it was asking is waiting any more.
    if (ev.kind === 'cleared') { p.pending = []; p.state = 'starting'; }
    if (ev.kind === 'user') { p.state = 'busy'; p.turnVia = d.via || null; }
    // A peer message starts a turn just as a human's does.
    if (ev.kind === 'peer') { p.state = 'busy'; p.turnVia = 'peer'; }
    // ask_human: the agent raised (or replaced) its question; a human turn,
    // a close or the agent's death closed it. The server owns both.
    if (ev.kind === 'question') p.question = { text: d.text, at: d.at, turn: d.turn,
                                              id: d.id || null, source: d.source || null };
    if (ev.kind === 'question_cleared') p.question = null;
    if (ev.kind === 'peer_result' && d.delivered === false) refresh().catch(() => {});
    if (ev.kind === 'turn_end') p.state = p.pending.length ? 'needs-you' : 'ready';
    // Next up: the hub sends the whole list on every edit. A stop, pause, /clear,
    // death or held review can empty it in bulk; the snapshot then says what is left.
    if (ev.kind === 'queue') p.queued = d.items || [];
    if ((p.queued || []).length &&
        ['cancelled', 'paused', 'cleared', 'dead', 'resumed', 'note'].includes(ev.kind))
      refresh().catch(() => {});
    if (ev.kind === 'dead') { p.state = 'dead'; p.error = d.reason; p.deadCause = d.cause || null; p.signIn = d.signIn || null; }
    if (ev.kind === 'closed') { p.state = 'dead'; p.error = null; refresh(); }
    if (ev.kind === 'ready') p.state = 'ready';
    // Server-observed state edges (busy→uncertain, detected dead).
    if (ev.kind === 'state' && d.state) p.state = d.state;
    if (ev.kind === 'resumed') { p.state = 'ready'; refresh(); }
    if (ev.kind === 'renamed') p.title = d.title;
    if (ev.kind === 'seat') { p.seat = d.seat || null; p.seatWithheld = null; }
    if (ev.kind === 'config' || ev.kind === 'ready') {
      if (d.model) p.model = d.model;
      if (d.effort) p.effort = d.effort;
      if (d.config) p.config = d.config;
    }
    // The commands event carries only a count; pull the list from state.
    if (ev.kind === 'commands') refresh();
    if (ev.kind === 'note') toast(d.text, true);
    // Own branch: a turn's summary, and the actions that change the entry.
    if (ev.kind === 'worktree' && p.worktree) {
      if (d.summary) p.worktree.summary = d.summary;
      if (d.reviewed) p.worktree.reviewedDigest = d.reviewed;
      // A challenge changed state: pull the record, repaint an open review of it.
      // A challenge or a test run changed state: pull the record, repaint an open review of it.
      if (d.challenge || d.test) refresh().then(() => {
        const dlg = $('#revdlg');
        if (dlg && dlg.open && R.pane === p.id) paintReview();
      }).catch(() => {});
      if (d.commit || d.published || d.discarded) refresh().catch(() => {});
    }
    scheduleRender();
  };
}

/* ── Rigs ────────────────────────────────────────────────────────────────
 * The server does preflight, per-seat work and renders each outcome; this dialog
 * lists, saves, removes and brings rigs up, showing those lines as text. */
const RIG_PROBLEM = new Set(['failed', 'withheld', 'not-restored']);

function rigOutcomeRows(r) {
  const rows = [];
  (r.outcomes || []).forEach((o, i) => {
    const row = el('div', 'rigrow o-' + o.outcome + (RIG_PROBLEM.has(o.outcome) ? ' bad' : ''));
    row.appendChild(el('span', 'pill', o.outcome));
    row.appendChild(el('span', 't', (r.lines || [])[i] || ''));
    rows.push(row);
  });
  return rows;
}

function rigRefusedRows(e) {
  const reasons = (e && e.body && e.body.refused) || [];
  const rows = [el('div', 'rigrow bad', reasons.length
    ? 'Refused — nothing was started:' : ((e && e.message) || 'failed'))];
  for (const why of reasons) rows.push(el('div', 'rigrow bad', '· ' + why));
  return rows;
}

/* Sign in runs the vendor's own login on the hub's machine, which opens the
 * browser there; the hub never sees a URL, code or token. `/login` in the composer
 * is a sign-in only on a Claude pane that died of its login. */
function isLoginCommand(p, text) {
  return String(text || '').trim().toLowerCase() === '/login' && !!p &&
         p.agent === 'claude' && p.state === 'dead' && p.deadCause === 'auth';
}

async function startLogin(from, paneId) {
  try {
    const r = await api('/api/claude/login', paneId ? { from, pane: paneId } : { from });
    toast(r.why, !r.ok);
    await refresh();
    return r;
  } catch (e) {
    toast((e.body && e.body.why) || e.message, true);
    return null;
  }
}

function signInButton(from, paneId) {
  const running = (S.claudeLogin || {}).state === 'running';
  const b = el('button', 'fbtn', running ? 'Signing in…' : 'Sign in');
  b.type = 'button';
  b.disabled = running;
  b.title = 'opens the Claude sign-in in the browser on the hub machine';
  b.onclick = async e => { e.stopPropagation(); await startLogin(from, paneId); };
  return b;
}

/* The same for every other assistant (lane_login.py). */
async function startLaneLogin(lane, from, paneId) {
  if (lane === 'claude') return startLogin(from, paneId);
  try {
    const r = await api('/api/lane/login', paneId ? { lane, from, pane: paneId } : { lane, from });
    toast(r.why, !r.ok);
    await refresh();
  } catch (e) { toast((e.body && e.body.why) || e.message, true); }
}

function laneSignInButton(lane, from, paneId) {
  const l = (S.laneLogins || {})[lane] || {};
  const running = l.state === 'running';
  const b = el('button', 'fbtn', running ? 'Signing in…' : 'Sign in');
  b.type = 'button';
  b.disabled = running;
  b.title = `opens the ${l.label || lane} sign-in in the browser on the hub machine`;
  b.onclick = async e => { e.stopPropagation(); await startLaneLogin(lane, from, paneId); };
  return b;
}

function cancelLoginButton(lane) {
  const b = el('button', 'fbtn', 'Cancel');
  b.type = 'button';
  b.onclick = async e => {
    e.stopPropagation();
    try { await api('/api/lane/login/cancel', { lane }); await refresh(); }
    catch (err) { toast(err.message, true); }
  };
  return b;
}

/* While a sign-in is open, look every 2 s so its end shows at once. The hub
 * ends every sign-in at its own limit, so this ends too. */
let loginTimer = null;
function followLogins() {
  clearTimeout(loginTimer);
  if ((S.repair || {}).state !== 'running' &&
      !Object.values(S.laneLogins || {}).some(l => l.state === 'running')) return;
  loginTimer = setTimeout(async () => {
    try { await refresh(); } catch { followLogins(); }   // refresh() re-arms it
  }, 2000);
}

/* One assistant's line in Settings, Sign-ins. "Saved" is only what the hub can
 * see on disk; whether the vendor still accepts it shows on first use. */
function loginStatus(lane, l) {
  if (l.installed === false) return 'not installed here';
  if (l.state === 'running') return l.why;
  if (['check-status', 'gave-up'].includes(l.state)) return loginLine(l);
  const ca = S.claudeAuth || {};
  if (lane === 'claude' && ca.why) return ca.why;
  if (lane === 'claude' && ca.ok && ca.hoursLeft)
    return `signed in; good for ${Math.max(1, Math.round(ca.hoursLeft / 24))} more days`;
  if (l.state === 'signed-in') return 'signed in just now';
  if (l.saved === false) return 'not signed in';
  if (l.saved) return 'a sign-in is saved on this machine';
  return 'its sign-in cannot be checked from here';
}

function loginRow(lane, l) {
  const row = el('div', 'schedrow' + (l.saved === false && l.state !== 'running' ? ' bad' : ''));
  const t = el('div', 'txt');
  t.append(el('div', 't', l.label || lane), el('div', 's', loginStatus(lane, l)));
  if (l.state === 'running') {
    const h = t.appendChild(el('div', 's dim', 'no tab? '));
    const c = h.appendChild(el('button', 'linkbtn', 'copy the terminal command'));
    c.type = 'button';
    c.onclick = async () => {
      try { await navigator.clipboard.writeText(l.command); toast('copied'); }
      catch { toast(l.command); }
    };
  }
  row.appendChild(t);
  if (l.installed === false) return row;
  const b = laneSignInButton(lane, 'settings');
  if (l.saved && l.state !== 'running') b.textContent = 'Sign in again';
  row.appendChild(b);
  if (l.state === 'running') row.appendChild(cancelLoginButton(lane));
  return row;
}

function renderLogins() {
  const dlg = $('#logindlg');
  if (!dlg || !dlg.open) return;
  $('#login-list').replaceChildren(
    ...Object.entries(S.laneLogins || {}).map(([k, l]) => loginRow(k, l)));
}

function wireLogins() {
  const b = $('#loginsbtn'), dlg = $('#logindlg');
  if (!b || !dlg) return;
  b.onclick = async () => {
    if (!dlg.open) dlg.showModal();
    renderLogins();
    try { await refresh(); } catch (e) { toast(e.message, true); }
  };
}

/* One line about the last sign-in, or '' when there is nothing to say. */
function loginLine(cl) {
  if (!cl || !cl.state || cl.state === 'idle') return '';
  if (cl.state === 'cancelled') return '';
  const what = { 'running': 'sign-in open', 'signed-in': 'signed in',
                 'check-status': 'sign-in unclear', 'closed': 'sign-in window closed',
                 'gave-up': 'stopped watching the sign-in' }[cl.state] || cl.state;
  return cl.why ? `${what}: ${cl.why}` : what;
}

/* Forecasts what Save would write and what Up would refuse, mirroring the server's
 * rigs.save / rigs.preflight. Advisory only: the server's preflight decides. */
function rigSaveHint(panes) {
  const seated = panes.filter(p => p.seat).map(p => '@' + p.seat);
  const unseated = panes.length - seated.length;
  if (!seated.length) return { disabled: true,
    text: 'Nothing to save: no pane has a seat. Give a pane a seat first: click its @ pill.' };
  const n = seated.length;
  return { disabled: false,
    text: `Saves ${n} seated pane${n === 1 ? '' : 's'} (${seated.join(' ')})`
      + (unseated ? `; ${unseated} unseated ${unseated === 1 ? 'is' : 'are'} not saved` : '') };
}

function rigLiveSeats(seats, panes) {
  return (seats || []).filter(seat => panes.some(p =>
    p.seat === seat && p.state !== 'dead' && p.state !== 'detached'));
}

function rigLiveText(live) {
  if (!live.length) return '';
  return `Up will refuse: ${live.map(s => '@' + s).join(' ')} ${live.length === 1 ? 'is' : 'are'} live`;
}

// The list's rows, so a pane changing state re-marks them without a rebuild
// (a rebuild would reset a half-armed Remove or an Up in flight).
let RIG_ROWS = [];

function rigRefreshHints() {
  const dlg = $('#rigdlg');
  if (!dlg || !dlg.open) return;
  const panes = [...S.panes.values()];
  const h = rigSaveHint(panes);
  $('#rig-savehint').textContent = h.text;
  $('#rig-save').disabled = h.disabled;
  for (const { seats, warn } of RIG_ROWS) warn.textContent = rigLiveText(rigLiveSeats(seats, panes));
}

async function renderRigList() {
  const list = $('#rig-list');
  let d;
  try { d = await api('/api/session/rigs'); }
  catch (e) { list.replaceChildren(el('div', 'hint err', e.message)); return; }
  const panes = [...S.panes.values()];
  RIG_ROWS = [];
  const rows = (d.rigs || []).map(r => {
    const row = el('div', 'rigrow');
    row.appendChild(el('span', 't', r.name));
    row.appendChild(el('span', 'hint', r.error ? 'unreadable: ' + r.error
      : (r.seats || []).map(s => '@' + s).join(' ')));
    const warn = el('span', 'rigwarn', r.error ? '' : rigLiveText(rigLiveSeats(r.seats, panes)));
    row.appendChild(warn);
    if (!r.error) RIG_ROWS.push({ seats: r.seats || [], warn });
    // Up stays enabled with a live seat: the server says no, with every reason.
    const up = el('button', 'btn go', 'Up');
    up.type = 'button'; up.disabled = !!r.error;
    up.onclick = () => rigUp(r.name, up);
    const rm = el('button', 'btn', 'Remove');
    rm.type = 'button';
    // Two clicks: a removed rig is a file gone, and there is no undo.
    rm.onclick = async () => {
      if (!rm.dataset.armed) { rm.dataset.armed = '1'; rm.textContent = 'Remove — sure?'; return; }
      try { await api('/api/session/rigs/rm', { name: r.name }); }
      catch (e) { $('#rig-error').textContent = e.message; }
      renderRigList();
    };
    row.appendChild(up); row.appendChild(rm);
    return row;
  });
  list.replaceChildren(...(rows.length ? rows
    : [el('div', 'hint', 'No rigs saved yet. Seat some panes, then save them here.')]));
}

async function rigUp(name, btn) {
  const out = $('#rig-out');
  if (btn) btn.disabled = true;
  out.replaceChildren(el('div', 'hint', `Bringing up ${name}… each seat may take a handshake. ` +
    'Seats start minimized; one that needs you comes back on its own.'));
  try {
    const r = await api('/api/session/rigs/up', { name });
    out.replaceChildren(el('div', 'hint', `rig ${name}:`), ...rigOutcomeRows(r));
    refresh();
  } catch (e) {
    out.replaceChildren(...rigRefusedRows(e));
  } finally {
    if (btn) btn.disabled = false;
  }
}

function openRigs() {
  $('#rig-error').textContent = '';
  $('#rig-out').replaceChildren();
  $('#rig-name').value = '';
  $('#rig-replace').checked = false;
  RIG_ROWS = [];
  renderRigList();
  $('#rigdlg').showModal();
  rigRefreshHints();
}

function wireRigDialog() {
  if (!$('#rigdlg')) return;
  $('#rig-save').onclick = async () => {
    const name = ($('#rig-name').value || '').trim();
    try {
      const r = await api('/api/session/rigs/save', { name, replace: $('#rig-replace').checked });
      $('#rig-error').textContent = '';
      $('#rig-out').replaceChildren(el('div', 'hint',
        `saved ${r.name}: ` + r.seats.map(s => '@' + s).join(' ')));
      renderRigList();
    } catch (e) { $('#rig-error').textContent = e.message; }
  };
  const b = $('#rigsbtn');
  if (b) b.onclick = () => { const n = $('#newdlg'); if (n && n.open) n.close(); openRigs(); };
}

/* ── Modules ─────────────────────────────────────────────────────────────
 * A module's view is typed blocks (docs/finops-module-plan.md §4.5), rendered
 * here with createElement and textContent only. The hub validated the snapshot;
 * this side checks again and trusts nothing: a module string never reaches a
 * class name, a style, an attribute name or markup. Kind and level reach the
 * page only through the fixed tables below. Pure down to openModule (Node
 * selftest: selftest_modules.mjs). */

/* A module value as display text: strings and numbers only, capped. */
function modText(v, max) {
  let s = typeof v === 'string' ? v
    : (typeof v === 'number' && Number.isFinite(v)) || typeof v === 'boolean' ? String(v) : '';
  if (s.length > max) s = s.slice(0, max) + '…';
  return s;
}

/* kind -> [fixed class, the word shown]. Anything else is unknown. */
function modKindClass(kind) {
  const K = new Map([['billed', 'mk-billed'], ['vendor', 'mk-vendor'],
    ['declared', 'mk-declared'], ['list', 'mk-list'], ['estimate', 'mk-estimate'],
    ['unknown', 'mk-unknown']]);
  return K.has(kind) ? [K.get(kind), kind] : ['mk-unknown', 'unknown'];
}

/* level -> fixed class. Anything else is info. */
function modLevelClass(level) {
  const L = new Map([['ok', 'ml-ok'], ['info', 'ml-info'], ['warn', 'ml-warn'], ['bad', 'ml-bad']]);
  return L.has(level) ? L.get(level) : 'ml-info';
}

/* A finite number clamped to 0..100; anything else is 0. */
function modClampPct(p) {
  if (typeof p !== 'number' || !Number.isFinite(p)) return 0;
  return Math.min(100, Math.max(0, p));
}

/* The href a link block may carry, or null to show it as text. Only a URL
 * written as https://host with no userinfo: `https:alert(1)` parses to a host
 * of "alert(1)", so the literal "https://" prefix is required too, and
 * whitespace, control characters and backslashes are refused before parsing. */
function modSafeLink(url) {
  if (typeof url !== 'string' || url.length > 2048) return null;
  if (!/^https:\/\//i.test(url) || /[\s\\\u0000-\u001f\u007f]/.test(url)) return null;
  const authority = url.slice(8).split(/[/?#]/, 1)[0];
  if (!authority || authority.includes('@')) return null;
  let u;
  try { u = new URL(url); } catch { return null; }
  if (u.protocol !== 'https:' || !u.hostname || u.username || u.password) return null;
  return u.href;
}

/* "12 more rows not shown" from a block's or snapshot's `dropped`/`truncated`. */
function modDroppedLines(d) {
  const out = [];
  if (!d || typeof d !== 'object') return out;
  for (const k of ['blocks', 'items', 'rows', 'columns']) {
    const n = d[k];
    if (typeof n === 'number' && Number.isInteger(n) && n > 0) {
      out.push(`${n} more ${n === 1 ? k.slice(0, -1) : k} not shown`);
    }
  }
  return out;
}

/* One block. Bounds repeat the hub's (§4.5) so a client never trusts them. */
function modBlock(b) {
  const LABEL = 200, CELL = 500, TILES = 24, ROWS = 200, COLS = 12;
  const lines = (node, d) => {
    for (const t of modDroppedLines(d)) node.appendChild(el('div', 'modline', t));
  };
  if (!b || typeof b !== 'object' || Array.isArray(b)) {
    return el('div', 'modunsupported', 'unsupported block');
  }
  const extra = {};
  const add = (k, n) => {
    const had = b.dropped && typeof b.dropped === 'object' ? b.dropped[k] : 0;
    if (n > 0) extra[k] = n + (Number.isInteger(had) && had > 0 ? had : 0);
  };
  if (b.type === 'tiles') {
    const box = el('div', 'modblock');
    const grid = el('div', 'modtiles');
    const items = Array.isArray(b.items) ? b.items : [];
    for (const it of items.slice(0, TILES)) {
      const t = it && typeof it === 'object' ? it : {};
      const [kc, kw] = modKindClass(t.kind);
      const tile = el('div', 'modtile ' + kc + ' ' + modLevelClass(t.level));
      tile.appendChild(el('span', 'modlabel', modText(t.label, LABEL)));
      tile.appendChild(el('span', 'modvalue', modText(t.value, CELL)));
      tile.appendChild(el('span', 'modkind', kw));
      const note = modText(t.note, CELL);
      if (note) tile.appendChild(el('span', 'modnote', note));
      const fresh = modText(t.fresh_at, LABEL);
      if (fresh) tile.appendChild(el('span', 'modnote', 'as of ' + fresh));
      grid.appendChild(tile);
    }
    box.appendChild(grid);
    add('items', items.length - TILES);
    lines(box, Object.assign({}, b.dropped, extra));
    return box;
  }
  if (b.type === 'meter') {
    const [kc, kw] = modKindClass(b.kind);
    const box = el('div', 'modblock modmeter ' + kc);
    box.appendChild(el('span', 'modlabel', modText(b.label, LABEL)));
    const pct = modClampPct(b.pct);
    const bar = el('div', 'modbar');
    const m = document.createElement('meter');
    m.min = 0; m.max = 100; m.value = pct;
    bar.appendChild(m);
    bar.appendChild(el('span', 'modpct', `${Math.round(pct)}%`));
    bar.appendChild(el('span', 'modkind', kw));
    box.appendChild(bar);
    const note = modText(b.note, CELL);
    if (note) box.appendChild(el('span', 'modnote', note));
    lines(box, b.dropped);
    return box;
  }
  if (b.type === 'table') {
    const box = el('div', 'modblock modtable');
    const title = modText(b.title, LABEL);
    if (title) box.appendChild(el('div', 'modtitle', title));
    const cols = Array.isArray(b.columns) ? b.columns : [];
    const rows = Array.isArray(b.rows) ? b.rows : [];
    const width = Math.min(COLS, Math.max(cols.length,
      ...rows.slice(0, ROWS).map(r => (Array.isArray(r) ? r.length : 0)), 0));
    const table = document.createElement('table');
    if (cols.length) {
      const tr = document.createElement('tr');
      for (const c of cols.slice(0, COLS)) tr.appendChild(el('th', '', modText(c, LABEL)));
      const thead = document.createElement('thead');
      thead.appendChild(tr);
      table.appendChild(thead);
    }
    const tbody = document.createElement('tbody');
    for (const r of rows.slice(0, ROWS)) {
      const tr = document.createElement('tr');
      const cells = Array.isArray(r) ? r : [];
      for (let i = 0; i < width; i++) tr.appendChild(el('td', '', modText(cells[i], CELL)));
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    box.appendChild(table);
    const wide = Math.max(cols.length,
      ...rows.slice(0, ROWS).map(r => (Array.isArray(r) ? r.length : 0)), 0);
    add('rows', rows.length - ROWS);
    add('columns', wide - COLS);
    lines(box, Object.assign({}, b.dropped, extra));
    return box;
  }
  if (b.type === 'note') {
    const box = el('div', 'modblock');
    box.appendChild(el('p', 'modnote', modText(b.text, CELL)));
    lines(box, b.dropped);
    return box;
  }
  if (b.type === 'link') {
    const box = el('div', 'modblock');
    const href = modSafeLink(b.url);
    const label = modText(b.label, LABEL);
    if (href) {
      const a = el('a', 'modlink', label || href);
      a.href = href;
      a.rel = 'noopener noreferrer';
      a.target = '_blank';
      box.appendChild(a);
    } else {
      // Not a link: the label and the address, both as text.
      const url = modText(b.url, CELL);
      box.appendChild(el('span', 'modlink', label && url ? `${label}: ${url}` : label || url));
    }
    lines(box, b.dropped);
    return box;
  }
  const was = b.type === 'unsupported' ? b.was : b.type;
  const name = modText(was, 60);
  return el('div', 'modunsupported', name ? `unsupported block: ${name}` : 'unsupported block');
}

/* The blocks of a snapshot's view, in order, at most 50. */
function renderModuleView(view) {
  const BLOCKS = 50;
  const box = el('div', 'modview');
  const blocks = Array.isArray(view) ? view : [];
  for (const b of blocks.slice(0, BLOCKS)) box.appendChild(modBlock(b));
  if (blocks.length > BLOCKS) {
    for (const t of modDroppedLines({ blocks: blocks.length - BLOCKS })) {
      box.appendChild(el('div', 'modline', t));
    }
  }
  return box;
}

/* A whole snapshot: its error, its progress, its view, and what the hub cut. */
function renderModuleSnapshot(snap) {
  const box = el('div', 'modview');
  if (!snap || typeof snap !== 'object') {
    box.appendChild(el('div', 'modline', 'No snapshot yet: the module has not reported.'));
    return box;
  }
  const err = modText(snap.error, 500);
  if (err) box.appendChild(el('div', 'modline bad', 'error: ' + err));
  else if (snap.ok === false) box.appendChild(el('div', 'modline bad', 'the last run failed'));
  const p = snap.progress;
  if (p && typeof p === 'object') {
    const parts = [modText(p.phase, 200) || 'working'];
    if (typeof p.done_pct === 'number' && Number.isFinite(p.done_pct)) {
      parts.push(`${Math.round(modClampPct(p.done_pct))}%`);
    }
    const note = modText(p.note, 500);
    if (note) parts.push(note);
    box.appendChild(el('div', 'modline warn', parts.join(' · ')));
  }
  const gen = modText(snap.generated_at, 200);
  if (gen) box.appendChild(el('div', 'modline', 'generated ' + gen));
  box.appendChild(renderModuleView(snap.view));
  for (const t of modDroppedLines(snap.truncated)) box.appendChild(el('div', 'modline warn', t));
  return box;
}

/* The badges above a module's view: unsandboxed, disabled, failing, its state. */
function moduleFace(m) {
  const out = [];
  if (!m || typeof m !== 'object') return out;
  if (m.sandboxed === false) out.push(el('span', 'modbadge warn', 'unsandboxed'));
  const state = modText(m.state, 40);
  if (m.enabled === false || state === 'disabled') {
    out.push(el('span', 'modbadge', 'disabled'));
  } else if (state === 'failing') {
    const why = modText(m.error, 500);
    out.push(el('span', 'modbadge bad', why ? 'failing: ' + why : 'failing'));
  } else if (state === 'unacknowledged') {
    out.push(el('span', 'modbadge warn', 'not run: unsandboxed, awaiting acknowledgement'));
  } else if (state === 'never-run') {
    out.push(el('span', 'modbadge', 'not run yet'));
  } else if (state === 'running') {
    out.push(el('span', 'modbadge', 'running'));
  } else if (state === 'ok') {
    out.push(el('span', 'modbadge ok', 'ok'));
  } else if (state) {
    out.push(el('span', 'modbadge', state));
  }
  return out;
}

/* "last run 7 Oct, 18:00" from an ISO time, or the honest absence. */
function moduleWhen(iso) {
  if (typeof iso !== 'string' || !iso) return 'never run';
  const t = new Date(iso);
  return Number.isNaN(t.getTime()) ? 'last run: unknown time' : 'last run ' + t.toLocaleString();
}

/* ⌘K rows for Settings: label, the button it presses, extra words it answers
 * to, and the feature (features.py) that must be on for it to show. */
const PAL_SETTINGS = [
  { label: 'Settings', btn: '#setbtn', also: 'preferences options' },
  { label: 'Features — switch them off and on', btn: '#featbtn', also: 'toggle modules' },
  { label: 'Scheduled jobs', btn: '#schedbtn', also: 'later schedule cron', feat: 'schedule' },
  { label: 'Other hubs', btn: '#hubsbtn', also: 'peers machines' },
  { label: 'This was annoying', btn: '#annoybtn', also: 'friction complain feedback', feat: 'friction' },
  { label: 'What gets in the way', btn: '#fricbtn', also: 'friction report annoying', feat: 'friction' },
  { label: 'Sign-ins', btn: '#loginsbtn', also: 'login relogin account claude chatgpt codex grok gemini' },
  { label: 'Security keys', btn: '#seckeysbtn', also: 'yubikey passkey' },
  { label: 'Alerts on this device', btn: '#pushbtn', also: 'notifications push' },
  { label: 'Send a test alert', btn: '#pushtestbtn', also: 'notifications push' },
  { label: 'Keyboard shortcuts', btn: '#keysbtn', also: 'keys help' },
  { label: 'Cross-feed answers between panes', btn: '#crossfeed', also: 'crossfeed share' },
];

// The open module dialog. The ⌘K list lives in PAL.modules.
const MOD = { open: null, timer: null };

/* The enabled modules as ⌘K rows' plain strings. An older hub has no
 * /api/modules: the list is empty and nothing is said. True when it changed. */
async function loadModules() {
  const before = (PAL.modules || []).map(m => m.name + '\t' + m.title).join('\n');
  let d;
  try { d = await api('/api/modules'); } catch { d = {}; }
  // The rail's notices ride along, so an idle tab drops expired cards.
  if ('notices' in d) {
    const before = JSON.stringify(S.moduleNotices || null);
    S.moduleNotices = d.notices || null;
    if (JSON.stringify(S.moduleNotices) !== before) scheduleRender();
  }
  PAL.modules = (Array.isArray(d.modules) ? d.modules : [])
    .filter(m => m && typeof m.name === 'string' && m.name && m.enabled === true)
    .slice(0, 50)
    .map(m => ({ name: modText(m.name, 64), title: modText(m.title, 200) || modText(m.name, 64),
                 summary: modText(m.summary, 200) }));
  return PAL.modules.map(m => m.name + '\t' + m.title).join('\n') !== before;
}

async function renderModule(name) {
  if (MOD.open !== name) return;
  let m;
  try { m = await api('/api/module/' + encodeURIComponent(name)); }
  catch (e) {
    if (MOD.open !== name) return;
    $('#mod-error').textContent = e.status === 404 ? 'This module is not installed or not enabled.' : e.message;
    return;
  }
  if (MOD.open !== name) return;
  $('#mod-title').textContent = modText(m.title, 200) || name;
  $('#mod-face').replaceChildren(...moduleFace(m));
  $('#mod-when').textContent = moduleWhen(m.last_run_at);
  $('#mod-view').replaceChildren(renderModuleSnapshot(m.snapshot));
}

function openModule(name) {
  MOD.open = name;
  clearTimeout(MOD.timer);
  const known = (PAL.modules || []).find(m => m.name === name);
  $('#mod-title').textContent = (known && known.title) || name;
  $('#mod-face').replaceChildren();
  $('#mod-when').textContent = '';
  $('#mod-error').textContent = '';
  $('#mod-view').replaceChildren(el('div', 'modline', 'Loading…'));
  $('#mod-refresh').disabled = false;
  $('#moddlg').showModal();
  renderModule(name);
}

async function refreshModule() {
  const name = MOD.open;
  if (!name) return;
  const btn = $('#mod-refresh');
  btn.disabled = true;
  try {
    await api('/api/module/' + encodeURIComponent(name) + '/refresh', {});
    $('#mod-error').textContent = '';
    $('#mod-when').textContent = 'refresh queued…';
    clearTimeout(MOD.timer);
    // The run takes a moment; look again, then once more for a slow one.
    MOD.timer = setTimeout(async () => {
      await renderModule(name);
      MOD.timer = setTimeout(() => renderModule(name), 4000);
    }, 1500);
  } catch (e) {
    $('#mod-error').textContent = e.status === 429
      ? (e.message && !/^429 /.test(e.message) ? e.message : 'A run is already queued; try again shortly.')
      : e.message;
  } finally {
    setTimeout(() => { if (MOD.open === name) btn.disabled = false; }, 1500);
  }
}

function wireModuleDialog() {
  const dlg = $('#moddlg');
  if (!dlg) return;
  $('#mod-refresh').onclick = refreshModule;
  dlg.addEventListener('close', () => { MOD.open = null; clearTimeout(MOD.timer); });
  loadModules();
  // Module notices expire on the hub's clock (plan §4.7); a tab nobody
  // touches still asks once a minute, so a card never outlives its rule.
  setInterval(() => { if (!document.hidden) loadModules().catch(() => {}); }, NOTICE_POLL_MS);
}
const NOTICE_POLL_MS = 60000;

/* ── new-conversation dialog ─────────────────────────────────────────── */
// Posture descriptions, matching the agent's own configOptions wording.
const HINTS = {
  strict: 'Prompts on dangerous operations. Most approvals land in your rail.',
  edits: 'File edits apply without asking; commands and network still ask.',
  auto: 'A classifier approves or denies routine prompts, and escalates what it will not approve. Fewer interruptions, not none.'
};
function wireDialog() {
  const dlg = $('#newdlg');
  // Roles are fetched each time the dialog opens; a role with a lane selects it.
  const fillRoles = async () => {
    const sel = $('#f-role'), hint = $('#rolehint');
    let d = { roles: [] };
    try { d = await api('/api/session/roles'); } catch (e) { /* no roles */ }
    S.roles = d.roles || [];
    sel.replaceChildren(el('option', null, 'None'));
    sel.firstChild.value = '';
    for (const r of S.roles) {
      const o = el('option', null, r.error ? `${r.id} (broken)` : `${r.id} — ${r.description}`);
      o.value = r.error ? '' : r.id;
      o.disabled = !!r.error;
      o.title = r.error || '';
      sel.appendChild(o);
    }
    hint.textContent = S.roles.length ? '' : `no roles yet — add them in ${d.dir || 'the roles folder'}`;
  };
  $('#f-role').onchange = () => {
    const r = (S.roles || []).find(x => x.id === $('#f-role').value);
    $('#rolehint').textContent = r ? `${r.data_class} · with a task, its instructions are sent ` +
      `ahead of it; without one they go into the composer, unsent` : '';
    if (r && r.lane && [...$('#f-agent').options].some(o => o.value === r.lane)) {
      $('#f-agent').value = r.lane;
      $('#f-agent').dispatchEvent(new Event('change'));
    }
  };
  $('#new').onclick = () => {
    // Machine: this one, or a paired hub that lets this one drive it
    // (drive_remote.py). A remote machine's lanes, models and folders are its own.
    let hosts = S.remoteHosts || [];
    const msel = $('#f-machine');
    const fillMachines = () => {
      const keep = msel.value;
      msel.innerHTML = '';
      const here = el('option', null, 'This machine'); here.value = '';
      msel.appendChild(here);
      for (const h of hosts) {
        const o = el('option', null, h.up ? h.name : `${h.name} — not reachable`);
        o.value = h.peer; o.disabled = !h.up;
        msel.appendChild(o);
      }
      $('#machinerow').className = hosts.length ? '' : 'hide';
      msel.value = hosts.some(h => h.peer === keep && h.up) ? keep : '';
    };
    fillMachines();
    // A pairing or a link that came up after this page loaded: ask the hub
    // now, and add the machines without disturbing a choice already made.
    api('/api/state?full=1').then(d => {
      if (!('remoteHosts' in d)) return;
      S.remoteHosts = d.remoteHosts || [];
      hosts = S.remoteHosts;
      if (dlg.open) fillMachines();
    }).catch(() => {});
    const remoteHost = () => hosts.find(h => h.peer === msel.value) || null;
    dlg._remoteHost = remoteHost;
    const remoteLanes = () => ((remoteHost() || {}).lanes || {}).lanes || [];
    // Agents in a GROUP collapse to one entry. `group:<id>` is a UI-only sentinel,
    // resolved to the real lane key from the host picker before submit.
    const groups = S.agentGroups || {};
    const sel = $('#f-agent');
    const fillAgents = () => {
    sel.innerHTML = '';
    if (remoteHost()) {
      for (const a of remoteLanes()) {
        const o = el('option', null, a.available ? a.label : `${a.label} — ${a.why}`);
        o.value = a.key; o.disabled = !a.available;
        sel.appendChild(o);
      }
      const live = [...sel.options].find(o => !o.disabled);
      if (live) sel.value = live.value;
      return;
    }
    const seen = new Set();
    for (const a of S.agents) {
      if (a.group) {
        if (seen.has(a.group)) continue;      // one entry for the whole family
        seen.add(a.group);
        const g = groups[a.group] || {};
        const members = S.agents.filter(x => x.group === a.group);
        const live = members.filter(x => x.available).length;
        // A group is offerable if ANY member is: the sub-picker greys the rest
        // individually, each with its own reason.
        const o = el('option', null,
                     `${g.label || a.group} (${live})`);
        o.value = `group:${a.group}`; o.disabled = live === 0;
        sel.appendChild(o);
        continue;
      }
      const o = el('option', null, a.available ? a.label : `${a.label} — ${a.why}`);
      o.value = a.key; o.disabled = !a.available;
      sel.appendChild(o);
    }
    const firstOpt = [...(sel.options || [])].find(o => !o.disabled);
    if (firstOpt) sel.value = firstOpt.value;
    };
    fillAgents();
    // The group's members, each greyed with its own reason when unavailable.
    const fillHost = () => {
      const v = $('#f-agent').value;
      const gid = !remoteHost() && v.startsWith('group:') ? v.slice(6) : null;
      const row = $('#hostrow'), node = $('#f-host'), hint = $('#hosthint');
      if (!gid) { row.className = 'hide'; hint.textContent = ''; return; }
      row.className = '';
      hint.textContent = (groups[gid] || {}).hint || '';
      node.innerHTML = '';
      for (const m of S.agents.filter(x => x.group === gid)) {
        const o = el('option', null,
                     m.available ? (m.memberLabel || m.key)
                                 : `${m.memberLabel || m.key} — ${m.why}`);
        o.value = m.key; o.disabled = !m.available;
        node.appendChild(o);
      }
      // Land on a member that can actually start, not just the first one.
      const firstLive = S.agents.find(x => x.group === gid && x.available);
      if (firstLive) node.value = firstLive.key;
    };
    // The real lane key behind whatever the two pickers currently show.
    const chosenAgent = () => {
      const v = $('#f-agent').value;
      return !remoteHost() && v.startsWith('group:') ? $('#f-host').value : v;
    };
    dlg._chosenAgent = chosenAgent;   // the close handler submits this, not #f-agent
    const si = $('#signinrow');
    if (si) {
      si.replaceChildren();
      for (const a of S.agents.filter(x => x.signIn)) {
        const line = si.appendChild(el('span', 'signinline'));
        line.appendChild(el('span', null,
          a.key === 'claude' ? `${a.label}: ${a.why} ` : `${a.label}: not signed in `));
        line.appendChild(a.key === 'claude' ? signInButton('picker')
                                            : laneSignInButton(a.key, 'picker'));
      }
      for (const a of S.agents.filter(x => x.repair)) {
        const line = si.appendChild(el('span', 'signinline'));
        line.append(el('span', null, `${a.label}: a part is missing `), repairButton(a.key));
      }
    }
    // The folder field and its suggestions follow the machine.
    const fillCwd = () => {
      const h = remoteHost();
      $('#f-cwd').value = h ? ((h.home || {}).defaultCwd || '~')
                            : (S.lastCwd || S.defaultCwd || '~');
      // Directory suggestions; the input stays free text.
      const dl = $('#cwdlist'); dl.innerHTML = '';
      for (const d of (h ? (h.home || {}).suggestions : S.cwdSuggestions) || []) {
        const o = document.createElement('option'); o.value = d;
        dl.appendChild(o);
      }
      $('#machinehint').textContent = h
        ? `runs on ${h.name} as you, in a folder under its home; own branch, ` +
          `roles and scheduling are not available there yet`
        : '';
      $('#f-role').disabled = !!h;
      $('#f-when').disabled = !!h;
    };
    fillCwd();
    // Model/effort options come from the server's catalog for the selected agent,
    // so they work with nothing running.
    // `wants` (first fill only) seeds the pickers from the pane being copied;
    // later fills keep whatever is selected.
    const fillCfg = wants => {
      const lane = remoteHost() ? remoteLanes().find(x => x.key === chosenAgent()) : null;
      const cat = (remoteHost() ? (lane || {}).catalog : (S.catalog || {})[chosenAgent()]) || {};
      for (const [sel, cid, hintSel] of
           [['#f-model', 'model', '#modelhint'], ['#f-effort', 'effort', '#efforthint']]) {
        const node = $(sel), hint = $(hintSel), label = node.closest('label');
        const want = wants && wants[cid] ? wants[cid] : node.value;
        node.innerHTML = '';
        const entry = catEntry(cat, cid) || {};
        const opts = entry.options || [];
        if (!opts.length && entry.value) {
          // The agent runs one fixed model: name it instead of a disabled picker.
          label.style.display = 'none';
          hint.textContent = `${entry.name || cid}: ${entry.value} — set by ` +
            `the agent, not choosable here.`;
        } else if (!opts.length) {
          // Never seen this agent's list: offer only the agent's default.
          label.style.display = '';
          hint.textContent = '';
          const o = el('option', null, 'Default (agent decides)'); o.value = '';
          node.appendChild(o); node.disabled = true;
        } else {
          label.style.display = '';
          hint.textContent = '';
          node.disabled = false;
          // Add an explicit "agent decides" entry unless the list has its own
          // default; otherwise pressing Start would submit the first option.
          const hasOwnDefault = opts.some(o => /^default\b/i.test(o.name || ''));
          if (!hasOwnDefault) {
            const def = el('option', null, 'Default (agent decides)'); def.value = '';
            node.appendChild(def);
          }
          for (const o of opts) {
            const n = el('option', null, o.name || o.value); n.value = o.value;
            node.appendChild(n);
          }
          // A copied pane's value the list does not name (a full model id) is
          // still offered, so it is what Start sends rather than silently blank.
          if (want && !opts.some(o => o.value === want)) {
            const n = el('option', null, want); n.value = want; node.appendChild(n);
          }
          node.value = want || '';
        }
      }
    };
    // Do not offer a posture Corral cannot impose (only lanes launched through a
    // CLAUDE_CONFIG_DIR obey it).
    const fillPosture = () => {
      const a = (remoteHost() ? remoteLanes() : S.agents)
        .find(x => x.key === chosenAgent()) || {};
      const sel = $('#f-posture'), hint = $('#posturehint');
      if (a.postureEnforced === false) {
        sel.disabled = true;
        // Blank it, not just grey it: the close handler reads `.value`, and empty
        // means the lane's own default (the key is then omitted).
        sel.value = '';
        hint.textContent = `${a.label} manages its own permissions — Corral ` +
                           `cannot set this, and will not pretend it did.`;
      } else {
        sel.disabled = false;
        sel.value = localStorage.getItem('corral.posture') || 'auto';
        hint.textContent = HINTS[sel.value];
      }
    };
    // Own branch is probed on this machine's disk: never for a remote one.
    const probe = ms => {
      if (remoteHost()) { dlg._wt = { show: false }; paintWtRow(dlg._wt); return; }
      wtProbeSoon(dlg, ms);
    };
    // Order matters: fillHost resolves which lane the other two describe.
    $('#f-agent').onchange = () => { fillHost(); fillCfg(); fillPosture(); probe(0); };
    // Switching host changes the lane, so model and posture follow it.
    $('#f-host').onchange = () => { fillCfg(); fillPosture(); probe(0); };
    // Switching machine changes everything the dialog offers.
    msel.onchange = () => { fillAgents(); fillCwd(); fillHost(); fillCfg(); fillPosture(); probe(0); };
    // Own branch: the row follows the folder (debounced) and the lane.
    dlg._wt = { show: false };
    paintWtRow(dlg._wt);
    $('#f-cwd').oninput = () => probe(300);
    $('#f-wt').onchange = paintRae;
    $('#f-rae').onchange = raeSyncPosture;
    // Match the pane you are using: lane, model, effort, folder, permissions.
    const nd = remoteHost() ? null : newDefaults(keyPane(), [...S.panes.values()]);
    const ndLane = nd && S.agents.find(a => a.key === nd.agent && a.available);
    if (ndLane) {
      const v = ndLane.group ? `group:${ndLane.group}` : ndLane.key;
      if ([...sel.options].some(o => o.value === v && !o.disabled)) sel.value = v;
      if (nd.cwd) $('#f-cwd').value = nd.cwd;
    }
    probe(0);
    fillHost();
    if (ndLane && ndLane.group) $('#f-host').value = ndLane.key;
    const copied = ndLane && chosenAgent() === ndLane.key;
    fillCfg(copied ? nd : null);
    fillPosture();
    const psel = $('#f-posture');
    if (copied && nd.posture && !psel.disabled &&
        [...psel.options].some(o => o.value === nd.posture)) {
      psel.value = nd.posture;
      $('#posturehint').textContent = HINTS[nd.posture] || '';
    }
    $('#newfrom').textContent = copied ? `settings from “${nd.from}”` : '';
    fillRoles();
    $('#f-quick').checked = !!dlg._quickSet; dlg._quickSet = false;
    $('#quickhint').textContent = 'now: ' + quickLabel();
    paintCfgSummary();
    dlg.showModal();
    // Task first: the cursor starts where the work is described.
    requestAnimationFrame(() => $('#f-task').focus());
  };
  // The folded settings say what they are, live, so nothing hides behind them.
  dlg.addEventListener('input', paintCfgSummary);
  dlg.addEventListener('change', paintCfgSummary);
  // ⌘/Ctrl+Enter in the task or its finish line is Start.
  for (const id of ['#f-task', '#f-done']) {
    $(id).addEventListener('keydown', e => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); $('#f-go').click(); }
    });
  }
  $('#f-posture').onchange = e => {
    $('#posturehint').textContent = HINTS[e.target.value];
    if (!raeAfterPosture($('#f-rae').checked, e.target.value)) $('#f-rae').checked = false;
  };
  // With a Later time set, Start arms the conversation via schedule/add instead
  // of opening it.
  dlg.addEventListener('close', async () => {
    if (dlg.returnValue !== 'ok') return;
    const cwd = $('#f-cwd').value.trim();
    // Remember the posture only when it was a choice, not a blanked control.
    const posture = $('#f-posture').disabled ? '' : $('#f-posture').value;
    if (posture) localStorage.setItem('corral.posture', posture);
    const common = { agent: dlg._chosenAgent(), cwd,
                     model: $('#f-model').value, effort: $('#f-effort').value,
                     role: featOn('rigs') ? $('#f-role').value : '' };
    const task = $('#f-task').value.trim(), doneWhen = $('#f-done').value.trim();
    if (task) { common.task = task; if (doneWhen) common.doneWhen = doneWhen; }
    const rh = dlg._remoteHost && dlg._remoteHost();
    if (rh) {
      // A pane on another machine: its lane, its folder, run there as you.
      common.host = rh.peer; delete common.role;
      if (posture) common.posture = posture;
      if (await startConversation(common)) clearTask();
      return;
    }
    S.lastCwd = cwd;
    // Omit posture rather than send it empty, so it is never read as a deliberate
    // "none".
    if (posture) common.posture = posture;
    // Own branch: only when checked, visible, and probed for this folder and lane.
    const wtOn = featOn('worktrees');
    const raeOn = wtOn && !$('#rae-check').classList.contains('hide') && $('#f-rae').checked;
    const wtPick = wtSubmit(dlg._wt, wtOn && $('#f-wt').checked, cwd, common.agent, raeOn);
    if (dlg._wt && dlg._wt.checkbox && dlg._wt.cwd === cwd) {
      wtRemember(dlg._wt.top, $('#f-wt').checked);
      if ($('#f-wt').checked && !$('#rae-check').classList.contains('hide'))
        raeRemember(dlg._wt.top, $('#f-rae').checked);
    }
    if (wtPick.error) { toast(wtPick.error, true); return; }
    if ($('#f-quick').checked) {
      const a = S.agents.find(x => x.key === common.agent) || {};
      const m = $('#f-model'), ef = $('#f-effort');
      localStorage.setItem('corral.quick', JSON.stringify({
        agent: common.agent, cwd, model: common.model, effort: common.effort,
        posture, label: a.memberLabel || a.label || common.agent,
        modelName: m.value ? m.options[m.selectedIndex]?.text : '',
        effortName: ef.value ? ef.options[ef.selectedIndex]?.text : '' }));
      $('#f-quick').checked = false;
      toast('⚡ now starts ' + quickLabel());
    }
    const when = $('#f-when').value;
    if (when && wtPick.worktree) {
      toast('an own branch cannot be scheduled yet: start it now, or untick Own branch', true);
      return;
    }
    if (when) {
      // Later: arm it, open nothing now. The prompt is stored as typed (a
      // role's instructions are inlined server-side when it is armed).
      try {
        if (!task) { toast('A scheduled job needs a task: it is what the pane will be asked', true); return; }
        const r = await api('/api/session/schedule/add', { ...common, when,
          repeat: $('#f-repeat').value });
        toast(`scheduled for ${new Date(r.job.at).toLocaleString()}`);
        for (const n of (r.job.role_notes || [])) toast(n);
        $('#f-when').value = ''; clearTask();
        await refresh();
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (await startConversation({ ...common, ...wtPick })) clearTask();
  });
  $('#new-quick').onclick = quickStart;
  // Say exactly what ⚡ will start, read at hover time so it never goes stale.
  $('#new-quick').onmouseenter = e => {
    e.currentTarget.title = `Start ${quickLabel()} now · right-click to change`;
  };
  $('#new-quick').oncontextmenu = e => {
    e.preventDefault();
    dlg._quickSet = true;
    $('#new').click();
  };
  $('#new-local').onclick = localStart;
  $('#new-local').onmouseenter = e => {
    const a = (S.agents || []).find(x => x.key === 'codex-local');
    e.currentTarget.title = a && a.available
      ? `Start ${a.label} now in ${S.defaultCwd || '~'}`
      : `Local agent unavailable${a && a.why ? ' — ' + a.why : ''}`;
  };
}

// ⌂: always a Local agent pane (Codex on this host's model), the lane's own
// model (CORRAL_OLLAMA_MODEL), in the workspace folder. Never another lane.
async function localStart() {
  const a = (S.agents || []).find(x => x.key === 'codex-local');
  if (!a || !a.available) {
    toast('Local agent is not available' + (a && a.why ? ` — ${a.why}` : ''), true);
    return;
  }
  const common = { agent: 'codex-local', cwd: S.defaultCwd || '~',
                   model: '', effort: '', role: '' };
  // Same rule as ⚡ and the dialog: send a posture only to a lane that obeys one.
  if (a.postureEnforced !== false)
    common.posture = localStorage.getItem('corral.posture') || 'auto';
  await startConversation(common);
}

// Open a pane now. Shared by the dialog's Start and the ⚡ quick button.
async function startConversation(common) {
  try {
    const d = await api('/api/session/new', common);
    S.panes.set(d.pane.id, d.pane);
    // Starting a conversation focuses it, so ⌘K attaches to it.
    S.focus = d.pane.id;
    render();
    if (d.pane.state === 'dead') toast('agent failed to start: ' + (d.pane.error || ''), true);
    else if (common.task && !d.sent) {
      // Never lose what was typed: it goes back into the pane's box, unsent.
      insertIntoComposer(d.pane.id, common.task + (common.doneWhen
        ? `\n\nDone when: ${common.doneWhen}` : ''), 'the task was NOT sent: ' +
        (d.error || 'unknown') + ' — it is in the box');
      toast('the task was NOT sent: ' + (d.error || 'unknown'), true);
    }
    else if (d.preamble) insertIntoComposer(d.pane.id, d.preamble + '\n\n---\n\n',
      `role ${common.role}: its instructions are in the box — add your ask and send`);
    for (const n of (d.notes || [])) toast(n);
    return d.pane.state !== 'dead';
  } catch (e) { toast(e.message, true); return false; }
}

function clearTask() { $('#f-task').value = ''; $('#f-done').value = ''; }

/* The folded settings' one line: agent · model · effort · posture in folder,
 * plus the role. Pure (Node selftest). */
function cfgSummaryText(f) {
  const bits = [f.agent || 'no agent', f.model || 'default model'];
  if (f.effort) bits.push(f.effort + ' effort');
  if (f.posture) bits.push(f.posture);
  return (f.role ? `role ${f.role} · ` : '') + bits.join(' · ') + ` in ${f.cwd || '~'}`;
}
function paintCfgSummary() {
  const sum = $('#f-cfgsum');
  if (!sum) return;
  const txt = sel => { const n = $(sel); return n && n.value && n.selectedIndex >= 0
    ? n.options[n.selectedIndex].text : ''; };
  const ag = $('#f-agent'), host = $('#f-host');
  const agent = ag && ag.value.startsWith('group:') && host && host.value ? txt('#f-host') : txt('#f-agent');
  sum.textContent = cfgSummaryText({
    agent, model: txt('#f-model'), effort: txt('#f-effort'),
    posture: $('#f-posture').disabled ? '' : $('#f-posture').value,
    cwd: $('#f-cwd').value.trim(), role: $('#f-role').value });
}

// The lane the dialog would land on: walk agents in menu order and take the
// first live one. A group's menu entry sits at its first member's position and
// resolves to its first LIVE member, which this walk also yields.
function defaultAgent() {
  return (S.agents || []).find(a => a.available) || null;
}

// ⚡ starts the saved preset, or the dialog's defaults (agent's model/effort, no
// role, last posture). A preset whose lane is down says so rather than switching.
function quickPreset() {
  try { return JSON.parse(localStorage.getItem('corral.quick') || 'null'); }
  catch (e) { return null; }
}
function quickLabel() {
  const q = quickPreset();
  if (q) return [q.label, q.modelName, q.effortName && q.effortName + ' effort']
    .filter(Boolean).join(' · ') + ` in ${q.cwd || '~'}`;
  const a = defaultAgent();
  return a ? `${a.memberLabel || a.label} · agent's default model in ` +
             `${S.lastCwd || S.defaultCwd || '~'}` : 'no agent available';
}
async function quickStart() {
  const q = quickPreset();
  if (q) {
    const a = (S.agents || []).find(x => x.key === q.agent);
    if (!a || !a.available) {
      toast(`⚡ preset lane ${q.label} is not available` +
            (a && a.why ? ` — ${a.why}` : '') + '. Right-click ⚡ to change it.', true);
      return;
    }
    const common = { agent: q.agent, cwd: q.cwd || S.defaultCwd || '~',
                     model: q.model || '', effort: q.effort || '', role: '' };
    if (q.posture && a.postureEnforced !== false) common.posture = q.posture;
    return startConversation(common);
  }
  const a = defaultAgent();
  if (!a) { toast('no agent is available to start', true); return; }
  const common = { agent: a.key, cwd: S.lastCwd || S.defaultCwd || '~',
                   model: '', effort: '', role: '' };
  // Same rule as the dialog: send a posture only to a lane that obeys one.
  if (a.postureEnforced !== false)
    common.posture = localStorage.getItem('corral.posture') || 'auto';
  await startConversation(common);
}

/* ── port: carry a conversation to another lane ───────────────────────────
 * The preview is the exact pack; Send posts its sha and the hub refuses if the
 * transcript has grown since. */

/* The model/effort a carry pre-selects for `lane`, and where it came from.
 * Without a pick the new pane runs the agent's own default, which need not be
 * what this pane runs (an adapter's default can differ from the model a
 * pane was opened with). First match wins: the source pane on the same lane, the ⚡ preset for
 * that lane, the newest other open pane on it, else the agent's default.
 * Pure (Node selftest). */
function carryDefaults(src, lane, panes, quick) {
  const pick = (p, from) => ({ model: p.model || p.wantModel || '',
                               effort: p.effort || p.wantEffort || '', from });
  if (src && src.agent === lane && (src.model || src.effort || src.wantModel))
    return pick(src, 'this pane');
  if (quick && quick.agent === lane && (quick.model || quick.effort)) return pick(quick, '⚡ preset');
  const other = [...(panes || [])].reverse().find(p => p && p !== src && p.agent === lane &&
    p.state !== 'dead' && (p.model || p.effort));
  if (other) return pick(other, other.title || other.label || 'an open pane');
  return { model: '', effort: '', from: '' };
}

/* A lane's catalog entry for a setting. Effort goes by other ids on some
 * adapters (Codex reports `reasoning_effort`); the hub applies all of them
 * (sessions._EFFORT_ALIASES), so the pickers must read all of them too.
 * Pure (Node selftest). */
function catEntry(cat, cid) {
  const ids = cid === 'effort' ? ['effort', 'reasoning_effort', 'reasoningEffort'] : [cid];
  for (const id of ids) if (cat && cat[id]) return cat[id];
  return null;
}

/* What New pre-selects: the settings of the pane you last worked in (else the
 * focused one, else the newest open pane on this machine), so a new pane matches
 * the one you are using instead of the agent's own default, which can be a
 * different model. Remote and dead panes never seed it. Null = nothing to copy.
 * Pure (Node selftest). */
function newDefaults(src, panes) {
  const usable = p => !!(p && p.agent && !p.remote && p.state !== 'dead');
  const newest = [...(panes || [])].filter(usable)
    .sort((a, b) => String(a.created || '').localeCompare(String(b.created || ''))).pop();
  const p = usable(src) ? src : newest;
  if (!p) return null;
  return { agent: p.agent, model: p.model || p.wantModel || '',
           effort: p.effort || p.wantEffort || '', cwd: p.cwd || '',
           posture: p.posture || '', from: p.title || p.label || 'an open pane' };
}

/* Fill one model/effort picker from a lane's catalog entry; `want` is kept when
 * offered, added when not (so a pane's live value always shows). Returns a hint
 * for a fixed (unchoosable) value, else ''. */
function fillCarryPick(node, entry, want) {
  node.replaceChildren();
  const opts = (entry && entry.options) || [];
  const label = node.closest('label');
  if (!opts.length && entry && entry.value) {
    if (label) label.style.display = 'none';
    node.disabled = true;
    return `${entry.name || 'model'}: ${entry.value} — set by the agent.`;
  }
  if (label) label.style.display = '';
  // Same rule as the New dialog: a list with its own "default" entry gets no
  // second one, and an empty want lands on it.
  const own = opts.find(o => /^default\b/i.test(o.name || ''));
  if (!own) {
    const def = el('option', null, 'Default (agent decides)'); def.value = '';
    node.appendChild(def);
  }
  for (const o of opts) {
    const n = el('option', null, o.name || o.value); n.value = o.value; node.appendChild(n);
  }
  if (want && !opts.some(o => o.value === want)) {
    const n = el('option', null, want); n.value = want; node.appendChild(n);
  }
  node.disabled = !opts.length && !want;
  node.value = want || (own ? own.value : '');
  return '';
}

/* ── Ask a panel (selftest_daily.mjs T-DD-16) ───────────────────────────────
 * panel.py had a start route and a CLI but no way in from the browser. The
 * form fills the same request; the pane it was asked from is the author, so
 * the synthesis reports back to it (and its own lane never synthesizes). */
const PANEL_MAX_ARMS = 4;
/* {body, errors}: what /api/session/panels/start gets, and why not yet. */
function panelRequest(p, f) {
  const lanes = (f.lanes || []).filter(Boolean);
  const errors = [];
  if (!String(f.charge || '').trim()) errors.push('write the question the arms answer');
  if (!lanes.length) errors.push('pick at least one arm');
  if (lanes.length > PANEL_MAX_ARMS) errors.push(`at most ${PANEL_MAX_ARMS} arms`);
  const body = { charge: String(f.charge || '').trim(), lanes, cwd: p.cwd,
                 topic: String(f.topic || '').trim(), rounds: f.rounds === '2' ? 2 : 1,
                 author: p.id, callerPane: p.id };
  return { body, errors };
}
function openPanel(p) {
  const dlg = $('#pandlg'), box = $('#pan-lanes'), go = $('#pan-go');
  const lanes = chlLanes(S.agents, null);
  box.querySelectorAll('label').forEach(l => l.remove());
  // One per vendor, the first few checked; the asking pane's own lane may be
  // an arm (it never synthesizes, panel.py).
  lanes.forEach((a, i) => {
    const l = el('label', 'chk');
    const cb = el('input'); cb.type = 'checkbox'; cb.value = a.key; cb.checked = i < 3;
    l.append(cb, ' ' + a.label);
    box.appendChild(l);
  });
  $('#pan-who').textContent = `asked from ${p.title || p.label}, in ${paneDir(p)}; the synthesis comes back here`;
  $('#pan-topic').value = ''; $('#pan-charge').value = ''; $('#pan-rounds').value = '1';
  $('#pan-err').textContent = '';
  go.onclick = async e => {
    e.preventDefault();
    const r = panelRequest(p, {
      topic: $('#pan-topic').value, charge: $('#pan-charge').value, rounds: $('#pan-rounds').value,
      lanes: [...box.querySelectorAll('input:checked')].map(x => x.value) });
    if (r.errors.length) { $('#pan-err').textContent = r.errors.join('; '); return; }
    go.disabled = true;
    try {
      await api('/api/session/panels/start', r.body);
      dlg.close();
      toast(`panel started: ${r.body.lanes.length} arm${r.body.lanes.length === 1 ? '' : 's'}; it shows under Panels`);
      await refresh();
    } catch (err) { $('#pan-err').textContent = err.message; }
    finally { go.disabled = false; }
  };
  dlg.showModal();
  $('#pan-charge').focus();
}

/* ── Changes in this folder (selftest_daily.mjs T-DD-17) ────────────────────
 * A plain pane works in your repo itself; this shows what changed there since
 * HEAD, read only (folder_diff.py runs nothing the repo's config names). */
const CHG_STATUS = { M: 'changed', A: 'new', D: 'deleted' };
function changesSummary(r) {
  if (!r || r.repo === false) return 'This folder is not in a git repository, so there is no last commit to compare with.';
  const counts = r.counts || {};
  const n = counts.changed || 0, listed = counts.shown || 0;
  const on = r.branch ? ' on ' + r.branch : '';
  if (!n) return 'Nothing changed since the last commit' + on + '.';
  const firstOnly = listed < n ? ' · first ' + listed + ' listed' : '';
  return n + (n === 1 ? ' file' : ' files') + ' changed since the last commit' + on + firstOnly +
         (r.truncated ? ' · some output was cut at the size cap' : '');
}
/* One unified-diff line's class: add, del, hunk or context. */
function patchLineClass(line) {
  if (line.startsWith('+++') || line.startsWith('---')) return 'pfile';
  if (line.startsWith('@@')) return 'phunk';
  if (line.startsWith('+')) return 'padd';
  if (line.startsWith('-')) return 'pdel';
  return 'pctx';
}
function changesNode(f) {
  const d = el('details', 'chgf');
  const s = el('summary');
  s.append(el('span', 'chgst st-' + f.status, CHG_STATUS[f.status] || f.status), ' ', el('code', null, f.path));
  d.appendChild(s);
  if (f.patch) {
    const pre = el('pre', 'chgpatch');
    for (const line of f.patch.split('\n')) pre.appendChild(el('span', patchLineClass(line), line + '\n'));
    d.appendChild(pre);
  } else {
    d.appendChild(el('div', 'fnote', f.binary ? 'binary: not shown' : f.too_big ? 'too big to show here'
                                     : f.status === 'D' ? 'deleted' : 'not shown: past the size cap'));
  }
  return d;
}
async function openChanges(p) {
  const dlg = $('#chgdlg');
  const load = async () => {
    $('#chg-sum').textContent = 'looking…';
    $('#chg-list').replaceChildren();
    try {
      const r = await api('/api/session/changes?pane=' + encodeURIComponent(p.id));
      $('#chg-sum').textContent = changesSummary(r);
      $('#chg-list').replaceChildren(...(r.files || []).map(changesNode));
    } catch (e) { $('#chg-sum').textContent = e.message; }
  };
  $('#chg-again').onclick = load;
  dlg.showModal();
  await load();
}

/* What to do about a stop, one button per action the hub named (stops.py).
 * Sign in and Resume have buttons of their own where this is drawn. */
const CARRY_ON = 'The usage limit has reset. Carry on from where you stopped.';
function isLastDead(p, ev) {
  for (let i = p.events.length - 1; i >= 0; i--)
    if (p.events[i].kind === 'dead') return p.events[i] === ev;
  return false;
}
function stopButtons(p) {
  const st = p.stop, out = [];
  if (!st || p.remote) return out;
  const add = (label, title, run) => {
    const b = el('button', 'fbtn', label);
    b.type = 'button'; b.title = title;
    b.onclick = async e => {
      e.stopPropagation(); b.disabled = true;
      try { await run(); } catch (err) { toast(err.message, true); } finally { b.disabled = false; }
    };
    out.push(b);
    return b;
  };
  const clock = iso => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (st.actions.includes('resume-at') && p.resumable && featOn('schedule')) {
    if (p.resumeAt) {
      add(`Carries on at ${clock(p.resumeAt)}`, 'already set; change it in Settings, Scheduled jobs',
          async () => {}).disabled = true;
    } else if (Date.parse(st.resetAt) > Date.now()) {
      add(`Carry on at ${clock(st.resetAt)}`, `when the limit resets, sends: "${CARRY_ON}"`, async () => {
        await api('/api/session/schedule/add', { action: 'resume', pane: p.id, when: st.resetAt,
                                                 prompt: CARRY_ON });
        await refresh();
      });
    }
  }
  if (st.actions.includes('carry') && p.resumable && featOn('port'))
    add('Carry to another…', 'a fresh conversation that reads this transcript; you see it before it goes',
        () => openPort(p, st.cause === 'usage-limit'));
  // Nothing was said yet, so the same start again loses nothing.
  if (!p.resumable && !p.worktree && (st.actions.includes('again') || st.actions.includes('resume')))
    add('Try again', 'starts the same assistant in the same folder', async () => {
      await api('/api/session/new', { agent: p.agent, cwd: p.cwd, posture: p.posture,
                                      model: p.wantModel || '', effort: p.wantEffort || '' });
      await forgetPane(p);
    });
  if (st.actions.includes('repair')) out.push(repairButton(p.agent));
  return out;
}

function repairButton(lane) {
  const busy = (S.repair || {}).state === 'running';
  const b = el('button', 'fbtn', busy ? 'Installing…' : 'Fix it');
  b.type = 'button'; b.disabled = busy;
  b.title = 'installs the missing part on the hub machine';
  b.onclick = async e => {
    e.stopPropagation(); b.disabled = true; b.textContent = 'Installing…';
    try {
      const r = await api('/api/lane/repair', { lane });
      toast(r.why, !r.ok);
      await refresh();
    } catch (err) { toast(err.message, true); }
  };
  return b;
}

async function openPort(src, elsewhere) {
  const dlg = $('#portdlg'), sel = $('#p-agent'), go = $('#p-go');
  sel.replaceChildren();
  for (const a of S.agents.filter(a => a.available && !a.key.startsWith('host:'))) {
    const o = el('option', null, a.label); o.value = a.key; sel.appendChild(o);
  }
  // Start on the source's own lane when it can take the carry (the common case
  // is a fresh pane on the same agent).
  const others = [...sel.options].filter(o => o.value !== src.agent);
  // Out of allowance here: start on another assistant instead.
  if (elsewhere && others.length) sel.value = others[0].value;
  else if ([...sel.options].some(o => o.value === src.agent)) sel.value = src.agent;
  const fillCfg = () => {
    const cat = (S.catalog || {})[sel.value] || {};
    const d = carryDefaults(src, sel.value, S.panes ? S.panes.values() : [], quickPreset());
    const hints = [fillCarryPick($('#p-model'), cat.model, d.model),
                   fillCarryPick($('#p-effort'), catEntry(cat, 'effort'), d.effort)].filter(Boolean);
    if (d.from) hints.unshift(`model and effort from ${d.from}`);
    $('#p-cfghint').textContent = hints.join(' · ');
  };
  fillCfg();
  // A seat stays with this pane; the new one starts without one.
  const seatNote = $('#p-seatnote');
  if (seatNote) seatNote.textContent = src.seat
    ? `@${src.seat} stays with this pane — the new one starts without a seat.` : '';
  let pack = null;
  const load = async () => {
    go.disabled = true; pack = null;
    $('#p-text').textContent = 'composing…';
    try {
      pack = await api('/api/session/port/preview', { pane: src.id, agent: sel.value });
      $('#p-hint').textContent = `${pack.chars} chars · ${pack.turns_carried} of ` +
        `${pack.turns_total} turns · goes to ${pack.vendor} · sha ${pack.sha.slice(0, 12)}`;
      $('#p-text').textContent = pack.text;
      go.disabled = false;
    } catch (e) { $('#p-hint').textContent = e.message; $('#p-text').textContent = ''; }
  };
  sel.onchange = () => { fillCfg(); load(); };
  dlg.onclose = async () => {
    if (dlg.returnValue !== 'ok' || !pack) return;
    try {
      const r = await api('/api/session/port', { pane: src.id, agent: sel.value, sha: pack.sha,
        model: $('#p-model').value, effort: $('#p-effort').value });
      S.panes.set(r.pane.id, r.pane); S.focus = r.pane.id; render();
      toast(r.delivered ? 'carried — the new pane read the transcript'
                        : 'the pane opened but the transcript was NOT delivered: ' + r.error, !r.delivered);
    } catch (e) { toast(e.message, true); }
  };
  dlg.showModal();
  await load();
}

/* ── ⌘K palette ──────────────────────────────────────────────────────────
 * Light's navigation: one ranked list of open panes, closed conversations and
 * notes. A note hit attaches to a composer (Enter: focused pane; ⇧Enter: new
 * pane in its directory) and is never sent. */
const PAL = { sel: 0, rows: [], t: null, seq: 0, status: null, modules: [] };

function openPalette() {
  const q = $('#pal-q');
  q.value = '';
  paletteResults('');
  $('#palette').showModal();
  requestAnimationFrame(() => q.focus());
  // Fetched once per open, to explain an empty result.
  api('/api/content/status').then(s => { PAL.status = s; }).catch(() => {});
  // Modules may have been added or disabled since start; repaint only on a change.
  loadModules().then(changed => {
    if (changed && $('#palette').open) paletteResults(q.value);
  });
}

/* Which pane an attach lands in: the focused pane, else the only usable one.
 * Never a minimized, detached, dead or shell pane. */
function attachTarget() {
  const focused = S.panes.get(S.focus);
  const usable = p => !p.minimized && p.state !== 'dead' &&
    p.state !== 'detached' && !p.agent.startsWith('host:');
  if (focused && usable(focused)) return focused;
  const shown = [...S.panes.values()]
    .filter(usable);
  return shown.length === 1 ? shown[0] : null;
}

function paletteResults(query) {
  const seq = ++PAL.seq;
  clearTimeout(PAL.t);
  const needle = query.trim().toLowerCase();
  const rows = [];
  const focused = attachTarget();

  // Action rows first, so a verb's own name reaches it before a pane title.
  if (!needle || 'new conversation'.includes(needle)) {
    rows.push({ kind: 'action', label: 'New conversation', sub: 'action' });
  }
  if (featOn('transcripts') && (!needle || 'what the agents did digest'.includes(needle))) {
    rows.push({ kind: 'digest', label: 'What the agents did — last 24h', sub: 'digest' });
  }
  // The Rigs verb, matched by its label.
  const rigsRow = { kind: 'rigs', label: 'Rigs · save or bring up your seats', sub: 'rigs' };
  if (featOn('rigs') && (!needle || rigsRow.label.toLowerCase().includes(needle))) rows.push(rigsRow);
  // The Settings panel and each of its rows, by name; typed only, so an empty
  // ⌘K still opens on the panes.
  if (needle) for (const c of PAL_SETTINGS) {
    if (c.feat && !featOn(c.feat)) continue;
    if (c.label.toLowerCase().includes(needle) || c.also.includes(needle))
      rows.push({ kind: 'setting', label: c.label, btn: c.btn, sub: 'settings' });
  }
  // One row per enabled module; its title and summary are text, matched as text.
  // PAL.modules is filled by loadModules() with plain strings.
  for (const m of featOn('modules') ? PAL.modules || [] : []) {
    if (!needle || m.title.toLowerCase().includes(needle) || m.name.toLowerCase().includes(needle)
        || m.summary.toLowerCase().includes(needle)) {
      rows.push({ kind: 'module', label: m.title, name: m.name, sub: 'module',
                  snippet: m.summary });
    }
  }

  for (const [id, p] of S.panes || []) {
    const label = p.title || p.label;
    // A seat is searchable with or without its @.
    const seat = p.seat ? '@' + p.seat : '';
    if (!needle || label.toLowerCase().includes(needle)
        || (p.cwd || '').toLowerCase().includes(needle)
        || (seat && seat.includes(needle.startsWith('@') ? needle : '@' + needle))) {
      rows.push({ kind: 'pane', label: seat ? `${label} ${seat}` : label,
                  paneId: id, ssh: p.agent.startsWith('host:'),
                  sub: p.state + ' · ' + ((p.cwd || '').split('/').pop() || '') });
    }
  }
  for (const a of S.archived || []) {
    const label = a.title || a.id;
    if (needle && !label.toLowerCase().includes(needle)) continue;
    rows.push({ kind: 'archived', label, paneId: a.id, sub: 'archived' });
  }

  renderPalette(rows.slice(0, 30), needle);
  if (needle.length < 2) return;

  // Debounced and sequence-guarded so a stale response cannot repaint the list.
  PAL.t = setTimeout(async () => {
    // Notes and pane transcripts are searched separately; either may fail alone.
    const [d, t] = await Promise.all([
      api('/api/search?q=' + encodeURIComponent(needle)).catch(() => ({ hits: [] })),
      featOn('transcripts')
        ? api('/api/session/search?q=' + encodeURIComponent(needle)).catch(() => ({ hits: [] }))
        : { hits: [] }]);
    if (seq !== PAL.seq) return;
    const hits = (d.hits || []).map(h => ({
      kind: 'content', label: h.title, id: h.id,
      sub: h.corpus, snippet: h.snippet,
      // The attach target, decided at build time so the row can say what it does;
      // undefined means it offers to open a pane.
      pane: focused }));
    const said = (t.hits || []).slice(0, 15).map(h => ({
      kind: 'said', label: h.title, paneId: h.pane, closed: h.closed,
      sub: `${h.agent} · ${h.kind}${h.closed ? ' · archived' : ''}`,
      snippet: h.snippet }));
    const err = [d.error, t.error].filter(Boolean).join(' · ');
    renderPalette([...rows, ...said, ...hits].slice(0, 50), needle, err);
  }, 160);
}

function renderPalette(rows, needle, contentError) {
  PAL.rows = rows; PAL.sel = 0;
  const res = $('#pal-res');
  res.innerHTML = '';
  if (contentError) res.appendChild(el('div', 'palnote', contentError));
  if (!rows.length) {
    // Distinguish "nothing matches" from an empty or unconfigured index.
    const s = PAL.status;
    if (s && !(s.roots || []).length) {
      res.appendChild(el('div', 'calm', s.error
        || 'No content roots configured yet.'));
    } else if (s && !s.pages) {
      res.appendChild(el('div', 'calm',
        'The index is empty — nothing indexable under the configured roots.'));
    } else {
      res.appendChild(el('div', 'calm', 'Nothing matches.'));
    }
    return;
  }
  rows.forEach((r, i) => {
    const row = el('div', 'palrow' + (i === 0 ? ' on' : ''));
    row.appendChild(el('span', 'pill corp', r.sub));
    const t = el('div', 'palt');
    t.appendChild(el('span', 't', r.label));
    // The snippet is file-derived text: set via textContent, never parsed as markup.
    if (r.snippet) t.appendChild(el('span', 'palsnip', r.snippet));
    row.appendChild(t);
    if (r.kind === 'content') {
      row.appendChild(el('span', 'palhint',
        r.pane ? '↵ attach · ⇧↵ new pane' : '↵ new pane here'));
    } else if (r.kind === 'module') {
      row.appendChild(el('span', 'palhint', '↵ open'));
    } else if (r.kind === 'pane') {
      // Offer quote only when there is another pane for the words to go to.
      const t = attachTarget();
      row.appendChild(el('span', 'palhint',
        t && t.id !== r.paneId && !r.ssh
          ? '↵ focus · ⇧↵ quote its answer into ' + (t.title || t.label)
          : '↵ focus'));
    }
    row.onmousedown = e => e.preventDefault();      // keep focus in the input
    row.onclick = e => activatePalette(r, e.shiftKey);
    res.appendChild(row);
  });
}

async function activatePalette(row, newPane) {
  $('#palette').close();
  if (row.kind === 'setting') {
    const b = $(row.btn);
    if (!b || b.classList.contains('hide')) return toast(`${row.label}: not available in this browser`, true);
    return b.click();
  }
  if (row.kind === 'action') return $('#new').click();
  if (row.kind === 'rigs') return openRigs();
  if (row.kind === 'module') return openModule(row.name);
  if (row.kind === 'said') {
    // A hit in a closed conversation reopens it (detached, as Archive does).
    if (!S.panes.has(row.paneId)) {
      try { await api('/api/session/reopen', { pane: row.paneId }); await refresh(); }
      catch (e) { return toast(e.message, true); }
    }
    return focusPane(row.paneId);
  }
  if (row.kind === 'digest') {
    // A mechanical digest counted from events; lands in a composer or the
    // clipboard, never sent.
    let d;
    try { d = await api('/api/session/digest?hours=24'); }
    catch (e) { return toast(e.message, true); }
    const t = attachTarget();
    if (t) return insertIntoComposer(t.id, d.text, 'digest of the last 24h — nothing sent');
    try { await navigator.clipboard.writeText(d.text); toast('digest copied — no pane to put it in'); }
    catch { toast('open a pane to receive the digest', true); }
    return;
  }
  if (row.kind === 'pane') {
    const target = newPane ? attachTarget() : null;   // ⇧↵ = quote, ↵ = focus
    if (target && target.id !== row.paneId) return quoteInto(row.paneId, target.id);
    return focusPane(row.paneId);
  }
  if (row.kind === 'archived') {
    try {
      await api('/api/session/reopen', { pane: row.paneId });
      await refresh();
      focusPane(row.paneId);
    } catch (e) { toast(e.message, true); }
    return;
  }
  if (row.kind !== 'content') return;
  const target = newPane ? null : attachTarget();
  await attachContent(row.id, target ? target.id : null);
}

/* Attach a note to a pane's composer, or to a new pane opened in its directory.
 * The server decides the text (a path for a lane with tools, else an excerpt). */
async function attachContent(id, paneId) {
  let d;
  try { d = await api('/api/content/attach', { id, pane: paneId || '' }); }
  catch (e) { return toast(e.message, true); }
  if (!paneId) {
    // No pane to attach to: open one in the file's directory.
    try {
      const from = attachTarget();
      const agent = (from && from.agent)
        || (S.agents.find(a => a.available) || {}).key
        || 'claude';
      const r = await api('/api/session/new',
                          { agent, cwd: d.dir,
                            posture: localStorage.getItem('corral.posture') || 'auto' });
      S.panes.set(r.pane.id, r.pane);
      paneId = r.pane.id;
      render();
      // Ask again: the new pane's lane decides path vs excerpt.
      d = await api('/api/content/attach', { id, pane: paneId });
    } catch (e) { return toast(e.message, true); }
  }
  insertIntoComposer(paneId, d.text, d.mode === 'excerpt'
      ? `quoted "${d.title}" — this lane has no tools, so the text came along`
      : `referenced "${d.title}" — the agent will read it through its own gate`);
}

/* Put text at the head of a pane's composer and leave the cursor after it.
 * Shared by note attach and pane quote: both are composer conveniences that
 * send nothing by themselves. */
function insertIntoComposer(paneId, text, msg) {
  focusPane(paneId);
  requestAnimationFrame(() => {
    const box = document.querySelector(`[data-pane="${paneId}"] .composer textarea`)
             || document.querySelector(`[data-pane="${paneId}"] .composer input`);
    if (!box) return toast('attached, but that pane has no composer', true);
    box.value = text + (box.value || '');
    box.focus();
    // Cursor after the inserted text, ready for the question.
    const at = text.length;
    box.setSelectionRange(at, at);
    box.dispatchEvent(new Event('input', { bubbles: true }));
    toast(msg);
  });
}

/* Quote one pane's last answer into another's composer. The server decides
 * the bytes (bounded, fenced, attributed); nothing is sent until the operator
 * presses send in the target. */
async function quoteInto(fromId, toId) {
  let d;
  try { d = await api('/api/session/quote', { from: fromId, pane: toId }); }
  catch (e) { return toast(e.message, true); }
  insertIntoComposer(toId, d.text,
    `quoted ${d.label}'s answer` + (d.complete ? '' : ' — still being written')
      + (d.clipped ? ' (truncated)' : ''));
}

/* Panes that can take a composed prompt right now: live, on screen, with a
 * chat composer. The same test attachTarget applies to one pane, over all. */
function composablePanes() {
  return [...S.panes.values()].filter(p => !p.minimized && p.state !== 'dead'
    && p.state !== 'detached' && !p.agent.startsWith('host:'));
}

const CROSSFEED_DEFAULT = 'Round two. Below are the other arms\' answers to the '
  + 'same question. Attack them: where are they wrong, what did they miss, and '
  + 'does your own answer change? Say what you now reject and end with your '
  + 'revised answer.';

/* Round two of a panel: each composable pane gets every other's last answer under
 * an editable preamble, sent as its own user turn. */
/* Who takes part in a cross-feed and who is left out, with why. Pure. */
function crossfeedPlan(every, composable) {
  const asked = p => (p.events || []).some(e => e.kind === 'user');
  const name = p => p.title || p.label;
  const ok = new Set(composable.map(p => p.id));
  const panes = composable.filter(asked);
  const out = composable.filter(p => !asked(p)).map(p => `${name(p)} (never asked)`);
  for (const p of every) {
    if (ok.has(p.id) || String(p.agent || '').startsWith('host:')) continue;
    const why = p.state === 'dead' ? 'stopped' : p.state === 'detached' ? 'paused'
              : p.minimized ? 'minimized' : 'not available';
    out.push(`${name(p)} (${why})`);
  }
  return { panes, out };
}

/* The cross-feed confirmation: who takes part, who is left out, and the
 * editable preamble. Resolves to the preamble, or null on Cancel or Escape. */
function askPreamble(panes, out) {
  const d = $('#xfdlg');
  $('#xf-title').textContent = `Cross-feed ${panes.length} panes`;
  $('#xf-who').textContent = 'Taking part: ' + panes.map(p => p.title || p.label).join(', ');
  const o = $('#xf-out');
  o.textContent = out.length ? 'Left out: ' + out.join(', ') : '';
  o.hidden = !out.length;
  const ta = $('#xf-text');
  ta.value = CROSSFEED_DEFAULT;
  return new Promise(resolve => {
    d.addEventListener('close', () => resolve(d.returnValue === 'ok' ? ta.value : null),
                       { once: true });
    d.returnValue = '';
    d.showModal();
  });
}

async function crossfeed() {
  // Only live, on-screen panes that have been asked something take part; the
  // dialog names the rest and why.
  const { panes, out } = crossfeedPlan([...S.panes.values()], composablePanes());
  if (panes.length < 2) {
    return toast('cross-feed needs two or more panes that have been asked something'
      + (out.length ? ` — left out: ${out.join(', ')}` : ''), true);
  }
  const text = await askPreamble(panes, out);
  if (text === null) return;
  try {
    const r = await api('/api/session/crossfeed', { panes: panes.map(p => p.id), text });
    const bad = Object.entries(r.results || {}).filter(([, err]) => err);
    toast(bad.length
      ? `cross-fed ${r.sent} of ${panes.length} — ` + bad.map(([id, err]) =>
          `${(S.panes.get(id) || {}).title || id}: ${err}`).join('; ')
      : `cross-fed ${r.sent} panes`, !!bad.length);
  } catch (e) { toast(e.message, true); }
}

function movePaletteSel(delta) {
  if (!PAL.rows.length) return;
  const rows = [...$('#pal-res').children].filter(n => n.classList.contains('palrow'));
  rows[PAL.sel]?.classList.remove('on');
  PAL.sel = (PAL.sel + delta + PAL.rows.length) % PAL.rows.length;
  rows[PAL.sel]?.classList.add('on');
  rows[PAL.sel]?.scrollIntoView({ block: 'nearest' });
}

function wirePalette() {
  const q = $('#pal-q');
  $('#search-trigger').onclick = openPalette;
  $('#crossfeed').onclick = crossfeed;
  q.oninput = () => paletteResults(q.value);
  q.onkeydown = e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); movePaletteSel(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); movePaletteSel(-1); }
    else if (e.key === 'Enter') {
      e.preventDefault();
      if (PAL.rows[PAL.sel]) activatePalette(PAL.rows[PAL.sel], e.shiftKey);
    }
  };
  // Global, and not swallowed inside a composer, so ⌘K works while writing.
  document.addEventListener('keydown', e => {
    for (const k of KEYS) {
      if (k.match && k.match(e)) { e.preventDefault(); k.run(e); return; }
    }
  });
}

/* ── the keyboard ────────────────────────────────────────────────────────
 * One table: the global handler dispatches from it and the `?` overlay lists it.
 * Entries without `match` are handled by the focused control (composer, find
 * bar) and only documented here. */
const KEYS = [
  { combo: '⌘K', alt: 'Ctrl+K', what: 'Search conversations and jump to one',
    match: e => (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k',
    run: () => { $('#palette').open ? $('#palette').close() : openPalette(); } },
  { combo: '?', what: 'Show this list',
    match: e => e.key === '?' && !e.metaKey && !e.ctrlKey && !e.altKey
                && !isTypingTarget(e.target),
    run: () => toggleKeys() },
  { combo: '[', what: 'Fold or unfold the sidebar',
    match: e => e.key === '[' && !e.metaKey && !e.ctrlKey && !e.altKey
                && !isTypingTarget(e.target) && !anyDialogOpen(),
    run: () => S.toggleLeft && S.toggleLeft() },
  { combo: 'Esc', what: 'Close this list, or the search',
    match: e => e.key === 'Escape' && $('#keysdlg') && $('#keysdlg').open,
    run: () => toggleKeys(false) },
  { combo: 'f', where: 'on a focused pane, wide screen', what: 'Show it alone across the wall; again to go back',
    match: e => e.key === 'f' && !e.metaKey && !e.ctrlKey && !e.altKey
                && !isTypingTarget(e.target) && !anyDialogOpen() && !isNarrow()
                && !!keyPane(),
    run: () => toggleWide(keyPane()) },
  { combo: 'Esc', where: 'with the phone drawer open', what: 'Close the drawer',
    match: e => e.key === 'Escape' && !!$('#app')?.classList?.contains('pdrawer')
                && !anyDialogOpen(),
    run: () => setDrawer(false) },
  { combo: 'Esc', where: 'in focus mode', what: 'Back to the whole wall',
    match: e => e.key === 'Escape' && !!S.wide && !isTypingTarget(e.target)
                && !anyDialogOpen() && !document.querySelector('.pmenu'),
    run: () => { S.wide = null; render(); } },
  { combo: '⌥1…9', alt: 'Alt+1…9', what: 'Jump to that pane on the wall, even while typing',
    match: e => altDigit(e) !== null && !anyDialogOpen(),
    run: e => jumpToPane(altDigit(e)) },
  { combo: 'r', where: 'on a focused own-branch pane', what: 'Review its changes',
    match: e => reviewKey(e, reviewTarget(), anyDialogOpen()),
    run: () => openReview(reviewTarget()) },
  { combo: '⌘Enter', alt: 'Ctrl+Enter', where: 'in the New conversation dialog', what: 'Start it' },
  { combo: 'Enter', where: 'in a message box', what: 'Send' },
  { combo: 'Shift+Enter', where: 'in a message box', what: 'Newline, do not send' },
  { combo: '⌘Enter', alt: 'Ctrl+Enter', where: 'in a message box',
    what: 'Send to EVERY pane that can take a prompt' },
  { combo: '1…9', where: 'on a pane with a permission card',
    what: 'Answer the card with that option' },
  { combo: 'Esc', where: 'on a pane with a permission card',
    what: 'Refuse the card; on a busy pane, interrupt the turn' },
  { combo: '↑ / ↓', where: 'in an empty terminal box',
    what: 'Walk back through what you typed before' },
  { combo: 'Ctrl+C', where: 'in an empty terminal box',
    what: 'Interrupt the running command' },
];

/* True when focus is in a text field, so `?` can still be typed there. */
function isTypingTarget(t) {
  if (!t) return false;
  const tag = (t.tagName || '').toUpperCase();
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
      || t.isContentEditable === true;
}

function toggleKeys(want) {
  const dlg = $('#keysdlg');
  if (!dlg) return;
  const open = want === undefined ? !dlg.open : want;
  if (!open) return dlg.close();
  const body = $('#keys-body');
  body.replaceChildren();
  for (const k of KEYS) {
    const row = el('div', 'keysrow');
    const combo = el('span', 'keyscombo', k.combo + (k.alt ? ` / ${k.alt}` : ''));
    row.appendChild(combo);
    const what = el('span', 'keyswhat', k.what);
    row.appendChild(what);
    // Where it applies; omitted means global.
    if (k.where) row.appendChild(el('span', 'keyswhere', k.where));
    body.appendChild(row);
  }
  dlg.showModal();
}

/* ── hub links (hublink.py) ────────────────────────────────────────────── */
// Other paired hubs: their rosters, one pane's detail, take over, offers, inbox.
// Everything that came from another hub is set as textContent, never markup.
const HUBS = { status: null };

function hubAge(iso) {
  if (!iso) return 'never';
  const s = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  return s >= 86400 ? `${Math.floor(s / 86400)}d ago` : s >= 3600 ? `${Math.floor(s / 3600)}h ago`
    : s >= 60 ? `${Math.floor(s / 60)}m ago` : `${s}s ago`;
}

function hubBtn(label, fn) {
  const b = el('button', 'btn', label);
  b.type = 'button';
  b.onclick = async () => {
    b.disabled = true;
    $('#hub-error').textContent = '';
    try { await fn(); } catch (e) { $('#hub-error').textContent = e.message; }
    finally { b.disabled = false; }
  };
  return b;
}

function hubInboxRows(st) {
  const waiting = (st.inbox || []).filter(o => o.state === 'offered');
  if (!waiting.length) return [];
  const rows = [el('div', 'lab', 'Offered to this hub')];
  for (const o of waiting) {
    const row = el('div', 'rigrow');
    row.appendChild(el('span', 'pill', String(o.fromName || '?').slice(0, 40)));
    row.appendChild(el('span', 't', String(o.title || '').slice(0, 80)));
    const body = el('pre', '', String(o.prompt || '').slice(0, 4000));
    row.appendChild(hubBtn('Accept', async () => {
      const r = await api('/api/hubs/accept', { offer: o.offer });
      $('#hub-out').textContent = `Accepted: pane ${r.pane} has the work.`;
      refresh(); renderHubs();
    }));
    row.appendChild(hubBtn('Decline', async () => {
      await api('/api/hubs/decline', { offer: o.offer }); renderHubs();
    }));
    rows.push(row, body);
  }
  return rows;
}

function hubPaneRow(h, p, may) {
  const row = el('div', 'rigrow');
  row.appendChild(el('span', 'pill', String(p.display || p.state || '').slice(0, 20)));
  row.appendChild(el('span', 't', `${p.agent || ''}`));
  const wt = p.worktree && p.worktree.branch ? ` ⎇ ${p.worktree.branch}` : '';
  row.appendChild(el('span', '', `${String(p.title || '').slice(0, 80)}  [${p.cwd || ''}${wt}]`
    + (p.pending ? `  · waiting cards there: ${p.pending}` : '')));
  if (may.includes('watch')) row.appendChild(hubBtn('Look', () => hubDetail(h.peer, p.id)));
  if (may.includes('takeover') && h.reachable) {
    row.appendChild(hubBtn('Take over', async () => {
      const busy = ['busy', 'uncertain', 'needs-you'].includes(p.state) || p.pending;
      if (busy && !confirm('That pane is mid-turn there. Stop its turn and take it over?')) return;
      const cwd = ($('#hub-take-cwd').value || '').trim();
      $('#hub-out').textContent = 'Taking over… bundling its transcript and code.';
      const r = await api('/api/hubs/take', { peer: h.peer, pane: p.id, interrupt: !!busy,
                                             cwd: cwd || undefined });
      $('#hub-out').textContent = `Took over “${r.title || ''}”` +
        (r.live ? `: live pane ${r.live}` : '') + (r.workDir ? `, code at ${r.workDir}` : '') +
        ((r.notes || []).length ? ` — ${r.notes.join(' · ')}` : '');
      refresh(); renderHubs();
    }));
  }
  return row;
}

async function hubDetail(peer, pane) {
  const box = $('#hub-detail');
  box.classList.remove('hide');
  box.replaceChildren(el('div', 'modline', 'Loading…'));
  const d = await api('/api/hubs/pane?' + new URLSearchParams({ peer, pane }));
  const out = [el('div', 'lab', `${d.title || ''} (${d.agent || ''}, ${d.state || ''})`)];
  for (const t of d.turns || []) {
    out.push(el('pre', 'ask', `▸ ${t.from || 'operator'}: ${String(t.ask || '').slice(0, 2000)}`));
    if (t.answer) out.push(el('pre', '', `◂ ${t.answer}`));
  }
  if (d.question) out.push(el('pre', 'ask', `asking: ${d.question}`));
  for (const c of d.pending || []) out.push(el('div', 'modline warn',
    `waiting on a card there: ${c.title} — it is answered on that hub`));
  if (d.code) {
    out.push(el('div', 'lab', `code: ${d.code.branch || '(detached)'} against ${d.code.against}`));
    out.push(el('pre', '', d.code.stat || '(no changes)'));
    if ((d.code.untracked || []).length) out.push(el('pre', '', 'untracked: ' + d.code.untracked.join(', ')));
    if (d.code.diff) {
      const det = el('details'); det.appendChild(el('summary', '', 'diff'));
      det.appendChild(el('pre', '', d.code.diff)); out.push(det);
    }
  }
  box.replaceChildren(...out);
}

async function renderHubs() {
  let st;
  try { st = await api('/api/hubs'); } catch (e) { $('#hub-error').textContent = e.message; return; }
  HUBS.status = st;
  $('#hub-me').textContent = st.enabled
    ? `This hub: ${st.name} on ${st.bind}:${st.port}${st.listening ? '' : ' (not listening — see the hub log)'}.`
    : 'Hub links are off. Turn them on at this machine: corral-light hubs enable --bind <LAN address>.';
  $('#hub-inbox').replaceChildren(...hubInboxRows(st));
  const sel = $('#hub-offer-peer');
  sel.replaceChildren(...(st.peers || []).map(p => {
    const o = el('option', '', p.name); o.value = p.id; return o; }));
  if (!(st.peers || []).length) {
    $('#hub-peers').replaceChildren(el('div', 'hint',
      'No paired hubs. On one machine run `corral-light hubs invite`, on the other `corral-light hubs join <token>`.'));
    return;
  }
  $('#hub-peers').replaceChildren(...st.peers.map(p => {
    const box = el('div', 'hubpeer');
    box.appendChild(el('h3', '', `${p.name}  ·  ${p.addr}`));
    box.appendChild(el('div', 'modline', 'Loading…'));
    return box;
  }));
  const boxes = [...$('#hub-peers').children];
  await Promise.all(st.peers.map(async (p, i) => {
    const box = boxes[i];
    let h;
    try { h = await api('/api/hubs/roster?' + new URLSearchParams({ peer: p.id })); }
    catch (e) { box.replaceChildren(el('h3', '', p.name), el('div', 'modline bad', e.message)); return; }
    const may = h.reachable ? ((HUBS.status.peers.find(x => x.id === p.id) || {}).weMay || [])
      : (p.weMay || []);
    const kids = [el('h3', '', `${p.name}  ·  we may: ${may.join(', ') || 'nothing'}`)];
    if (!h.reachable) kids.push(el('div', 'stale',
      `Not answering: ${h.lastError || 'unreachable'}. Last seen ${hubAge(h.lastSeen)}. ` +
      (h.panes && h.panes.length ? 'Showing what it had then.' : '')));
    for (const pane of h.panes || []) kids.push(hubPaneRow(h, pane, h.reachable ? (h._grants || may) : []));
    if (!(h.panes || []).length) kids.push(el('div', 'hint', 'No panes.'));
    box.replaceChildren(...kids);
  }));
}

function openHubs() {
  $('#hub-error').textContent = '';
  $('#hub-out').textContent = '';
  $('#hub-detail').classList.add('hide');
  $('#hubdlg').showModal();
  renderHubs();
}

function wireHubs() {
  const b = $('#hubsbtn');
  if (!b || !$('#hubdlg')) return;
  b.onclick = () => openHubs();
  $('#hub-refresh').onclick = () => renderHubs();
  $('#hub-offer-send').onclick = async () => {
    $('#hub-error').textContent = '';
    try {
      const r = await api('/api/hubs/offer', {
        peer: $('#hub-offer-peer').value, prompt: $('#hub-offer-text').value,
        title: $('#hub-offer-title').value || undefined,
        lane: $('#hub-offer-lane').value || undefined,
        cwdHint: $('#hub-offer-cwd').value || undefined });
      $('#hub-out').textContent = r.state === 'queued'
        ? `Queued: ${r.toName} is not answering; it is retried until it lands.`
        : `Offer ${r.state} at ${r.toName}.` + (r.lastError ? ` ${r.lastError}` : '');
      if (r.state !== 'refused') $('#hub-offer-text').value = '';
    } catch (e) { $('#hub-error').textContent = e.message; }
  };
}

function wireKeysButton() {
  const b = $('#keysbtn');
  // A page without the button wires nothing rather than throwing.
  if (b) b.onclick = () => toggleKeys();
}

function wireMobileActions() {
  $('#mobile-new').onclick = () => $('#new').click();
  $('#mobile-search').onclick = openPalette;
  $('#mobile-panes').onclick = () => setDrawer(!$('#app').classList.contains('pdrawer'));
  // Needs you: from a pane or the wall, back to the list; from the list, the wall.
  $('#mobile-needs').onclick = () => {
    setDrawer(false);
    const open = !$('#rrail').classList.contains('shut');
    if (open) $('#railhead').click(); else $('#railtab').click();
  };
  $('#mobile-pane').onchange = e => {
    if (e.target.value) focusPane(e.target.value);
  };
}

/* ── the phone's drawer ──────────────────────────────────────────────────
 * ☰ shows the left rail (roster, panels, archive, schedule) over the page.
 * The rail's own folded/open choice is left alone: the drawer always shows it
 * open, and closing hands the class back to the rail's rule. */
function setDrawer(open) {
  const app = $('#app');
  open = !!open && isNarrow();
  if (open === app.classList.contains('pdrawer')) return;
  app.classList.toggle('pdrawer', open);
  $('#mobile-panes')?.setAttribute('aria-expanded', String(open));
  document.querySelector('.pveil')?.remove();
  if (open) {
    app.classList.remove('lshut');
    const veil = el('div', 'pveil');
    veil.onclick = () => setDrawer(false);
    document.body.appendChild(veil);
  } else if (S.applyLeft) S.applyLeft();
}

/* ── focus ───────────────────────────────────────────────────────────────
 * Open a conversation: mark it focused and scroll it into view. */
function focusPane(id) {
  S.focus = id;
  shelfOpen(id);              // opened from anywhere: off the quiet shelf
  if (isNarrow()) { S.solo = id; setDrawer(false); }   // a phone shows the opened pane alone
  render();
  requestAnimationFrame(() =>
    document.querySelector(`[data-pane="${id}"]`)
      ?.scrollIntoView({ behavior: 'smooth', block: 'center' }));
}

/* ── alerts on this device (Web Push, webpush.py) ───────────────────────────
 * The bell shows only where push can work: a secure page (the hub behind
 * Tailscale Serve) with a service worker. On an iPhone that is not yet on the
 * home screen there is no PushManager, so the bell says how to get one. The
 * ping carries nothing; sw.js asks the hub what needs you. */
function pushSupport(w) {
  if (!w.isSecureContext || !('serviceWorker' in w.navigator)) return 'none';
  if (!('PushManager' in w) || !('Notification' in w)) return 'install';
  return 'ok';
}
function b64urlBytes(s) {
  const b = atob(String(s).replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4));
  return Uint8Array.from(b, c => c.charCodeAt(0));
}
async function pushSub() {
  const reg = await navigator.serviceWorker.ready;
  return { reg, sub: await reg.pushManager.getSubscription() };
}
async function pushPaint() {
  const b = $('#pushbtn');
  if (!b) return;
  const how = pushSupport(window);
  b.classList.toggle('hide', how === 'none');
  if (how !== 'ok') { b.classList.remove('on'); b.title = 'Alerts: add Corral to the home screen first'; return; }
  let on = false;
  try { on = !!(await pushSub()).sub && Notification.permission === 'granted'; } catch { on = false; }
  b.classList.toggle('on', on);
  b.title = on ? 'Alerts are on for this device' : 'Turn on alerts for this device';
  const sd = b.querySelector('.sd');
  if (sd) sd.textContent = on ? 'on: click to turn them off' : 'off: click to turn them on';
  const t = $('#pushtestbtn');
  if (t) t.classList.toggle('hide', !on);
}
async function pushOn() {
  const perm = await Notification.requestPermission();      // must come from the tap
  if (perm !== 'granted') return toast('alerts not allowed: turn them on in this browser\'s settings', true);
  const k = await api('/api/push/key');
  if (!k.key) return toast('alerts unavailable: ' + (k.why || 'no key'), true);
  const { reg, sub: old } = await pushSub();
  const sub = old || await reg.pushManager.subscribe(
    { userVisibleOnly: true, applicationServerKey: b64urlBytes(k.key) });
  await api('/api/push/subscribe', { endpoint: sub.endpoint,
                                     label: (navigator.userAgent || '').slice(0, 80) });
  const r = await api('/api/push/test', {});
  toast(r.sent ? 'alerts on — a test alert is on its way'
               : 'alerts on, but the test did not send: ' + (r.errors || []).join('; '), !r.sent);
  pushPaint();
}
async function pushOff() {
  const { sub } = await pushSub();
  if (sub) {
    await api('/api/push/unsubscribe', { endpoint: sub.endpoint }).catch(() => {});
    await sub.unsubscribe().catch(() => {});
  }
  toast('alerts off for this device');
  pushPaint();
}
function wirePush() {
  const b = $('#pushbtn');
  if (!b) return;
  b.onclick = async () => {
    try {
      const how = pushSupport(window);
      if (how === 'install') return toast('On iPhone: Share → Add to Home Screen, open Corral from ' +
                                          'the home screen, then Settings → Alerts', true);
      if (!b.classList.contains('on')) return await pushOn();
      // On: the row turns them off, asking once (the Settings list closes on
      // the first click, so the second is a deliberate reopen-and-click).
      if (!armOrAct('push-off')) {
        toast('alerts are on: open Settings → Alerts again to turn them off');
        return;
      }
      await pushOff();
    } catch (e) { toast(e.message || String(e), true); }
  };
  const t = $('#pushtestbtn');
  if (t) t.onclick = async () => {
    try {
      const r = await api('/api/push/test', {});
      toast(r.sent ? 'test alert sent' : 'test did not send: ' + (r.errors || []).join('; '), !r.sent);
    } catch (e) { toast(e.message || String(e), true); }
  };
  // A notification tapped while the wall is open: go to its pane.
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('message', e => {
      const id = e.data && e.data.corralPane;
      if (id && S.panes.has(id)) focusPane(id);
    });
  }
  pushPaint();
}
/* /?pane=<id> (a tapped notification): open that pane once, then tidy the URL. */
function linkedPane(search, panes) {
  const id = new URLSearchParams(search || '').get('pane');
  return id && panes.has(id) ? id : null;
}
function openFromLink() {
  const id = linkedPane(location.search, S.panes);
  if (location.search.includes('pane=')) history.replaceState(null, '', location.pathname);
  if (id) focusPane(id);
}

/* ── PWA ─────────────────────────────────────────────────────────────── */
// Registered only so the browser offers "Install app"; it caches nothing (see
// sw.js). Needs a secure context (https or localhost), else it no-ops.
if ('serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

/* ── boot ────────────────────────────────────────────────────────────── */
async function start() {
  $('#app').classList.remove('hide');
  wireThemes();
  wireDialog();
  wireRigDialog();
  wireHubs();
  wireSched();
  wireFeatures();
  wireSettings();
  wireLogins();
  wireFriction();
  wireModuleDialog();
  wireRail();
  wireLeftRail();
  wireCopySelect();
  wirePalette();
  wireSeat();
  wireReview();
  wireKeysButton();
  wireSecKeys();
  wireMobileActions();
  wirePush();
  // Stream first, then snapshot, so no event falls in the gap between them.
  connect();
  await refresh();
  openFromLink();
  // Re-check display state periodically so quiet panes age into `idle`.
  setInterval(displayTick, DISPLAY_TICK_MS);
  setInterval(workingTick, 1000);     // the busy spinners' seconds
  setInterval(agentsTick, 1000);      // an open Agents dialog's clocks
  $('#agentsdlg').addEventListener('close', () => { AGDLG.pane = null; AGDLG.view = null; });
  // Re-sync when the tab becomes visible: a sleeping tab may have lost the
  // stream before onerror fired.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') refresh().catch(() => {});
    markSeen();
  });
  window.addEventListener('focus', markSeen);
  // Scrolling brings panes on screen; that is when they become seen.
  $('#grid').addEventListener('scroll', markSeen, { passive: true });
  window.addEventListener('scroll', markSeen, { passive: true });
  window.addEventListener('resize', markSeen);
}

(async function boot() {
  try {
    await api('/api/state');
  } catch (e) {
    if (e.status === 401) return pair();       // not paired yet — expected
    $('#pair').classList.remove('hide');
    $('#pairnote').textContent = 'Corral Light is unreachable: ' + e.message;
    return;
  }
  start();
})();
