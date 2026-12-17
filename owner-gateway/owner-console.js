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
/* RC.2-D console modules */
section.subpanel{border-style:dashed;margin-top:12px}
.progress{height:8px;background:#0d1015;border:1px solid var(--line);border-radius:999px;overflow:hidden;margin:8px 0}
.progress > span{display:block;height:100%;background:var(--accent);width:0}
.actions{display:flex;flex-wrap:wrap;gap:6px}
.actions button{font-size:12px;padding:3px 7px}
input[type=date]{color-scheme:dark}
select[multiple]{min-width:260px;min-height:120px}
.badge{display:inline-block;padding:1px 6px;border:1px solid var(--line);border-radius:999px;font-size:11px}
.badge.revoked{color:var(--bad);border-color:var(--bad)}
.phrase{font-family:ui-monospace,monospace;background:#0d1015;border:1px dashed var(--line);padding:2px 6px;border-radius:4px}
table.tight td,table.tight th{padding:4px 6px}
.rich{min-height:70px;border:1px solid var(--line);border-radius:6px;padding:6px;background:#0d1015;overflow:auto}
.rich:focus{outline:2px solid #2c6cff55}
.toolbar button{font-size:12px;padding:2px 6px}
`;

/**
 * The two request panels, defined once.
 *
 * One list and one editor, built twice: a supplier request is stored exactly like an RFQ, so it
 * is administered exactly like one. `prefix` is the whole difference in the markup, which is what
 * keeps the two panels structurally identical instead of two drifting copies. The same array is
 * injected into the page script and rendered as markup, so the ids can never disagree with the
 * code that binds them.
 */
const REQUEST_PANELS = [
  {
    key: 'rfq', prefix: 'rfq', type: 'rfq', api: '/v1/owner/rfq', noun: 'request',
    title: 'RFQ administration', confirmDestructive: false,
    intro: 'Every request row lives at the engineer bridge. This panel relays one call per action '
      + 'and stores nothing; if the bridge refuses a call, its own error text is shown below.',
  },
  {
    key: 'supplier_request', prefix: 'sr', type: 'supplier_request',
    api: '/v1/owner/supplier-requests', noun: 'supplier request',
    title: 'Supplier requests', confirmDestructive: true,
    intro: 'A supplier request is a stored request record with its own type and an SR- reference, '
      + 'so it gets the same controls as an RFQ and its own list: it never appears in the RFQ '
      + 'panel, and the totals are reported separately.',
  },
];

/** `select` markup filled from the bridge registry by the page, never a hardcoded platform. */
function platformSelect(prefix, keepFirst) {
  return '<select name="target" id="' + prefix + '-filter-target" aria-label="Filter by platform">'
    + (keepFirst ? '<option value="">any target</option>' : '') + '</select>';
}
const SCRIPT = `
const state = { csrf: '', clients: [], controls: {}, targets: [], platforms: [], backups: [], servers: null, backupPoll: null, approvals: [], sectors: [], activeRequestPanel: 'rfq' };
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
  if (!response.ok) {
    const error = new Error((data && (data.error || data.detail)) || ('HTTP ' + response.status));
    // The status and the body travel with the error: a 428 names the approval it needs, and
    // the page must be able to offer exactly that control instead of a generic failure.
    error.status = response.status;
    error.payload = data || null;
    throw error;
  }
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
  renderKillSwitch();
  renderAiAccess();
  renderAudit(audit.items || []);
  await loadModules();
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
/* =====================================================================================
   RC.2-D module 1 — Backup & recovery center
   Every list, job, download and restore call goes to the Worker, which proxies the
   engineer bridge. Nothing about an RFQ is read or stored by this page.
   ===================================================================================== */
const RANGE_LABELS = [['today', 'today'], ['7d', 'last 7 days'], ['30d', 'last 30 days'],
  ['current_month', 'current month'], ['previous_month', 'previous month'],
  ['current_year', 'current year'], ['custom', 'custom range']];
const pad2 = (value) => String(value).padStart(2, '0');
function bytes(value) {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let v = n; let i = 0;
  while (v >= 1024 && i < units.length - 1) { v = v / 1024; i += 1; }
  return (i ? v.toFixed(1) : String(v)) + ' ' + units[i];
}
function cairoToday(date) {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Africa/Cairo', year: 'numeric',
    month: '2-digit', day: '2-digit' }).format(date || new Date());
}
function shiftDate(text, days) {
  const p = text.split('-').map(Number);
  const d = new Date(Date.UTC(p[0], p[1] - 1, p[2] + days));
  return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate());
}
function cairoOffset(date) {
  const p = new Intl.DateTimeFormat('en-US', { timeZone: 'Africa/Cairo', hourCycle: 'h23',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    second: '2-digit' }).formatToParts(date).reduce((acc, part) => { acc[part.type] = part.value; return acc; }, {});
  return Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour) % 24,
    Number(p.minute), Number(p.second)) - date.getTime();
}
function cairoMidnightUtc(text) {
  const p = text.split('-').map(Number);
  const guess = Date.UTC(p[0], p[1] - 1, p[2]);
  const first = guess - cairoOffset(new Date(guess));
  return guess - cairoOffset(new Date(first));
}
/** Same rule as the Worker: presets resolve in Africa/Cairo, transport is explicit UTC. */
function rangeFor(preset, from, to) {
  const today = cairoToday();
  let start = today; let end = today;
  if (preset === '7d') start = shiftDate(today, -6);
  else if (preset === '30d') start = shiftDate(today, -29);
  else if (preset === 'current_month') {
    const p = today.split('-').map(Number);
    start = p[0] + '-' + pad2(p[1]) + '-01';
    const nextFirst = p[1] === 12 ? (p[0] + 1) + '-01-01' : p[0] + '-' + pad2(p[1] + 1) + '-01';
    end = shiftDate(nextFirst, -1);
  } else if (preset === 'previous_month') {
    const p = today.split('-').map(Number);
    const firstThis = p[0] + '-' + pad2(p[1]) + '-01';
    end = shiftDate(firstThis, -1);
    start = end.slice(0, 8) + '01';
  } else if (preset === 'current_year') {
    start = today.slice(0, 4) + '-01-01';
    end = today.slice(0, 4) + '-12-31';
  } else if (preset === 'custom') {
    if (!/^\\d{4}-\\d{2}-\\d{2}$/.test(from || '') || !/^\\d{4}-\\d{2}-\\d{2}$/.test(to || '')) return null;
    if (from > to) return null;
    start = from; end = to;
  }
  return { start, end, utcFrom: new Date(cairoMidnightUtc(start)).toISOString(),
    utcTo: new Date(cairoMidnightUtc(shiftDate(end, 1))).toISOString() };
}
function renderRangeNote() {
  const preset = $('backup-preset').value;
  const custom = preset === 'custom';
  $('backup-from').classList.toggle('hidden', !custom);
  $('backup-to').classList.toggle('hidden', !custom);
  const range = rangeFor(preset, $('backup-from').value, $('backup-to').value);
  const box = $('backup-range');
  if (!range) {
    box.className = 'bad';
    box.textContent = 'Choose a start and end date in Africa/Cairo (start on or before end).';
    return;
  }
  box.className = 'muted';
  box.textContent = 'Display: ' + range.start + ' → ' + range.end + ' (Africa/Cairo, inclusive). ' +
    'UTC note: this is sent as ' + range.utcFrom + ' → ' + range.utcTo + ' (end exclusive).';
}
async function loadPlatforms() {
  const note = $('backup-note');
  try {
    const data = await api('/v1/owner/platforms');
    state.platforms = Array.isArray(data.items) ? data.items : [];
    renderPlatformPicker();
    note.className = 'muted';
    note.textContent = state.platforms.length + ' platforms loaded from the bridge registry.';
  } catch (error) {
    state.platforms = [];
    renderPlatformPicker();
    note.className = 'bad';
    note.textContent = 'platform registry unavailable: ' + String(error.message || error);
  }
}
function renderPlatformPicker() {
  const select = $('backup-platforms');
  select.textContent = '';
  for (const platform of state.platforms) {
    select.append(el('option', { value: platform.id,
      text: platform.name + ' (' + platform.id + ')' + (platform.enabled === false ? ' — disabled' : '') }));
  }
  if (!state.platforms.length) {
    select.append(el('option', { value: '', text: 'no platforms reported', disabled: '' }));
  }
  select.disabled = !state.platforms.length;
  // The same registry fills the credential grant and both request panels' pickers: one source,
  // five pickers, no hardcoded target anywhere in the page.
  for (const [id, keepFirst] of [['create-platforms', false], ['rfq-filter-target', true],
    ['rfq-target', false], ['sr-filter-target', true], ['sr-target', false]]) {
    const node = $(id);
    if (!node) continue;
    const first = keepFirst && node.firstElementChild ? node.firstElementChild.cloneNode(true) : null;
    node.textContent = '';
    if (first) node.append(first);
    for (const platform of state.platforms) node.append(el('option', { value: platform.id, text: platform.id }));
  }
}
async function loadBackups() {
  const note = $('backup-note');
  try {
    const data = await api('/v1/owner/backups');
    state.backups = Array.isArray(data.items) ? data.items : [];
    renderBackups();
  } catch (error) {
    state.backups = [];
    renderBackups();
    note.className = 'bad';
    note.textContent = 'backups unavailable: ' + String(error.message || error);
  }
}
function renderProgress(backup) {
  const box = $('backup-job');
  box.textContent = '';
  const percent = backup && backup.progress ? Number(backup.progress.percent) || 0 : 0;
  const bar = el('div', { class: 'progress' }, el('span'));
  bar.firstChild.style.width = Math.max(0, Math.min(100, percent)) + '%';
  box.append(el('div', { class: 'muted', text: (backup.id || '') + ' · ' + (backup.state || '') +
    ' · ' + percent + '% ' + ((backup.progress && backup.progress.phase) || '') }),
    bar, el('div', { class: 'muted', text: (backup.progress && backup.progress.message) || '' }));
}
function watchBackup(id) {
  if (state.backupPoll) clearInterval(state.backupPoll);
  const started = Date.now();
  state.backupPoll = setInterval(async () => {
    try {
      const backup = await api('/v1/owner/backups/' + encodeURIComponent(id));
      renderProgress(backup);
      if (['completed', 'failed', 'cancelled', 'verified'].includes(backup.state) || Date.now() - started > 900000) {
        clearInterval(state.backupPoll);
        state.backupPoll = null;
        await loadBackups();
      }
    } catch (error) {
      clearInterval(state.backupPoll);
      state.backupPoll = null;
      notice('backup status unavailable: ' + String(error.message || error), true);
    }
  }, 2000);
}
function renderBackups() {
  const body = $('backups');
  body.textContent = '';
  for (const backup of state.backups) {
    const actions = el('div', { class: 'actions' });
    const cancel = el('button', { class: 'ghost', text: 'cancel' });
    arm(cancel, 'confirm cancel', () => act(async () => {
      await api('/v1/owner/backups/' + backup.id + '/cancel', { method: 'POST', body: { confirm: 'CANCEL ' + backup.id } });
      await loadBackups();
    }, 'backup cancelled'));
    const verify = el('button', { class: 'ghost', text: 'verify' });
    verify.addEventListener('click', () => act(async () => {
      const result = await api('/v1/owner/backups/' + backup.id + '/verify', { method: 'POST', body: {} });
      notice('verify: ' + (result.verified ? 'sha256 matches' : 'mismatch or pending') +
        (result.sha256 ? ' (' + String(result.sha256).slice(0, 16) + '…)' : ''));
      await loadBackups();
    }, 'verification finished'));
    const download = el('button', { class: 'ghost', text: 'download link' });
    download.addEventListener('click', () => act(async () => {
      const link = await api('/v1/owner/backups/' + backup.id + '/download', { method: 'POST', body: {} });
      showDownload(backup.id, link);
    }, 'short-lived download link issued'));
    const restore = el('button', { class: 'bad', text: 'restore…' });
    restore.addEventListener('click', () => previewRestore(backup.id));
    actions.append(cancel, verify, download, restore);
    body.append(el('tr', {},
      el('td', {}, el('code', { text: backup.id || '—' }),
        el('div', { class: 'muted', text: backup.kind + ' · ' + (backup.created_at || '') })),
      el('td', { text: backup.state }),
      el('td', { class: 'muted', text: (backup.platforms || []).join(', ') || (backup.kind === 'full' ? 'all' : '—') }),
      el('td', { class: 'muted', text: backup.range && backup.range.start_date
        ? backup.range.start_date + ' → ' + backup.range.end_date + ' · ' + backup.range.timezone : '—' }),
      el('td', { class: 'muted', text: bytes(backup.size_bytes) }),
      el('td', {}, el('code', { text: (backup.sha256 || '—').slice(0, 16) })),
      el('td', { class: 'muted', text: backup.expires_at
        ? new Date(backup.expires_at).toLocaleString() : '—' }),
      el('td', {}, actions)));
  }
  if (!state.backups.length) body.append(el('tr', {}, el('td', { class: 'muted', colspan: '8', text: 'No backups reported by the bridge.' })));
}
function showDownload(id, link) {
  const box = $('download-box');
  box.classList.remove('hidden');
  box.textContent = '';
  const remaining = el('span', { class: 'muted' });
  const anchor = el('a', { href: link.url, target: '_blank', rel: 'noopener noreferrer',
    text: 'download ' + id });
  const expires = Number(link.expires_at);
  const tick = () => {
    const seconds = Math.max(0, Math.round((expires - Date.now()) / 1000));
    remaining.textContent = seconds > 0
      ? ' · valid for ' + Math.floor(seconds / 60) + 'm ' + pad2(seconds % 60) + 's'
      : ' · expired — request a new link';
    if (seconds <= 0) { anchor.removeAttribute('href'); anchor.className = 'bad'; }
  };
  tick();
  const timer = setInterval(tick, 1000);
  box.append(el('div', { text: 'Short-lived download link for ' + id + ' (issued by the bridge, single origin).' }),
    el('div', { class: 'row' }, anchor, remaining));
  setTimeout(() => clearInterval(timer), Math.max(1000, expires - Date.now() + 1000));
}
async function previewRestore(id) {
  const box = $('restore-preview');
  box.classList.remove('hidden');
  box.textContent = '';
  box.append(el('div', { text: 'Restore preview for ' + id + ' …' }));
  let plan = null;
  try {
    plan = await api('/v1/owner/backups/' + id + '/restore-preview', { method: 'POST', body: {} });
  } catch (error) {
    box.textContent = '';
    box.append(el('div', { class: 'bad', text: 'preview refused: ' + String(error.message || error) }));
    return;
  }
  const phrase = 'RESTORE ' + id;
  box.textContent = '';
  box.append(el('div', { text: 'Restore preview for ' + id }),
    el('div', { class: 'muted', text: (plan.plan && (plan.plan.summary || plan.plan.description)) ||
      'No summary returned; the bridge will restore the selected scope.' }));
  if (Array.isArray(plan.conflicts) && plan.conflicts.length) {
    box.append(el('div', { class: 'bad', text: 'Conflicts: ' + plan.conflicts.join(', ') }));
  }
  if (Array.isArray(plan.plan && plan.plan.platforms) && plan.plan.platforms.length) {
    box.append(el('div', { class: 'muted', text: 'Platforms in plan: ' + plan.plan.platforms.join(', ') }));
  }
  const input = el('input', { placeholder: 'type ' + phrase, size: '34', autocomplete: 'off' });
  const go = el('button', { class: 'bad', text: 'restore now' });
  go.addEventListener('click', async () => {
    if (input.value !== phrase) { notice('Type "' + phrase + '" exactly to confirm the restore.', true); return; }
    await act(async () => {
      await api('/v1/owner/backups/' + id + '/restore', { method: 'POST', body: { confirm: input.value } });
      box.classList.add('hidden');
    }, 'restore queued');
  });
  box.append(el('p', { class: 'muted', text: 'This replaces live data. A second, explicit confirmation is required.' }),
    el('div', { class: 'row' }, el('span', { class: 'muted', text: 'Type ' }),
      el('code', { class: 'phrase', text: phrase }), input, go));
}
function arm(button, label, run) {
  const original = button.textContent;
  let armed = false;
  let timer = null;
  button.addEventListener('click', () => {
    if (armed) {
      clearTimeout(timer);
      armed = false;
      button.textContent = original;
      button.classList.remove('bad');
      run();
      return;
    }
    armed = true;
    button.textContent = label;
    button.classList.add('bad');
    timer = setTimeout(() => {
      armed = false;
      button.textContent = original;
      button.classList.remove('bad');
    }, 8000);
  });
}

/* =====================================================================================
   RC.2-D module 2 — Server management center
   ===================================================================================== */
async function loadServers() {
  const note = $('server-note');
  try {
    const data = await api('/v1/owner/servers');
    state.servers = data;
    $('server-current').textContent = data.active_origin || 'not configured';
    $('server-source').textContent = data.active_origin ? '(' + (data.source || 'environment') + ')' : '';
    renderServers(data.servers || []);
    renderCredentials(data.credentials || [], data.servers || []);
    renderHistory(data.history || []);
    note.textContent = '';
  } catch (error) {
    note.className = 'bad';
    note.textContent = 'server registry unavailable: ' + String(error.message || error);
  }
}
function renderServers(rows) {
  const body = $('servers');
  body.textContent = '';
  for (const row of rows) {
    const actions = el('div', { class: 'actions' });
    const test = el('button', { class: 'ghost', text: 'probe' });
    test.addEventListener('click', () => act(async () => {
      const result = await api('/v1/owner/servers/' + row.id + '/probe', { method: 'POST', body: {} });
      notice(row.origin + ': ' + (result.reachable ? 'reachable' : 'unreachable') +
        ' · version ' + (result.version === null ? 'unreported' : result.version) +
        ' · ' + result.compatibility);
      await loadServers();
    }, 'candidate probed'));
    actions.append(test);
    if (row.state !== 'active') {
      const preview = el('button', { class: 'ghost', text: 'switch…' });
      preview.addEventListener('click', () => switchPreview(row.id));
      const revoke = el('button', { class: 'bad', text: 'revoke credential' });
      arm(revoke, 'confirm revoke', () => act(async () => {
        const host = row.origin.replace(/^https?:\\/\\//, '');
        await api('/v1/owner/servers/' + row.id + '/revoke-credential',
          { method: 'POST', body: { confirm: 'REVOKE ' + host, reason: 'revoked from the console' } });
        await loadServers();
      }, 'credential revoked for ' + row.origin));
      actions.append(preview, revoke);
    }
    body.append(el('tr', {},
      el('td', {}, el('code', { text: row.origin }), el('div', { class: 'muted', text: row.label || '' })),
      el('td', { text: row.state }),
      el('td', { class: 'muted', text: row.version === null ? '—' : 'v' + row.version }),
      el('td', { class: 'muted', text: row.last_probe_at ? (row.last_probe_ok ? 'ok' : 'failed') : 'never' }),
      el('td', { class: 'muted', text: row.dns }),
      el('td', {}, actions)));
  }
  if (!rows.length) body.append(el('tr', {}, el('td', { class: 'muted', colspan: '6',
    text: 'No replacement origin registered. The current origin comes from the Worker variable.' })));
}
function renderCredentials(rows, servers) {
  const body = $('credentials');
  body.textContent = '';
  for (const row of rows) {
    const server = servers.find((entry) => entry.origin === row.origin);
    const actions = el('div', { class: 'actions' });
    if (row.state === 'active' && server && server.state !== 'active') {
      const revoke = el('button', { class: 'bad', text: 'revoke' });
      arm(revoke, 'confirm revoke', () => act(async () => {
        const host = row.origin.replace(/^https?:\\/\\//, '');
        await api('/v1/owner/servers/' + server.id + '/revoke-credential',
          { method: 'POST', body: { confirm: 'REVOKE ' + host, reason: 'revoked from the credential list' } });
        await loadServers();
      }, 'credential revoked'));
      actions.append(revoke);
    }
    body.append(el('tr', {},
      el('td', {}, el('code', { text: row.origin })),
      el('td', {}, el('code', { text: row.fingerprint.slice(0, 24) + '…' })),
      el('td', {}, el('span', { class: 'badge' + (row.state === 'revoked' ? ' revoked' : ''),
        text: row.state })),
      el('td', { class: 'muted', text: row.revoked_at ? new Date(row.revoked_at).toLocaleString() : '—' }),
      el('td', { class: 'muted', text: row.reason || '' }),
      el('td', {}, actions)));
  }
  if (!rows.length) body.append(el('tr', {}, el('td', { class: 'muted', colspan: '6',
    text: 'No credential has been bound to a replacement origin yet.' })));
}
function renderHistory(rows) {
  const body = $('config-history');
  body.textContent = '';
  for (const row of rows) {
    body.append(el('tr', {},
      el('td', { class: 'muted', text: row.at }),
      el('td', { text: row.action }),
      el('td', {}, el('code', { class: 'muted', text: (row.from_origin || '—') + ' → ' + (row.to_origin || '—') })),
      el('td', { class: row.ok ? 'ok' : 'bad', text: row.ok ? 'ok' : 'refused' }),
      el('td', { class: 'muted', text: row.detail || '' })));
  }
  if (!rows.length) body.append(el('tr', {}, el('td', { class: 'muted', colspan: '5',
    text: 'No configuration change recorded yet.' })));
}
async function testConnectivity() {
  const box = $('server-test-result');
  box.className = 'muted';
  box.textContent = 'Testing TLS and /api/ai/status…';
  const result = await api('/v1/owner/servers/current/probe', { method: 'POST', body: {} });
  box.textContent = '';
  box.append(
    el('div', { text: 'origin ' + result.origin }),
    el('div', { class: result.tls ? 'ok' : 'bad', text: 'TLS: ' + (result.tls ? 'verified by the Worker fetch' : 'not https') }),
    el('div', { class: result.reachable ? 'ok' : 'bad', text: '/api/ai/status: ' +
      (result.reachable ? 'HTTP ' + result.status : 'unreachable' + (result.error ? ' (' + result.error + ')' : '')) }),
    el('div', { class: 'muted', text: 'service: ' + (result.service || 'unknown') +
      ' · version ' + (result.version === null ? 'unreported' : result.version) +
      ' · ' + result.latency_ms + ' ms' }));
}
async function readiness() {
  const table = $('server-readiness-table');
  const data = await api('/v1/owner/servers/readiness');
  table.classList.remove('hidden');
  const body = $('server-readiness');
  body.textContent = '';
  const rows = [{ ...data.active, state: 'active', compatibility: 'current' }].concat(data.candidates || []);
  for (const row of rows) {
    body.append(el('tr', {},
      el('td', {}, el('code', { text: row.origin })),
      el('td', { text: row.state }),
      el('td', { class: row.tls ? 'ok' : 'bad', text: row.tls ? 'yes' : 'no' }),
      el('td', { class: row.reachable ? 'ok' : 'bad', text: row.reachable ? 'yes' : 'no' }),
      el('td', { class: 'muted', text: row.version === null || row.version === undefined ? '—' : row.version }),
      el('td', { text: row.compatibility || 'unknown' }),
      el('td', { class: 'muted', text: row.latency_ms === undefined ? '—' : row.latency_ms + ' ms' }),
      el('td', { class: 'muted', text: row.platform_count === null || row.platform_count === undefined ? '—' : row.platform_count })));
  }
}
async function switchPreview(id) {
  const box = $('switch-preview');
  box.classList.remove('hidden');
  box.textContent = '';
  box.append(el('div', { text: 'Building switch preview…' }));
  let preview = null;
  try {
    preview = await api('/v1/owner/servers/' + id + '/switch-preview', { method: 'POST', body: {} });
  } catch (error) {
    box.textContent = '';
    box.append(el('div', { class: 'bad', text: 'preview refused: ' + String(error.message || error) }));
    return;
  }
  box.textContent = '';
  box.append(el('div', { text: 'Switch preview: ' + preview.from_origin + ' → ' + preview.to_origin }),
    el('div', { class: 'muted', text: 'TLS ' + (preview.checks.tls ? 'ok' : 'missing') +
      ' · status ' + preview.checks.status +
      ' · service ' + (preview.checks.service || 'unknown') +
      ' · version ' + (preview.checks.version === null ? 'unreported' : preview.checks.version) +
      ' (' + preview.checks.compatibility + ' vs active ' + (preview.checks.active_version === null ? 'unreported' : preview.checks.active_version) + ')' }),
    el('div', { class: 'muted', text: preview.note }));
  if (!preview.ready) {
    box.append(el('div', { class: 'bad', text: 'Blocked: ' + (preview.blockers || []).join(', ') }));
  }
  const phrase = preview.confirmation_phrase;
  const input = el('input', { placeholder: 'type ' + phrase, size: '40', autocomplete: 'off' });
  const go = el('button', { class: 'bad', text: 'activate' });
  go.disabled = !preview.ready;
  go.addEventListener('click', async () => {
    if (input.value !== phrase) { notice('Type "' + phrase + '" exactly to activate.', true); return; }
    await act(async () => {
      const done = await api('/v1/owner/servers/' + id + '/switch',
        { method: 'POST', body: { confirm: input.value } });
      box.classList.add('hidden');
      notice('active backend origin is now ' + done.active_origin +
        ' (was ' + done.previous_origin + ')');
      await loadServers();
    }, 'server switched');
  });
  box.append(el('p', { class: 'muted', text: 'No credential is sent to the new origin before this confirmation.' }),
    el('div', { class: 'row' }, el('span', { class: 'muted', text: 'Type ' }),
      el('code', { class: 'phrase', text: phrase }), input, go));
}
async function loadModules() {
  await Promise.allSettled([loadPlatforms(), loadBackups(), loadServers(), loadApprovals(), loadRequests(), loadSectors()]);
  renderKillSwitch();
  renderAiAccess();
}
/* =====================================================================================
   RC.2-D completion — remote administration

   Every control below is one call to a route that exists. The two the bridge does not publish
   are shown as refused, with the bridge's own words: the RFQ panel prints whatever the Worker
   relays, and the delete control says it needs a bridge route that does not exist yet.
   ===================================================================================== */
async function loadApprovals() {
  const note = $('approvals-note');
  try {
    const data = await api('/v1/owner/approvals');
    state.approvals = Array.isArray(data.items) ? data.items : [];
    if (data.csrf) state.csrf = data.csrf;
    renderApprovals();
    note.className = 'muted';
    note.textContent = state.approvals.length + ' pending sensitive operation(s). Each decision is bound to a client, ' +
      'a tool, a target and a parameter digest; approving here cannot be replayed for another operation.';
  } catch (error) {
    state.approvals = [];
    renderApprovals();
    note.className = 'bad';
    note.textContent = 'approvals unavailable: ' + String(error.message || error);
  }
}
function renderApprovals() {
  const body = $('approvals');
  body.textContent = '';
  for (const row of state.approvals) {
    const decide = (decision) => act(async () => {
      const done = await api('/v1/owner/approvals/decide', { method: 'POST', body: { id: row.id, decision } });
      return done;
    }, row.tool + ' ' + (decision === 'approve' ? 'approved' : 'rejected') + ' for ' + (row.target || row.client_id));
    const approve = el('button', { class: 'primary', text: 'approve' });
    approve.addEventListener('click', () => decide('approve'));
    const reject = el('button', { class: 'ghost bad', text: 'reject' });
    reject.addEventListener('click', () => {
      if (confirm('Reject ' + row.tool + ' for ' + row.target + '?')) decide('reject');
    });
    body.append(el('tr', {},
      el('td', { class: 'muted', text: new Date(Number(row.created)).toLocaleString() }),
      el('td', {}, el('strong', { text: row.tool }), el('div', { class: 'muted', text: row.client_id })),
      el('td', { text: row.target || '—' }),
      el('td', { class: 'muted', text: (row.reason || '').slice(0, 90) }),
      el('td', { class: 'muted', text: 'expires ' + new Date(Number(row.expires)).toLocaleTimeString() }),
      el('td', {}, el('div', { class: 'row' }, approve, reject))));
  }
  if (!state.approvals.length) {
    body.append(el('tr', {}, el('td', { class: 'muted', colspan: '6',
      text: 'No pending approval. A backend that needs a sensitive operation asks for one, and it appears here.' })));
  }
}
function renderKillSwitch() {
  const armed = state.controls.kill_switch === true;
  const box = $('killswitch-state');
  box.className = armed ? 'bad' : 'ok';
  box.textContent = armed
    ? 'ARMED — every client operation answers 503 kill_switch_active'
    : 'DISARMED — client operations are permitted';
  const button = $('killswitch-arm');
  button.textContent = armed ? 'disarm' : 'arm';
  button.className = armed ? 'ghost' : 'bad';
  $('killswitch-phrase').disabled = armed;
}
async function toggleKillSwitch() {
  const armed = state.controls.kill_switch === true;
  const phrase = 'ARM KILL SWITCH';
  if (!armed && $('killswitch-phrase').value !== phrase) {
    notice('Type "' + phrase + '" exactly to arm the kill switch.', true);
    return;
  }
  await act(async () => {
    const done = await api('/v1/controls', { method: 'POST', body: { key: 'kill_switch', value: !armed } });
    state.controls = done.controls || {};
    $('killswitch-phrase').value = '';
    renderControls();
    renderKillSwitch();
    notice(armed ? 'kill switch disarmed' : 'kill switch armed');
  }, 'kill switch updated');
}
const AI_CONTROLS = [['enable_gateway', 'gateway (client verification)'], ['enable_mcp', 'MCP access'],
  ['enable_chatgpt', 'ChatGPT access'], ['enable_hermes', 'Hermes access'],
  ['enable_platforms', 'platform connectors']];
function renderAiAccess() {
  const box = $('aiaccess');
  box.textContent = '';
  for (const [key, label] of AI_CONTROLS) {
    const on = state.controls[key] === true;
    const button = el('button', { class: on ? 'primary' : 'ghost', text: label + ': ' + (on ? 'allowed' : 'blocked') });
    button.addEventListener('click', () => act(async () => {
      const done = await api('/v1/controls', { method: 'POST', body: { key, value: !on } });
      state.controls = done.controls || {};
      renderControls();
      renderKillSwitch();
      renderAiAccess();
      notice(label + ' ' + (!on ? 'allowed' : 'blocked'));
    }, 'access updated'));
    box.append(button);
  }
  const body = $('aiaccess-clients');
  if (!body) return;
  body.textContent = '';
  const ai = state.clients.filter((client) => ['chatgpt', 'hermes'].includes(String(client.kind)));
  for (const client of ai) {
    body.append(el('tr', {}, el('td', { text: client.name }),
      el('td', {}, el('code', { text: client.id })),
      el('td', { text: client.kind }),
      el('td', { class: client.enabled ? 'ok' : 'bad', text: client.enabled ? 'enabled' : 'disabled' }),
      el('td', { class: 'muted', text: list(client.scopes).join(' ') })));
  }
  if (!ai.length) {
    body.append(el('tr', {}, el('td', { class: 'muted', colspan: '5',
      text: 'No ChatGPT or Hermes credential yet — create one with kind chatgpt or hermes above.' })));
  }
}
function editorValue(id) { return $(id) ? String($(id).value || '') : ''; }
/** Rich text stays in the page's own DOM: no library, no innerHTML from a server answer. */
function cleanHtml(html) {
  const box = document.createElement('div');
  box.innerHTML = String(html || '');
  for (const node of box.querySelectorAll('*')) {
    for (const attribute of [...node.attributes]) {
      if (/^on/i.test(attribute.name) || /^(src|href|xlink:href|srcdoc|formaction)$/i.test(attribute.name)) {
        node.removeAttribute(attribute.name);
      }
    }
  }
  for (const bad of box.querySelectorAll('script,iframe,object,embed,style,link,meta,form,input,button')) bad.remove();
  return box.innerHTML;
}
function richHtml(id) { return cleanHtml($(id) ? $(id).innerHTML : ''); }
/* =====================================================================================
   RC.2.1 — one request panel, two types

   A supplier request is the same stored record as an RFQ with a different type, so it gets the
   same panel — literally the same code, built twice — rather than a second implementation that
   could drift. Every call still goes to the Worker, which relays to the bridge; the type travels
   in the URL *and* is checked on every row the bridge returns, so a supplier request can never
   appear in the RFQ list or the other way round.
   ===================================================================================== */
// The same definitions the markup was rendered from: one list, two instances.
const REQUEST_PANELS = ${JSON.stringify(REQUEST_PANELS.map(({ key, prefix, type, api, noun, confirmDestructive }) => ({ key, prefix, type, api, noun, confirmDestructive })))};
const requestPanels = {};
function requestPanel(cfg) {
  const id = (name) => cfg.prefix + '-' + name;
  const node = (name) => $(id(name));
  const value = (name) => (node(name) ? String(node(name).value || '') : '');
  const model = { items: [], capabilities: {}, totals: {}, opened: null, mails: [],
    page: { limit: 20, offset: 0, total: 0, page: 1, hasMore: false } };

  function fill(entry) {
    const set = (name, text) => { if (node(name)) node(name).value = text; };
    set('id', entry ? entry.id : '');
    set('revision', entry ? String(entry.revision) : '0');
    set('reference', entry ? entry.reference : '');
    set('target', entry ? entry.target : (value('target') || ''));
    set('kind', entry ? entry.kind : 'supply');
    set('expiry', entry ? entry.expiry : '');
    for (const field of ['title', 'company', 'sector', 'location']) {
      for (const language of ['ar', 'en']) {
        const input = node(field + '-' + language);
        if (input) input.value = entry ? String((entry[field] || {})[language] || '') : '';
      }
    }
    for (const language of ['ar', 'en']) {
      const area = node('desc-' + language);
      if (area) area.innerHTML = cleanHtml(entry ? (entry.description || {})[language] || '' : '');
    }
    // The offer's own fields, when this panel has them. received_at defaults to today on a
    // new request: that is the one of them this page can honestly fill by itself.
    if (cfg.type === 'supplier_request') {
      for (const field of ['contact', 'products']) {
        for (const language of ['ar', 'en']) {
          const input = node(field + '-' + language);
          if (input) input.value = entry ? String((entry[field] || {})[language] || '') : '';
        }
      }
      for (const field of ['email', 'phone', 'whatsapp', 'website', 'source_platform']) {
        set(field.replace('_', '-'), entry ? String(entry[field] || '') : '');
      }
      set('received-at', entry ? String(entry.received_at || '') : new Date().toISOString().slice(0, 10));
    }
    if (node('editor-title')) {
      node('editor-title').textContent = entry
        ? 'Editing ' + entry.id + ' at revision ' + entry.revision
        : 'New ' + cfg.noun;
    }
    if (node('delete')) node('delete').disabled = !(entry && entry.id);
    model.opened = entry || null;
  }

  async function loadMails() {
    const body = node('mails');
    if (!body) return;
    const opened = editorValue(id('id'));
    if (!opened) {
      model.mails = [];
      body.textContent = '';
      body.append(el('tr', {}, el('td', { class: 'muted', colspan: '5',
        text: 'Open a ' + cfg.noun + ' to see the messages queued against it.' })));
      if (node('mail-note')) node('mail-note').textContent = 'no ' + cfg.noun + ' open';
      return;
    }
    try {
      const data = await api(cfg.api + '/' + encodeURIComponent(opened) + '/emails');
      model.mails = Array.isArray(data.items) ? data.items : [];
      if (node('mail-note')) {
        node('mail-note').className = 'muted';
        node('mail-note').textContent = model.mails.length + ' message(s) for ' + opened +
          ' · over ' + (data.bridge_route || 'the bridge') + '. A composed message is held, never sent.';
      }
    } catch (error) {
      model.mails = [];
      if (node('mail-note')) {
        node('mail-note').className = 'bad';
        node('mail-note').textContent = 'email pipeline refused by the bridge: ' + String(error.message || error);
      }
    }
    renderMails();
  }

  function renderMails() {
    const body = node('mails');
    if (!body) return;
    body.textContent = '';
    for (const mail of model.mails) {
      const act = (action) => {
        const run = async () => {
          try {
            const done = await api(cfg.api + '/' + encodeURIComponent(editorValue(id('id'))) +
              '/emails/' + encodeURIComponent(mail.id) + '/' + action, { method: 'POST', body: {} });
            notice(action + ' ' + mail.id + ' · ' + (done.state || 'updated'));
            await loadMails();
          } catch (error) { notice(String(error.message || error), true); }
        };
        return run;
      };
      const actions = el('div', { class: 'row' });
      for (const action of ['hold', 'release', 'send']) {
        const button = el('button', { class: 'ghost', type: 'button', text: action });
        if (action === 'send') {
          button.addEventListener('click', () => {
            if (confirm('Send ' + mail.id + ' to ' + mail.recipients.join(', ') + '?')) act('send')();
          });
        } else {
          button.addEventListener('click', act(action));
        }
        actions.append(button);
      }
      body.append(el('tr', {},
        el('td', {}, el('code', { text: mail.id })),
        el('td', { class: 'muted', text: mail.state || '—' }),
        el('td', { text: mail.subject || '—' }),
        el('td', { class: 'muted', text: (mail.recipients || []).join(', ') }),
        el('td', {}, actions)));
    }
    if (!model.mails.length) {
      body.append(el('tr', {}, el('td', { class: 'muted', colspan: '5',
        text: 'No message for this ' + cfg.noun + ' yet.' })));
    }
  }

  async function load() {
    const note = node('note');
    const params = new URLSearchParams();
    const form = node('search');
    if (form) {
      for (const [key, entry] of new FormData(form).entries()) {
        if (String(entry).trim()) params.set(key, String(entry).trim());
      }
    }
    params.set('limit', String(model.page.limit));
    params.set('offset', String(model.page.offset));
    try {
      const data = await api(cfg.api + '?' + params.toString());
      model.items = Array.isArray(data.items) ? data.items : [];
      model.capabilities = data.capabilities || {};
      model.totals = data.totals || {};
      model.page.total = Number(data.total) || model.items.length;
      model.page.page = Number(data.page) || 1;
      model.page.hasMore = Boolean(data.has_more);
      render();
      if (note) {
        note.className = 'muted';
        const from = model.page.total ? model.page.offset + 1 : 0;
        const other = cfg.type === 'supplier_request' ? model.totals.rfq : model.totals.supplier_request;
        note.textContent = from + '–' + (model.page.offset + model.items.length) + ' of ' +
          model.page.total + ' ' + cfg.noun + '(s) · page ' + model.page.page +
          ' · narrowed by the ' + (data.filtered_by || 'bridge') +
          ' over ' + (data.bridge_route || 'the bridge route') +
          ' · the type is applied by the ' + (data.type_filtered_by || 'console') +
          ' (' + (data.type_source || 'no discriminator') + ')' +
          (typeof other === 'number' && Number.isFinite(other)
            ? ' · ' + other + ' ' + (cfg.type === 'supplier_request' ? 'RFQ' : 'supplier request') + '(s) also stored'
            : '') +
          (data.probe && data.probe.available === false
            ? ' · /api/ai/supplier-requests: ' + data.probe.status + ' ' + data.probe.error : '');
      }
    } catch (error) {
      model.items = [];
      model.capabilities = {};
      render();
      if (note) {
        note.className = 'bad';
        note.textContent = (cfg.type === 'supplier_request'
          ? 'Supplier requests refused by the bridge: ' : 'RFQ administration refused by the bridge: ') +
          String(error.message || error);
      }
    }
    const remove = node('delete');
    if (remove) {
      remove.disabled = !editorValue(id('id'));
      remove.title = remove.disabled
        ? 'Open a ' + cfg.noun + ' from the table first.'
        : 'Soft delete at the bridge: the ' + cfg.noun + ' is archived and stays restorable.';
    }
    renderPage();
  }

  function renderPage() {
    const label = node('page');
    if (label) {
      label.textContent = 'page ' + model.page.page + ' · ' + model.page.total +
        ' matching ' + cfg.noun + '(s)';
    }
    if (node('prev')) node('prev').disabled = model.page.offset <= 0;
    if (node('next')) node('next').disabled = !model.page.hasMore;
  }

  function render() {
    const body = node('rows');
    if (!body) return;
    body.textContent = '';
    for (const row of model.items) {
      const open = el('button', { class: 'ghost', type: 'button', text: 'open' });
      open.addEventListener('click', () => act(() => openRequest(row.id), cfg.noun + ' loaded'));
      const edit = el('button', { class: 'ghost', type: 'button', text: 'edit' });
      edit.addEventListener('click', () => {
        fill(row);
        notice('editing ' + row.id + ' at revision ' + row.revision);
        loadMails();
      });
      const remove = el('button', { class: 'ghost bad', type: 'button', text: 'delete' });
      remove.addEventListener('click', () => {
        fill(row);
        notice('press delete again in the editor to remove ' + row.id);
        loadMails();
      });
      const restore = el('button', { class: 'ghost', type: 'button', text: 'restore' });
      restore.addEventListener('click', () => act(async () => {
        const done = await restoreRequest(row.id);
        if (done) await load();
        return done;
      }, cfg.noun + ' restored'));
      const actions = [open, edit];
      if (row.collection === 'archived') actions.push(restore); else actions.push(remove);
      body.append(el('tr', {},
        el('td', {}, el('code', { text: row.id }), el('div', { class: 'muted', text: row.reference || '' })),
        el('td', { text: row.title.en || row.title.ar }),
        el('td', { class: 'muted', text: row.company.en || row.company.ar }),
        el('td', { class: 'muted', text: row.sector.en || row.sector.ar }),
        el('td', { text: row.platform || '—' }),
        el('td', { text: row.status + ' · r' + row.revision + (row.collection === 'archived' ? ' · archived' : '') }),
        el('td', { class: 'muted', text: row.expiry || '—' }),
        el('td', { class: 'muted', text: row.updated_at || '—' }),
        el('td', {}, el('div', { class: 'row' }, actions))));
    }
    if (!model.items.length) {
      body.append(el('tr', {}, el('td', { class: 'muted', colspan: '9',
        text: 'No ' + cfg.noun + ' to show.' })));
    }
  }

  async function openRequest(ident) {
    const row = await api(cfg.api + '/' + encodeURIComponent(ident));
    if (row.request_type && row.request_type !== cfg.type) {
      notice(ident + ' is a ' + (row.request_type === 'rfq' ? 'RFQ' : row.request_type) +
        ', not a ' + cfg.noun + ' — it is listed in its own panel', true);
      return null;
    }
    fill(row);
    notice('opened ' + row.id + ' at revision ' + row.revision + ' (' + row.collection + ')');
    await loadMails();
    return row;
  }

  async function removeRequest() {
    const ident = editorValue(id('id'));
    if (!ident) { notice('open a ' + cfg.noun + ' from the table first', true); return; }
    const host = node('approval');
    // Typed confirmation for a destructive action, exactly as the kill switch and the backup
    // controls ask for it. The Worker enforces the same phrase on the supplier-request route.
    const phrase = 'DELETE ' + ident;
    if (cfg.confirmDestructive && editorValue(id('confirm')) !== phrase) {
      notice('type "' + phrase + '" in the confirmation field to delete ' + ident, true);
      return;
    }
    const run = async () => {
      try {
        const done = await api(cfg.api + '/' + encodeURIComponent(ident), { method: 'DELETE',
          body: cfg.confirmDestructive ? { confirm: phrase } : {} });
        notice('deleted ' + done.id + ' · archived, still restorable');
        fill(null);
        if (node('confirm')) node('confirm').value = '';
        await load();
        await loadMails();
      } catch (error) {
        if (approvalNeeded(error)) { approvalPanel(host, error, run, 'delete ' + ident); return; }
        notice(String(error.message || error), true);
      }
    };
    await run();
  }

  async function restoreRequest(ident) {
    try {
      const body = cfg.confirmDestructive ? { confirm: 'RESTORE ' + ident } : {};
      const done = await api(cfg.api + '/' + encodeURIComponent(ident) + '/restore',
        { method: 'POST', body });
      notice('restored ' + done.id + ' · ' + done.collection);
      return done;
    } catch (error) {
      if (approvalNeeded(error)) {
        approvalPanel(node('approval'), error, () => restoreRequest(ident), 'restore ' + ident);
        return null;
      }
      throw error;
    }
  }

  async function save() {
    const body = {
      id: editorValue(id('id')), revision: Number(value('revision') || 0),
      target: value('target'), kind: value('kind'), expiry: value('expiry'),
      reference: value('reference'),
    };
    for (const field of ['title', 'company', 'sector', 'location']) {
      body[field] = { ar: value(field + '-ar'), en: value(field + '-en') };
    }
    body.description = { ar: richHtml(id('desc-ar')), en: richHtml(id('desc-en')) };
    if (cfg.type === 'supplier_request') {
      for (const field of ['contact', 'products']) {
        body[field] = { ar: value(field + '-ar'), en: value(field + '-en') };
      }
      for (const field of ['email', 'phone', 'whatsapp', 'website', 'source_platform']) {
        body[field] = value(field.replace('_', '-'));
      }
      body.received_at = value('received-at');
    }
    if (!body.id) delete body.id;
    try {
      const saved = await api(cfg.api, { method: 'POST', body });
      notice('saved ' + saved.id + ' at revision ' + saved.revision + ' (' + saved.status + ')');
      fill(null);
      await load();
      await loadMails();
    } catch (error) { notice(String(error.message || error), true); }
  }

  async function publish(action) {
    const ident = editorValue(id('id'));
    if (!ident) { notice('open a ' + cfg.noun + ' from the table first', true); return; }
    try {
      const done = await api(cfg.api + '/' + encodeURIComponent(ident) + '/' + action,
        { method: 'POST', body: {} });
      notice(action + ' ' + ident + ': ' + (done.outcome || done.state || 'accepted') +
        (done.platform ? ' on ' + done.platform : ''));
      await load();
    } catch (error) { notice(String(error.message || error), true); }
  }

  async function review(decision) {
    const ident = editorValue(id('id'));
    if (!ident) { notice('open a ' + cfg.noun + ' from the table first', true); return; }
    try {
      const done = await api(cfg.api + '/' + encodeURIComponent(ident) + '/review',
        { method: 'POST', body: { decision } });
      notice(decision + ' ' + ident + ' recorded');
      await load();
      return done;
    } catch (error) { notice(String(error.message || error), true); return null; }
  }

  async function compose() {
    const ident = editorValue(id('id'));
    if (!ident) { notice('open a ' + cfg.noun + ' before composing a message', true); return; }
    const form = node('mail-form');
    if (!form) return;
    const data = new FormData(form);
    try {
      const created = await api(cfg.api + '/' + encodeURIComponent(ident) + '/emails', {
        method: 'POST', body: {
          subject: String(data.get('subject') || ''),
          body: String(data.get('body') || ''),
          recipients: String(data.get('recipients') || '').split(',').map((entry) => entry.trim()).filter(Boolean),
          hold: data.get('hold') === 'on',
        },
      });
      form.reset();
      notice('composed ' + created.id + ' · ' + (created.held ? 'held' : 'queued') +
        ' · sending is its own decision');
      await loadMails();
    } catch (error) { notice(String(error.message || error), true); }
  }

  return { cfg, model, fill, load, loadMails, render, renderMails, renderPage,
    open: openRequest, save, remove: removeRequest, restore: restoreRequest, publish, review, compose };
}

function bindRequestPanel(panel) {
  const { cfg } = panel;
  const id = (name) => cfg.prefix + '-' + name;
  const on = (name, event, handler) => { const node = $(id(name)); if (node) node.addEventListener(event, handler); };
  on('search', 'submit', (event) => { event.preventDefault(); act(panel.load, 'search applied'); });
  on('form', 'submit', (event) => { event.preventDefault(); panel.save(); });
  on('delete', 'click', () => panel.remove());
  on('publish', 'click', () => panel.publish('publish'));
  on('unpublish', 'click', () => panel.publish('unpublish'));
  on('review-approve', 'click', () => panel.review('approve'));
  on('review-reject', 'click', () => {
    if (confirm('Reject this ' + cfg.noun + '?')) panel.review('reject');
  });
  on('prev', 'click', async () => {
    panel.model.page.offset = Math.max(0, panel.model.page.offset - panel.model.page.limit);
    await panel.load();
  });
  on('next', 'click', async () => {
    if (!panel.model.page.hasMore) return;
    panel.model.page.offset += panel.model.page.limit;
    await panel.load();
  });
  on('page-size', 'change', async () => {
    panel.model.page.limit = Math.max(1, Math.min(Number(editorValue(id('page-size'))) || 20, 100));
    panel.model.page.offset = 0;
    await panel.load();
  });
  on('mail-form', 'submit', (event) => { event.preventDefault(); panel.compose(); });
  // The type switch: one place to administer requests, two lists that never mix.
  const switch_ = $(id('show'));
  if (switch_) {
    switch_.addEventListener('click', () => {
      state.activeRequestPanel = cfg.type;
      renderRequestSwitch();
      panel.load();
    });
  }
  const other = $(id('show-other'));
  if (other) {
    other.addEventListener('click', () => {
      state.activeRequestPanel = cfg.type === 'rfq' ? 'supplier_request' : 'rfq';
      renderRequestSwitch();
      const target = requestPanels[state.activeRequestPanel];
      if (target) target.load();
    });
  }
}

function renderRequestSwitch() {
  for (const panel of Object.values(requestPanels)) {
    const section = $(panel.cfg.prefix + '-panel');
    if (section) section.classList.toggle('hidden', state.activeRequestPanel !== panel.cfg.type);
    const active = $(panel.cfg.prefix + '-show');
    if (active) active.className = state.activeRequestPanel === panel.cfg.type ? 'primary' : 'ghost';
    const other = $(panel.cfg.prefix + '-show-other');
    if (other) other.className = 'ghost';
  }
  const counts = $('request-switch-counts');
  if (counts) {
    const rfq = requestPanels.rfq ? requestPanels.rfq.model.page.total : 0;
    const sr = requestPanels.supplier_request ? requestPanels.supplier_request.model.page.total : 0;
    counts.textContent = rfq + ' RFQ(s) · ' + sr + ' supplier request(s)';
  }
}

/* The one control that closes the measured gap: a refusal that names an approval is answered
   here, in the owner's own session, and then the exact call is retried once. */
function approvalNeeded(error) {
  return Boolean(error && error.status === 428 && error.payload && error.payload.approval);
}
async function approveAndRetry(approval, retry, label) {
  const filed = await api('/v1/owner/approvals', { method: 'POST', body: {
    tool: approval.tool, target: approval.target, params: approval.params || {},
    params_digest: approval.params_digest || '', decision: 'approve',
  } });
  notice(label + ' approved by ' + (filed.approved_by || 'the owner session') +
    ' · digest ' + String(filed.params_digest || '').slice(0, 12) + ' · single use');
  return retry();
}
function approvalPanel(host, error, retry, label) {
  host.textContent = '';
  const approval = error.payload.approval;
  const button = el('button', { class: 'primary', text: 'approve and retry' });
  button.addEventListener('click', () => act(async () => {
    host.classList.add('hidden');
    await approveAndRetry(approval, retry, label);
  }, label + ' completed after approval'));
  host.classList.remove('hidden');
  host.append(el('div', { text: 'This operation needs the owner\\'s approval: ' + approval.tool +
    ' on ' + approval.target + '.' }),
  el('div', { class: 'muted', text: 'The service identity cannot approve its own operation. ' +
    'Approving here files a single-use approval bound to digest ' +
    String(approval.params_digest || '').slice(0, 12) + ' and requested through ' +
    (approval.approve_via || 'POST /v1/owner/approvals') + '.' }),
  el('div', { class: 'row' }, button));
}
// The two panels, from one implementation. Both lists load at boot so the switch reports real
// counts; the switch itself only decides which panel is on screen.
for (const cfg of REQUEST_PANELS) {
  requestPanels[cfg.key] = requestPanel(cfg);
  bindRequestPanel(requestPanels[cfg.key]);
}
state.activeRequestPanel = 'rfq';
// Before the first list call, so the panel that is not active is never painted: the switch owns
// which list is on screen, from the first frame.
renderRequestSwitch();
async function loadRequests() {
  await Promise.allSettled([requestPanels.rfq.load(), requestPanels.supplier_request.load()]);
  renderRequestSwitch();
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
    platforms: Array.from(new FormData(event.target).getAll('platforms')).map((v) => String(v).trim()).filter(Boolean),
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
$('backup-refresh').addEventListener('click', () => act(loadBackups, 'backups reloaded'));
$('backup-preset').addEventListener('change', renderRangeNote);
$('backup-from').addEventListener('change', renderRangeNote);
$('backup-to').addEventListener('change', renderRangeNote);
$('backup-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  const preset = String(form.get('preset') || 'today');
  const body = { kind: String(form.get('kind') || 'full'), range: { preset } };
  if (preset === 'custom') {
    body.range.from = String(form.get('from') || '');
    body.range.to = String(form.get('to') || '');
  }
  if (body.kind === 'selective') {
    body.platforms = Array.from($('backup-platforms').selectedOptions)
      .map((option) => option.value).filter(Boolean);
  }
  try {
    const created = await api('/v1/owner/backups', { method: 'POST', body });
    notice('backup queued: ' + created.id + ' · ' + created.range.start_date + ' → ' +
      created.range.end_date + ' (Africa/Cairo)');
    renderProgress(created);
    watchBackup(created.id);
    await loadBackups();
  } catch (error) {
    // A full copy needs the owner's own approval. The bridge names the exact requirement, so
    // the panel offers the one control that closes it and retries the identical request.
    if (approvalNeeded(error)) {
      approvalPanel($('backup-approval'), error, () => submitBackup(body), 'full backup');
      notice('this backup needs the owner\\'s approval: approve it in the panel', true);
      return;
    }
    notice(String(error.message || error), true);
  }
});
async function submitBackup(body) {
  const created = await api('/v1/owner/backups', { method: 'POST', body });
  notice('backup queued: ' + created.id + ' · ' + created.kind);
  renderProgress(created);
  watchBackup(created.id);
  await loadBackups();
  return created;
}
$('server-test').addEventListener('click', () => act(testConnectivity, 'connectivity checked'));
$('server-readiness').addEventListener('click', () => act(readiness, 'readiness compared'));
$('killswitch-arm').addEventListener('click', toggleKillSwitch);
// Rich-text toolbar: no inline handler, no library, only a formatting command on the field it names.
for (const toolbar of document.querySelectorAll('.toolbar')) {
  toolbar.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-cmd]');
    if (!button) return;
    const field = $(toolbar.getAttribute('data-for'));
    if (!field) return;
    field.focus();
    document.execCommand(button.getAttribute('data-cmd'), false, null);
  });
}
$('server-register').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    const created = await api('/v1/owner/servers', {
      method: 'POST',
      body: { origin: String(form.get('origin') || '').trim(), label: String(form.get('label') || '').trim() },
    });
    event.target.reset();
    notice('candidate registered: ' + created.origin + ' · dns ' + created.dns + ' · no credential sent');
    await loadServers();
  } catch (error) { notice(String(error.message || error), true); }
});
/* =====================================================================================
   RC.2-F — sector administration
   Sectors are stored rows at the bridge now (seeded from the requests that already carry a
   label). This panel creates, renames and deletes them; every call is a bridge call, and a
   deletion that would orphan a live request is refused by the bridge with the request ids.
   ===================================================================================== */
async function loadSectors() {
  const note = $('sector-note');
  if (!note) return;
  try {
    const data = await api('/v1/owner/sectors');
    state.sectors = Array.isArray(data.items) ? data.items : [];
    renderSectors();
    note.className = 'muted';
    note.textContent = state.sectors.length + ' sector(s) on the bridge · ' +
      state.sectors.filter((row) => row.requests > 0).length + ' in use by a live request.';
  } catch (error) {
    state.sectors = [];
    renderSectors();
    note.className = 'bad';
    note.textContent = 'sector registry refused by the bridge: ' + String(error.message || error);
  }
}
function renderSectors() {
  const body = $('sector-rows');
  if (!body) return;
  body.textContent = '';
  for (const row of state.sectors) {
    const rename = el('button', { class: 'ghost', text: 'rename' });
    rename.addEventListener('click', () => act(async () => {
      const en = window.prompt('English label for ' + row.id, row.en);
      if (en === null) return;
      const ar = window.prompt('Arabic label for ' + row.id, row.ar);
      if (ar === null) return;
      await api('/v1/owner/sectors/' + encodeURIComponent(row.id),
        { method: 'PATCH', body: { ar: String(ar), en: String(en) } });
      await loadSectors();
    }, row.id + ' renamed'));
    const remove = el('button', { class: 'ghost bad', text: 'delete' });
    remove.addEventListener('click', () => act(async () => {
      const target = window.prompt('Reassign the live requests to a sector id, or leave blank to ' +
        'let the bridge refuse the deletion.', '');
      if (target === null) return;
      const body = String(target).trim() ? { reassign_to: String(target).trim() } : {};
      await api('/v1/owner/sectors/' + encodeURIComponent(row.id), { method: 'DELETE', body });
      await loadSectors();
    }, row.id + ' deleted'));
    body.append(el('tr', {},
      el('td', {}, el('code', { text: row.id }), el('div', { class: 'muted', text: row.source })),
      el('td', { text: row.en }), el('td', { dir: 'rtl', text: row.ar }),
      el('td', { text: String(row.requests) }), el('td', {}, el('div', { class: 'row' }, rename, remove))));
  }
  if (!state.sectors.length) {
    body.append(el('tr', {}, el('td', { class: 'muted', colspan: '5',
      text: 'The bridge reports no sector yet.' })));
  }
}
$('sector-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    const created = await api('/v1/owner/sectors', { method: 'POST',
      body: { ar: String(form.get('ar') || ''), en: String(form.get('en') || '') } });
    event.target.reset();
    notice('sector created: ' + created.id + ' (' + created.en + ')');
    await loadSectors();
  } catch (error) { notice(String(error.message || error), true); }
});
renderRangeNote();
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

/**
 * The offer's own fields — the ones a supplier request carries and an RFQ does not.
 *
 * `ai_bridge/central.py:_validate_supplier_request` requires every one of them by name, so the
 * panel asks for them instead of letting the bridge refuse the save after the fact. They are the
 * supplier's details, which means no default is invented for anything but the date the console
 * received the request.
 */
function offerFieldsHtml(p) {
  const id = (name) => '"' + p + '-' + name + '"';
  return '<div class="row"><input id=' + id('contact-ar') + ' dir="rtl" placeholder="جهة الاتصال (عربي)" size="34" aria-label="Contact Arabic">'
    + '<input id=' + id('contact-en') + ' placeholder="contact person (english)" size="34" aria-label="Contact English"></div>'
    + '<div class="row"><input id=' + id('products-ar') + ' dir="rtl" placeholder="المنتجات (عربي)" size="34" aria-label="Products Arabic">'
    + '<input id=' + id('products-en') + ' placeholder="products (english)" size="34" aria-label="Products English"></div>'
    + '<div class="row"><input id=' + id('email') + ' type="email" placeholder="supplier@example.com" size="28" aria-label="Supplier email">'
    + '<input id=' + id('phone') + ' placeholder="+20 100 000 0000" size="18" aria-label="Supplier phone">'
    + '<input id=' + id('whatsapp') + ' placeholder="whatsapp" size="18" aria-label="Supplier whatsapp"></div>'
    + '<div class="row"><input id=' + id('website') + ' placeholder="https://supplier.example (optional)" size="34" aria-label="Supplier website">'
    + '<input id=' + id('source-platform') + ' placeholder="source platform, e.g. made-eg" size="22" aria-label="Source platform">'
    + '<label class="muted" for=' + id('received-at') + '>received</label>'
    + '<input id=' + id('received-at') + ' type="date" aria-label="Received on"></div>';
}

/**
 * One request panel, rendered from the shared definition.
 *
 * `prefix` is the only thing that differs between the RFQ panel and the supplier-request panel,
 * which is the point: the structure, the controls and the ids are the same, so a test that runs
 * against one runs against the other, and a fix to one is a fix to both. A supplier request adds
 * its own offer fields (see `offerFieldsHtml`) because the bridge requires them.
 */
function requestPanelHtml(cfg) {
  const p = cfg.prefix;
  const id = (name) => '"' + p + '-' + name + '"';
  return '<section id="' + p + '-panel"><h2>' + cfg.title + '</h2>'
    + '<p class="muted">' + cfg.intro + '</p>'
    + '<form id="' + p + '-search" class="row">'
    + '<input name="q" placeholder="search id, title, company, sector, description" size="30" aria-label="Search ' + cfg.noun + 's">'
    + '<select name="status" aria-label="Filter by status"><option value="">any status</option>'
    + '<option value="pending_review">pending review</option><option value="approved">approved</option>'
    + '<option value="rejected">rejected</option><option value="published">published</option>'
    + '<option value="archived">archived</option></select>'
    + platformSelect(p, true)
    + '<input name="sector" placeholder="sector" size="10" aria-label="Filter by sector">'
    + '<select name="collection" aria-label="Filter by collection"><option value="active" selected>active</option>'
    + '<option value="archived">archived</option><option value="deleted">deleted</option>'
    + '<option value="any">any collection</option></select>'
    + '<input type="date" name="from" aria-label="Updated from"><input type="date" name="to" aria-label="Updated to">'
    + '<button class="ghost" type="submit">search</button></form>'
    + '<p id="' + p + '-note" class="muted" role="status">loading…</p>'
    + '<div class="row"><button id="' + p + '-prev" class="ghost" type="button" disabled>‹ previous</button>'
    + '<span id="' + p + '-page" class="muted">page 1</span>'
    + '<button id="' + p + '-next" class="ghost" type="button" disabled>next ›</button>'
    + '<select id="' + p + '-page-size" aria-label="Rows per page"><option>10</option>'
    + '<option selected>20</option><option>50</option><option>100</option></select></div>'
    + '<div id="' + p + '-approval" class="secret hidden" role="region" aria-live="polite"></div>'
    + '<table><thead><tr><th>id</th><th>title</th><th>company</th><th>sector</th><th>platform</th>'
    + '<th>state</th><th>deadline</th><th>updated</th><th></th></tr></thead><tbody id="' + p + '-rows"></tbody></table>'
    + '<h2 class="spaced">Editor</h2>'
    + '<p id="' + p + '-editor-title" class="muted">New ' + cfg.noun + '</p>'
    + '<form id="' + p + '-form" class="stack">'
    + '<input type="hidden" id="' + p + '-id" name="id">'
    + '<input type="hidden" id="' + p + '-revision" name="revision" value="0">'
    + '<input type="hidden" id="' + p + '-reference" name="reference">'
    + '<div class="row"><label class="muted" for="' + p + '-target">publish to</label>'
    + '<select id="' + p + '-target" name="target" aria-label="Publishing platform"></select>'
    + '<label class="muted" for="' + p + '-kind">kind</label><select id="' + p + '-kind" name="kind" aria-label="Request kind">'
    + '<option>supply</option><option>build</option><option>industry</option></select>'
    + '<label class="muted" for="' + p + '-expiry">deadline</label>'
    + '<input type="date" id="' + p + '-expiry" name="expiry" aria-label="Deadline"></div>'
    + '<div class="row"><input id="' + p + '-title-ar" dir="rtl" placeholder="العنوان (عربي)" size="34" aria-label="Title Arabic">'
    + '<input id="' + p + '-title-en" placeholder="title (english)" size="34" aria-label="Title English"></div>'
    + '<div class="row"><input id="' + p + '-company-ar" dir="rtl" placeholder="الشركة (عربي)" size="34" aria-label="Company Arabic">'
    + '<input id="' + p + '-company-en" placeholder="company (english)" size="34" aria-label="Company English"></div>'
    + '<div class="row"><input id="' + p + '-sector-ar" dir="rtl" placeholder="القطاع (عربي)" size="34" aria-label="Sector Arabic">'
    + '<input id="' + p + '-sector-en" placeholder="sector (english)" size="34" aria-label="Sector English"></div>'
    + '<div class="row"><input id="' + p + '-location-ar" dir="rtl" placeholder="الموقع (عربي)" size="34" aria-label="Location Arabic">'
    + '<input id="' + p + '-location-en" placeholder="location (english)" size="34" aria-label="Location English"></div>'
    + (cfg.type === 'supplier_request' ? offerFieldsHtml(p) : '')
    + '<label class="muted" for="' + p + '-desc-en">description (english) — rich text</label>'
    + '<div class="row toolbar" data-for="' + p + '-desc-en"><button type="button" data-cmd="bold">B</button>'
    + '<button type="button" data-cmd="italic">I</button>'
    + '<button type="button" data-cmd="unorderedlist">• list</button>'
    + '<button type="button" data-cmd="removeFormat">clear</button></div>'
    + '<div id="' + p + '-desc-en" class="rich" contenteditable="true" role="textbox" aria-multiline="true" aria-label="Description English"></div>'
    + '<label class="muted" for="' + p + '-desc-ar">الوصف (عربي) — rich text</label>'
    + '<div class="row toolbar" data-for="' + p + '-desc-ar"><button type="button" data-cmd="bold">B</button>'
    + '<button type="button" data-cmd="italic">I</button>'
    + '<button type="button" data-cmd="insertUnorderedList">• قائمة</button>'
    + '<button type="button" data-cmd="removeFormat">مسح</button></div>'
    + '<div id="' + p + '-desc-ar" class="rich" dir="rtl" contenteditable="true" role="textbox" aria-multiline="true" aria-label="Description Arabic"></div>'
    + '<div class="row spaced"><button class="primary" type="submit">save ' + cfg.noun + '</button>'
    + '<button id="' + p + '-delete" class="ghost bad" type="button" disabled>delete</button>'
    + (cfg.confirmDestructive
      ? '<input id="' + p + '-confirm" placeholder="type DELETE &lt;id&gt;" size="24" autocomplete="off" aria-label="Deletion confirmation phrase">'
      : '')
    + '<button id="' + p + '-publish" class="ghost" type="button">publish</button>'
    + '<button id="' + p + '-unpublish" class="ghost" type="button">unpublish</button>'
    + '<button id="' + p + '-review-approve" class="ghost" type="button" disabled title="no owner-service route at the bridge">approve</button>'
    + '<button id="' + p + '-review-reject" class="ghost bad" type="button" disabled title="no owner-service route at the bridge">reject</button>'
    + '</div>'
    + '<p class="muted">Delete is a real soft delete at the bridge: the ' + cfg.noun + ' is archived, '
    + 'stays restorable, and needs a single-use owner approval that this page files in your own '
    + 'session' + (cfg.confirmDestructive ? ', and a typed phrase before the call is made' : '')
    + '. Search, platform, status, sector, date and paging filters are applied by the bridge; the '
    + 'request type is applied by the Worker and reported on every answer. Publishing goes through '
    + 'the bridge\'s own route and its own refusal is shown verbatim. Rich text is sanitised in this '
    + 'page and refused again by the Worker and the bridge.</p></form>'
    + '<h2 class="spaced">Email pipeline</h2>'
    + '<p id="' + p + '-mail-note" class="muted">open a ' + cfg.noun + ' to see its messages</p>'
    + '<table class="tight"><thead><tr><th>message</th><th>state</th><th>subject</th>'
    + '<th>recipients</th><th></th></tr></thead><tbody id="' + p + '-mails"></tbody></table>'
    + '<form id="' + p + '-mail-form" class="row spaced">'
    + '<input name="subject" placeholder="subject" size="26" aria-label="Subject">'
    + '<input name="recipients" placeholder="supplier@example.com" size="26" aria-label="Recipients">'
    + '<input name="body" placeholder="message body" size="34" aria-label="Message body">'
    + '<label class="muted"><input type="checkbox" name="hold" checked> hold before sending</label>'
    + '<button class="ghost" type="submit">compose</button></form>'
    + '<p class="muted">Composing never sends: the message is created and held, and sending it is a '
    + 'separate call with its own confirmation. Both are the bridge\'s own email routes.</p>'
    + '</section>';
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
    '<label class="muted" for="create-platforms">platform grant (from the bridge registry)</label>' +
      '<select id="create-platforms" name="platforms" multiple size="4" aria-label="Platform grant"></select>',
    '<input name="expires_in_hours" placeholder="expiry hours" size="8">',
    '<input name="rate_limit" placeholder="rate 120" size="6" value="120">',
    '<button class="primary" type="submit">create</button></form>',
    '<p class="muted">A new secret is shown once, in this page only.</p></section>',
    '<section><h2>Security controls</h2><div id="controls" class="row"></div>',
    '<h2 class="spaced">Kill switch</h2>',
    '<p id="killswitch-state" class="muted" role="status">checking…</p>',
    '<div class="row"><span class="muted">Type</span><code class="phrase">ARM KILL SWITCH</code>' +
      '<input id="killswitch-phrase" placeholder="ARM KILL SWITCH" size="20" autocomplete="off" ' +
      'aria-label="Kill switch confirmation phrase"><button id="killswitch-arm" class="bad" type="button">arm</button></div>',
    '<p class="muted">Armed, every ordinary client operation answers 503 kill_switch_active. The console, ' +
      'owner sign-in and recovery stay reachable so the switch can always be turned back off.</p>',
    '<h2 class="spaced">ChatGPT and Hermes access</h2><div id="aiaccess" class="row"></div>',
    '<table class="tight"><thead><tr><th>Client</th><th>id</th><th>kind</th><th>state</th>' +
      '<th>scopes</th></tr></thead><tbody id="aiaccess-clients"></tbody></table>',
    '<h2 class="spaced">Pending sensitive operations</h2>',
    '<p id="approvals-note" class="muted">loading…</p>',
    '<table class="tight"><thead><tr><th>requested</th><th>operation</th><th>target</th>' +
      '<th>reason</th><th>expires</th><th>decision</th></tr></thead><tbody id="approvals"></tbody></table>',
    '<div class="row spaced">',
    '<button id="recovery-create" class="ghost">issue recovery code</button>',
    '<form id="recover-form" class="row"><input name="code" placeholder="recovery code" size="34">' +
      '<button class="ghost" type="submit">redeem</button></form></div></section>',
    '<section id="request-administration"><h2>Requests</h2>',
    '<p class="muted">One place to administer both kinds of stored request. The switch decides ' +
      'which list is on screen; the type is applied to every row this page shows and to every ' +
      'total it reports, so a supplier request never appears in the RFQ list or the reverse.</p>',
    '<div class="row"><button id="rfq-show" class="primary" type="button">RFQs</button>' +
      '<button id="sr-show" class="ghost" type="button">supplier requests</button>' +
      '<span id="request-switch-counts" class="muted" role="status"></span></div>',
    requestPanelHtml(REQUEST_PANELS[0]),
    requestPanelHtml(REQUEST_PANELS[1]),
    '</section>',
    '<section id="backup-panel"><h2>Backup &amp; recovery center</h2>',
    '<p id="backup-note" class="muted">loading the platform registry…</p>',
    '<div class="row"><button id="backup-refresh" class="ghost">reload backups</button></div>',
    '<table><thead><tr><th>Backup</th><th>State</th><th>Platforms</th><th>Range</th>' +
      '<th>Size</th><th>SHA-256</th><th>Expires</th><th>Actions</th></tr></thead>' +
      '<tbody id="backups"></tbody></table>',
    '<div id="backup-job"></div>',
    '<div id="backup-approval" class="secret hidden" role="region" aria-live="polite"></div>',
    '<div id="download-box" class="secret hidden" role="status"></div>',
    '<form id="backup-form" class="stack spaced">',
    '<div class="row"><select id="backup-kind" name="kind"><option value="full">full</option>' +
      '<option value="selective">selective</option></select>',
    '<select id="backup-preset" name="preset"><option value="today">today</option>' +
      '<option value="7d">last 7 days</option><option value="30d">last 30 days</option>' +
      '<option value="current_month">current month</option>' +
      '<option value="previous_month">previous month</option>' +
      '<option value="current_year">current year</option>' +
      '<option value="custom">custom range</option></select>',
    '<input type="date" id="backup-from" name="from" class="hidden" aria-label="from date">',
    '<input type="date" id="backup-to" name="to" class="hidden" aria-label="to date">',
    '<button class="primary" type="submit">create backup</button></div>',
    '<label class="muted" for="backup-platforms">platforms for a selective backup</label>',
    '<select id="backup-platforms" name="platforms" multiple size="8" aria-label="Platforms"></select>',
    '<p id="backup-range" class="muted"></p>',
    '<p class="muted">The picker is filled from the bridge platform registry, never from a list ' +
      'in this page. Dates are shown in Africa/Cairo; the request carries explicit UTC instants. ' +
      'Cancel and restore each require a second, explicit confirmation.</p></form>',
    '<div id="restore-preview" class="secret hidden" role="region" aria-live="polite"></div>',
    '</section>',
    '<section id="sector-panel"><h2>Sector administration</h2>',
    '<p class="muted">Sectors are stored rows at the bridge, seeded once from the requests that ' +
      'already carry a label so nothing disappeared when the resource was added. Creating, renaming ' +
      'and deleting are bridge writes under <code>sectors.write</code>, each with an audit row.</p>',
    '<p id="sector-note" class="muted" role="status">loading…</p>',
    '<form id="sector-form" class="row"><input name="en" placeholder="english label" size="24" ' +
      'required aria-label="English label"><input name="ar" dir="rtl" placeholder="التسمية بالعربية" ' +
      'size="24" required aria-label="Arabic label"><button class="primary" type="submit">' +
      'create sector</button></form>',
    '<table><thead><tr><th>sector</th><th>english</th><th>arabic</th><th>requests</th><th></th>' +
      '</tr></thead><tbody id="sector-rows"></tbody></table>',
    '<p class="muted">A deletion is refused while a live request still uses the sector; the bridge ' +
      'answers <code>409 sector_in_use</code> with the request ids. Passing a target sector id ' +
      'reassigns those requests through a real revision-bumping edit and then deletes the row.</p>',
    '</section>',
    '<section id="server-panel"><h2>Server management center</h2>',
    '<p class="muted">Current backend origin: <code id="server-current">…</code> ' +
      '<span id="server-source" class="muted"></span></p>',
    '<p id="server-note" class="muted"></p>',
    '<div class="row"><button id="server-test" class="ghost">test connectivity</button>' +
      '<button id="server-readiness" class="ghost">readiness comparison</button></div>',
    '<div id="server-test-result" class="muted"></div>',
    '<table id="server-readiness-table" class="tight hidden"><thead><tr><th>origin</th>' +
      '<th>state</th><th>TLS</th><th>reachable</th><th>version</th><th>compatibility</th>' +
      '<th>latency</th><th>platforms</th></tr></thead><tbody id="server-readiness"></tbody></table>',
    '<form id="server-register" class="row spaced">' +
      '<input name="origin" placeholder="https://new-origin.example" size="42" required ' +
      'autocomplete="off"><input name="label" placeholder="label" size="18" autocomplete="off">' +
      '<button class="ghost" type="submit">register origin</button></form>',
    '<p class="muted">Only an https origin without embedded credentials is accepted. Loopback, ' +
      'private ranges and reserved names are refused by the Worker, not by this page. The current ' +
      'service credential is never sent to a new origin before activation is confirmed.</p>',
    '<table><thead><tr><th>Origin</th><th>State</th><th>Version</th><th>Last probe</th>' +
      '<th>DNS</th><th>Actions</th></tr></thead><tbody id="servers"></tbody></table>',
    '<div id="switch-preview" class="secret hidden" role="region" aria-live="polite"></div>',
    '<h2 class="spaced">Credential revocations</h2>',
    '<table class="tight"><thead><tr><th>Origin</th><th>Fingerprint</th><th>State</th>' +
      '<th>Revoked</th><th>Reason</th><th></th></tr></thead>' +
      '<tbody id="credentials"></tbody></table>',
    '<h2 class="spaced">Configuration change history</h2>',
    '<table class="tight"><thead><tr><th>at</th><th>action</th><th>from → to</th>' +
      '<th>result</th><th>detail</th></tr></thead><tbody id="config-history"></tbody></table>',
    '</section>',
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
