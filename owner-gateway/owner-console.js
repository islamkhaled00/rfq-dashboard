/**
 * Independent owner console, served from the Worker's own origin.
 *
 * The Owner Master credential is entered here and nowhere else: this document and its script
 * are delivered by the independent Cloudflare Worker, so the engineer-hosted RFQ Desk
 * application can never read the field, the response or the session cookie.
 *
 * Constraints this file is built around:
 *  - no third-party scripts, no CDN, no inline event handlers (CSP with a per-response nonce);
 *  - the Owner Master never leaves this origin and is never stored: only a short-lived
 *    admin session cookie (HttpOnly, SameSite=Strict, 15 minutes) is kept;
 *  - every mutation carries the CSRF token derived from that session;
 *  - framing is refused, so the page cannot be click-jacked by another origin.
 */
const STYLE = `
.spacer { flex: 1; }
.stack { display: grid; gap: 16px; }
.spaced { margin-top: 14px; }

:root{color-scheme:light dark;--bg:#0f1115;--card:#171b22;--line:#2a313c;--text:#e6e9ef;--muted:#9aa4b2;--accent:#7dd3fc;--bad:#f87171;--ok:#4ade80}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 ui-sans-serif,system-ui,'Segoe UI',sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;align-items:center;gap:12px;padding:14px 20px;border-bottom:1px solid var(--line)}
h1{font-size:16px;margin:0;font-weight:600}main{padding:20px;display:grid;gap:16px;max-width:1100px}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px}
h2{font-size:14px;margin:0 0 10px;font-weight:600;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500}code{font-family:ui-monospace,monospace;font-size:12px}
input,select,button{font:inherit;padding:6px 8px;border-radius:6px;border:1px solid var(--line);background:#0d1015;color:var(--text)}
button{cursor:pointer}button.primary{background:var(--accent);border-color:var(--accent);color:#04121b;font-weight:600}
button.ghost{background:transparent}button:disabled{opacity:.5;cursor:not-allowed}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.muted{color:var(--muted)}.bad{color:var(--bad)}.ok{color:var(--ok)}
.secret{margin-top:10px;padding:10px;border:1px dashed var(--accent);border-radius:8px}
.hidden{display:none!important}
`;

const SCRIPT = `
const state = { csrf: '', clients: [], controls: {}, targets: [] };
// The list API always returns arrays, but a stale page or an intermediary might not: treat any
// other shape as an empty list so rendering can never throw.
function list(value) {
  if (Array.isArray(value)) return value.filter((entry) => typeof entry === 'string');
  if (typeof value === 'string' && value.trim().startsWith('[')) {
    try { const parsed = JSON.parse(value); return Array.isArray(parsed) ? parsed : []; } catch { return []; }
  }
  return [];
}
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'text') node.textContent = v;
    else if (k === 'html') node.innerHTML = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined) node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid) node.append(kid);
  return node;
};
async function api(path, options = {}) {
  const init = { method: options.method || 'GET', credentials: 'same-origin', headers: {} };
  if (init.method !== 'GET') {
    init.headers['content-type'] = 'application/json';
    init.headers['x-csrf'] = state.csrf;
    init.body = JSON.stringify(options.body || {});
  }
  const response = await fetch(path, init);
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  if (!response.ok) throw new Error((data && (data.error || data.detail)) || ('HTTP ' + response.status));
  return data || {};
}
function notice(message, bad) {
  const box = $('notice');
  box.textContent = message;
  box.className = bad ? 'bad' : 'ok';
}
async function boot() {
  try {
    const session = await api('/v1/owner/session');
    if (!session.authenticated) return showLogin();
    state.csrf = session.csrf;
    $('who').textContent = 'owner session · expires ' + new Date(session.expires_at * 1000).toLocaleTimeString();
    $('login').classList.add('hidden');
    $('app').classList.remove('hidden');
    await refresh();
  } catch (error) {
    showLogin();
    notice(String(error.message || error), true);
  }
}
function showLogin() {
  $('app').classList.add('hidden');
  $('login').classList.remove('hidden');
  $('who').textContent = '';
}
async function refresh() {
  const [clients, controls, audit] = await Promise.all([
    api('/v1/clients'), api('/v1/controls'), api('/v1/audit'),
  ]);
  state.clients = clients.items || [];
  state.controls = controls.controls || {};
  renderClients();
  renderControls();
  renderAudit(audit.items || []);
}
function renderClients() {
  const body = $('clients');
  body.innerHTML = '';
  for (const c of state.clients) {
    const actions = el('div', { class: 'row' });
    const enable = el('button', { class: 'ghost', text: c.enabled ? 'disable' : 'enable' });
    enable.addEventListener('click', () => act(() => api('/v1/clients/' + c.id + '/enable',
      { method: 'POST', body: { enabled: !c.enabled } }), 'client ' + (c.enabled ? 'disabled' : 'enabled')));
    const rotate = el('button', { class: 'ghost', text: 'rotate' });
    rotate.addEventListener('click', () => act(async () => {
      const issued = await api('/v1/clients/' + c.id + '/rotate', { method: 'POST' });
      revealSecret(c.id, issued.token);
    }, 'secret rotated for ' + c.id));
    const revoke = el('button', { class: 'ghost bad', text: 'revoke' });
    revoke.addEventListener('click', () => {
      if (confirm('Revoke ' + c.id + ' permanently?')) act(() => api('/v1/clients/' + c.id + '/revoke',
        { method: 'POST' }), 'client revoked');
    });
    const mode = el('select');
    for (const value of ['none', 'selected', 'all']) {
      mode.append(el('option', { value, text: value, selected: c.platform_mode === value ? '' : null }));
    }
    const platforms = el('input', { value: list(c.platforms).join(','), placeholder: 'made-eg,tenders-sa' });
    const save = el('button', { class: 'ghost', text: 'save grant' });
    save.addEventListener('click', () => act(() => api('/v1/clients/' + c.id + '/platforms', {
      method: 'POST',
      body: { platform_mode: mode.value,
        platforms: platforms.value.split(',').map((v) => v.trim()).filter(Boolean) },
    }), 'grant updated'));
    actions.append(enable, rotate, revoke);
    const grantRow = el('div', { class: 'row' }, mode, platforms, save);
    const cell = el('td', {}, el('div', { class: 'row' }, el('strong', { text: c.name }),
      el('code', { class: 'muted', text: c.id })), el('div', { class: 'muted',
      text: c.kind + ' · mode ' + c.platform_mode + ' · ' + (c.enabled ? 'enabled' : 'disabled') +
        (c.revoked ? ' · revoked' : '') + ' · expires ' + (c.expires_at ? new Date(c.expires_at).toLocaleDateString() : 'never') }),
      actions, grantRow);
    body.append(el('tr', {}, cell,
      el('td', { class: 'muted', text: list(c.scopes).join(' ') }),
      el('td', { class: 'muted', text: c.last_used ? new Date(c.last_used).toLocaleString() : '—' })));
  }
  if (!state.clients.length) body.append(el('tr', {}, el('td', { class: 'muted', text: 'No clients yet.' })));
}
function renderControls() {
  const box = $('controls');
  box.innerHTML = '';
  for (const [key, value] of Object.entries(state.controls)) {
    const button = el('button', { class: value ? 'primary' : 'ghost', text: key + ': ' + (value ? 'on' : 'off') });
    button.addEventListener('click', () => act(() => api('/v1/controls',
      { method: 'POST', body: { key, value: !value } }), key + ' toggled'));
    box.append(button);
  }
}
function renderAudit(rows) {
  const body = $('audit');
  body.innerHTML = '';
  for (const row of rows.slice(0, 50)) {
    body.append(el('tr', {}, el('td', { class: 'muted', text: row.at }),
      el('td', { text: row.client || '' }), el('td', { text: row.action }),
      el('td', { class: row.ok ? 'ok' : 'bad', text: row.ok ? 'ok' : 'denied' }),
      el('td', { class: 'muted', text: row.detail || '' })));
  }
}
async function act(fn, message) {
  try { await fn(); notice(message); await refresh(); }
  catch (error) { notice(String(error.message || error), true); }
}
function revealSecret(id, token) {
  const box = $('secret');
  box.classList.remove('hidden');
  box.textContent = '';
  box.append(el('div', { text: 'New secret for ' + id + ' — shown once, copy it now.' }),
    el('code', { text: token }), el('div', { class: 'muted', text: 'It cannot be retrieved again.' }));
}
$('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('login-error').textContent = '';
  try {
    const result = await api('/v1/owner/login', { method: 'POST', body: { token: $('owner-token').value } });
    $('owner-token').value = '';
    state.csrf = result.csrf;
    await boot();
  } catch (error) {
    $('login-error').textContent = 'Refused: ' + String(error.message || error);
  }
});
$('logout').addEventListener('click', async () => {
  try { await api('/v1/owner/logout', { method: 'POST' }); } catch { /* ignore */ }
  state.csrf = '';
  showLogin();
});
$('refresh').addEventListener('click', () => act(refresh, 'refreshed'));
$('create-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  const body = {
    name: form.get('name'), kind: form.get('kind'),
    scopes: String(form.get('scopes') || '').split(/\\s+/).filter(Boolean),
    platforms: String(form.get('platforms') || '').split(',').map((v) => v.trim()).filter(Boolean),
    platform_mode: form.get('platform_mode'),
    expires_in_hours: form.get('expires_in_hours') ? Number(form.get('expires_in_hours')) : null,
    rate_limit: Number(form.get('rate_limit') || 120),
  };
  try {
    const created = await api('/v1/clients', { method: 'POST', body });
    revealSecret(created.id, created.token);
    notice('client created');
    await refresh();
  } catch (error) { notice(String(error.message || error), true); }
});
$('recovery-create').addEventListener('click', () => act(async () => {
  const created = await api('/v1/recovery', { method: 'POST' });
  const box = $('secret');
  box.classList.remove('hidden');
  box.textContent = '';
  box.append(el('div', { text: 'Recovery code — valid 15 minutes, single use.' }),
    el('code', { text: created.code }));
}, 'recovery code issued'));
$('recover-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const code = new FormData(event.target).get('code');
  try { await api('/v1/recover', { method: 'POST', body: { code } }); notice('recovered'); await refresh(); }
  catch (error) { notice(String(error.message || error), true); }
});
boot();
setInterval(() => { if (!$('app').classList.contains('hidden')) boot(); }, 60000);
`;

export function consoleHeaders(nonce, https) {
  const headers = {
    'content-type': 'text/html; charset=utf-8',
    'content-security-policy':
      "default-src 'none'; script-src 'nonce-" + nonce + "'; style-src 'nonce-" + nonce +
      "'; connect-src 'self'; img-src 'none'; font-src 'none'; frame-ancestors 'none'; " +
      "base-uri 'none'; form-action 'self'",
    'x-frame-options': 'DENY',
    'referrer-policy': 'no-referrer',
    'x-content-type-options': 'nosniff',
    'cache-control': 'no-store',
    'permissions-policy': 'geolocation=(), camera=(), microphone=()',
  };
  if (https) headers['strict-transport-security'] = 'max-age=31536000; includeSubDomains';
  return headers;
}

/** Server-side list normaliser: the Worker's own rows are arrays, but never assume it. */
function asList(value) {
  if (Array.isArray(value)) return value.filter((entry) => typeof entry === 'string');
  if (typeof value === 'string' && value.trim().startsWith('[')) {
    try { const parsed = JSON.parse(value); return Array.isArray(parsed) ? parsed : []; } catch { return []; }
  }
  return [];
}

export function consoleHtml(nonce) {
  const shell = [
    '<!doctype html><html lang="en"><head><meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width,initial-scale=1">',
    '<meta name="robots" content="noindex,nofollow">',
    '<title>RFQ Desk — owner gateway</title>',
    '<style nonce="' + nonce + '">' + STYLE + '</style></head><body>',
    '<header><h1>Owner gateway</h1><span id="who" class="muted"></span>',
    '<span class="spacer"></span>',
    '<button id="refresh" class="ghost">refresh</button>',
    '<button id="logout" class="ghost">sign out</button></header>',
    '<main>',
    '<div id="notice" role="status"></div>',
    '<section id="login">',
    '<h2>Independent owner sign-in</h2>',
    '<p class="muted">The Owner Master credential is entered only on this origin. ' +
      'It is never sent to, or readable by, the RFQ Desk application.</p>',
    '<form id="login-form" class="row"><input id="owner-token" type="password" ' +
      'autocomplete="current-password" placeholder="Owner Master credential" size="40" required>',
    '<button class="primary" type="submit">sign in</button></form>',
    '<p id="login-error" class="bad"></p>',
    '</section>',
    '<section id="app" class="hidden stack">',
    '<div id="secret" class="secret hidden"></div>',
    '<section><h2>Clients</h2><table><thead><tr><th>Client</th><th>Scopes</th>' +
      '<th>Last used</th></tr></thead><tbody id="clients"></tbody></table></section>',
    '<section><h2>Create a client</h2><form id="create-form" class="row">',
    '<input name="name" placeholder="name" required>',
    '<select name="kind"><option>chatgpt</option><option>hermes</option><option>employee</option>' +
      '<option>reporting</option><option>engineer</option><option>owner</option></select>',
    '<input name="scopes" placeholder="mcp.access rfq.read" size="30" required>',
    '<select name="platform_mode"><option value="none">none</option>' +
      '<option value="selected">selected</option><option value="all">all</option></select>',
    '<input name="platforms" placeholder="made-eg,tenders-sa" size="22">',
    '<input name="expires_in_hours" placeholder="expiry hours" size="8">',
    '<input name="rate_limit" placeholder="rate 120" size="6" value="120">',
    '<button class="primary" type="submit">create</button></form>',
    '<p class="muted">A new secret is shown once, in this page only.</p></section>',
    '<section><h2>Security controls</h2><div id="controls" class="row"></div>',
    '<div class="row spaced">',
    '<button id="recovery-create" class="ghost">issue recovery code</button>',
    '<form id="recover-form" class="row"><input name="code" placeholder="recovery code" size="34">' +
      '<button class="ghost" type="submit">redeem</button></form></div></section>',
    '<section><h2>Recent audit</h2><table><thead><tr><th>at</th><th>client</th><th>action</th>' +
      '<th>result</th><th>detail</th></tr></thead><tbody id="audit"></tbody></table></section>',
    '</section></main>',
    '<script nonce="' + nonce + '">' + SCRIPT + '</script></body></html>',
  ];
  return shell.join('');
}

/**
 * Consent screen. Every value shown here was re-read from the Worker's own registry by the
 * caller (`consentTransaction`); the hidden fields are re-validated again on submit, so a
 * tampered form cannot widen what the owner is approving.
 */
export function consentHtml(nonce, view) {
  const esc = (value) => String(value === undefined || value === null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
  const tx = view.transaction || {};
  const hidden = ['client_id', 'redirect_uri', 'scopes', 'challenge', 'tx', 'state', 'audience']
    .map((key) => '<input type="hidden" name="' + key + '" value="' + esc(
      key === 'scopes' ? asList(tx.scopes).join(' ') : tx[key]) + '">').join('');
  const rows = [
    ['Client', esc(tx.client_name) + ' (' + esc(tx.client_id) + ')'],
    ['Client type', esc(tx.kind)],
    ['Activation', tx.enabled ? 'active' : 'NOT ACTIVE'],
    ['Redirect destination', '<code>' + esc(tx.redirect_uri) + '</code>'],
    ['Resource / audience', '<code>' + esc(tx.audience) + '</code>'],
    ['Platform access', esc(tx.platform_mode) + (tx.platforms && tx.platforms.length
      ? ' (' + esc(asList(tx.platforms).join(', ')) + ')' : '')],
    ['Requested scopes', asList(tx.scopes).map((scope) => '<code>' + esc(scope) + '</code>').join(' ')],
    ['Offline access (refresh token)', tx.offline ? 'yes' : 'no'],
  ].map((pair) => '<tr><th>' + pair[0] + '</th><td>' + pair[1] + '</td></tr>').join('');
  const sensitive = (tx.sensitive && tx.sensitive.length)
    ? '<p class="bad">Includes sensitive permissions: ' + esc(asList(tx.sensitive).join(', ')) + '</p>' : '';
  const body = view.error
    ? '<section><h2>This authorization request cannot be approved</h2>' +
      '<p class="bad">' + esc(view.error) + '</p>' +
      '<p class="muted">Nothing was granted. Return to the client and try again, or contact the owner.</p></section>'
    : !view.authenticated
      ? '<section><h2>Independent owner sign-in</h2>' +
        '<p class="muted">Sign in on this origin to review the authorization request. ' +
        'The Owner Master credential is never entered anywhere else.</p>' +
        '<form id="consent-login" class="row">' +
        '<input id="owner-token" type="password" autocomplete="current-password" ' +
        'placeholder="Owner Master credential" size="40" required>' +
        '<button class="primary" type="submit">sign in</button></form>' +
        '<p id="login-error" class="bad"></p></section>'
      : '<section><h2>Authorize this client?</h2>' +
        '<table><tbody>' + rows + '</tbody></table>' + sensitive +
        '<form method="post" action="/v1/owner/consent" class="row spaced">' +
        '<input type="hidden" name="csrf" value="' + esc(view.csrf) + '">' + hidden +
        '<button class="primary" name="action" value="approve" type="submit">approve</button>' +
        '<button class="ghost bad" name="action" value="reject" type="submit">reject</button>' +
        '</form>' +
        '<p class="muted">Approving records exactly the values above on this origin. ' +
        'The RFQ Desk backend cannot create or widen them.</p></section>';
  const loginScript = view.authenticated || view.error ? '' :
    '<script nonce="' + nonce + '">document.getElementById("consent-login")' +
    '.addEventListener("submit",async function(event){event.preventDefault();' +
    'const box=document.getElementById("login-error");box.textContent="";' +
    'try{const response=await fetch("/v1/owner/login",{method:"POST",headers:{"content-type":"application/json"},' +
    'body:JSON.stringify({token:document.getElementById("owner-token").value})});' +
    'if(!response.ok){const data=await response.json().catch(function(){return{}});' +
    'throw new Error(data.error||("HTTP "+response.status))}location.reload();}' +
    'catch(error){box.textContent="Refused: "+String(error.message||error)}});</script>';
  return [
    '<!doctype html><html lang="en"><head><meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width,initial-scale=1">',
    '<meta name="robots" content="noindex,nofollow">',
    '<title>RFQ Desk — owner consent</title>',
    '<style nonce="' + nonce + '">' + STYLE + '</style></head><body>',
    '<header><h1>Owner consent</h1></header><main>' + body + '</main>',
    loginScript, '</body></html>',
  ].join('');
}
