// Chromium regression for the production kill-switch lockout: the owner console must stay usable
// while the switch is on, the owner must be able to sign out, sign in and turn it off, and every
// ordinary client operation must be refused in the meantime.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { chromium } from 'playwright';

const BASE = process.env.GATEWAY_BASE || 'http://127.0.0.1:8789';
const OWNER = process.env.GATEWAY_OWNER_TOKEN || '';
const OUT = process.env.SHOT_DIR || '';
if (!OWNER) throw new Error('GATEWAY_OWNER_TOKEN is missing');

const steps = [];
const errors = [];
process.on('uncaughtException', (error) => {
  console.error('FAIL:', (error && error.stack) || String(error));
  process.exit(1);
});

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1280, height: 1000 } });
const page = await context.newPage();
page.on('pageerror', (error) => errors.push('pageerror: ' + error.message));
page.on('console', (message) => {
  // Deliberate 503/401 responses are asserted by the steps themselves; only script errors count.
  if (message.type() === 'error' && !message.text().includes('Failed to load resource')) {
    errors.push('console: ' + message.text());
  }
});
page.on('dialog', (dialog) => dialog.accept());

async function consoleFetch(path, body) {
  return page.evaluate(async ([url, payload]) => {
    const res = await fetch(url, {
      method: payload ? 'POST' : 'GET', credentials: 'include',
      headers: payload ? { 'content-type': 'application/json' } : {},
      body: payload ? JSON.stringify(payload) : undefined,
    });
    return { status: res.status, body: await res.text() };
  }, [path, body || null]);
}

// 1. the owner signs in through the real form
await page.goto(BASE + '/owner', { waitUntil: 'networkidle' });
await page.fill('#owner-token', OWNER);
await page.press('#owner-token', 'Enter');
await page.waitForSelector('#app:not(.hidden)', { timeout: 30000 });
await page.waitForSelector('#clients tr', { timeout: 30000 });
steps.push('owner signs in from the console form');

// 2. create a restricted synthetic client through the form
// RC.2-D (7f184a5) replaced the free-text `platforms` input with a `<select multiple>` filled
// from the bridge's platform registry through `/v1/owner/platforms`, so the picker is driven
// instead of typed into - typing into a select was the exact failure this step hit. The page is
// allowed to settle first because every `refresh()` re-renders that picker.
await page.waitForLoadState('networkidle');
const name = 'ks-browser-' + Date.now().toString(36);
await page.fill('#create-form [name=name]', name);
await page.fill('#create-form [name=scopes]', 'mcp.access rfq.read');
await page.selectOption('#create-form [name=platform_mode]', 'selected');
const picker = page.locator('#create-form [name=platforms]');
// The picker is filled after boot by `loadPlatforms()`; wait for the registry's answer instead
// of reading it the instant the client list renders.
await page.waitForFunction(() => [...document.querySelectorAll('#create-platforms option')]
  .some((option) => option.value === 'made-eg'), null, { timeout: 30000 }).catch(async (error) => {
  console.error('BODY:', (await page.innerText('body')).slice(0, 900));
  throw error;
});
const grants = await picker.locator('option').evaluateAll((nodes) => nodes.map((node) => node.value).filter(Boolean));
assert.ok(grants.includes('made-eg'), 'the bridge platform registry did not fill the grant picker: ' + grants.join('|'));
await picker.selectOption(['made-eg']);
await page.click('#create-form button[type=submit]');
await page.waitForFunction((label) => document.body.innerText.includes(label), name, { timeout: 30000 });
const secret = await page.innerText('#secret');
const token = (secret.match(/cli_[A-Za-z0-9_-]+\.[A-Za-z0-9._-]+/) || [])[0]
  || (secret.split('\n').map((line) => line.trim()).find((line) => line.length > 40) || '');
assert.ok(token, 'the issued token was not shown: ' + secret.slice(0, 200));
steps.push('restricted client created from the console');

// 3. the client is authorized while the switch is off
let verify = await consoleFetch('/v1/verify', { token, scope: 'rfq.read' });
assert.equal(verify.status, 200, verify.body);
steps.push('authorized client access before the switch');

// 4. enable the kill switch from the console
const killButton = page.locator('#controls button', { hasText: 'kill_switch' });
assert.equal((await killButton.innerText()).trim(), 'kill_switch: off');
await killButton.click();
await page.waitForFunction(() => {
  const button = [...document.querySelectorAll('#controls button')]
    .find((item) => item.textContent.startsWith('kill_switch'));
  return button && button.textContent.includes('on');
}, { timeout: 30000 });
steps.push('kill switch enabled from the console');

// 5. ordinary client operations are denied, including the service-key routes
verify = await consoleFetch('/v1/verify', { token, scope: 'rfq.read' });
assert.equal(verify.status, 503, verify.body);
assert.match(verify.body, /kill_switch_active/);
steps.push('client access denied while the switch is on');

// 6. the console still works: it can read clients, controls and audit
assert.ok(await page.isVisible('#app'));
const stillListed = await page.locator('#clients tr', { hasText: name }).count();
assert.equal(stillListed, 1, 'the client list disappeared while the switch was on');
const controls = await consoleFetch('/v1/controls');
assert.equal(controls.status, 200, controls.body);
const audit = await consoleFetch('/v1/audit');
assert.equal(audit.status, 200, audit.body);
const session = await consoleFetch('/v1/owner/session');
assert.equal(JSON.parse(session.body).authenticated, true);
steps.push('owner console stays functional with the switch on');

// 7. sign out and back in while the switch is active
await page.click('#logout');
await page.waitForSelector('#login:not(.hidden)', { timeout: 30000 });
const anonymous = await consoleFetch('/v1/clients');
assert.equal(anonymous.status, 401, anonymous.body);
assert.equal(JSON.parse(anonymous.body).error, 'owner_authentication_required');
await page.fill('#owner-token', OWNER);
await page.press('#owner-token', 'Enter');
await page.waitForSelector('#app:not(.hidden)', { timeout: 30000 });
steps.push('owner signs out and back in while the switch is on');

// 8. turn the switch off from the console
await page.locator('#controls button', { hasText: 'kill_switch' }).click();
await page.waitForFunction(() => {
  const button = [...document.querySelectorAll('#controls button')]
    .find((item) => item.textContent.startsWith('kill_switch'));
  return button && button.textContent.includes('off');
}, { timeout: 30000 });
steps.push('kill switch disabled from the console');

// 9. authorized access resumes
verify = await consoleFetch('/v1/verify', { token, scope: 'rfq.read' });
assert.equal(verify.status, 200, verify.body);
steps.push('authorized access resumes');

// 10. revoking the client is a real rejection
await page.locator('#clients tr', { hasText: name }).getByText('revoke').click();
await page.waitForTimeout(1200);
verify = await consoleFetch('/v1/verify', { token, scope: 'rfq.read' });
assert.equal(verify.status, 401, verify.body);
assert.match(verify.body, /revoked_or_disabled/);
steps.push('revoked client is rejected by the API');

if (OUT) {
  fs.mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: OUT + '/kill-switch.png', fullPage: true });
}
await browser.close();
assert.deepEqual(errors, [], 'browser reported errors: ' + errors.join('; '));
console.log(JSON.stringify({ ok: true, steps }));
