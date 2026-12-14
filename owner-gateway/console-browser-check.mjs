// Real-browser check of the owner console against a running `wrangler dev` + local D1.
// Verifies the exact production failure: the client list must render when D1 hands back TEXT.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { chromium } from 'playwright';

const BASE = process.env.GATEWAY_BASE || 'http://127.0.0.1:8789';
const OWNER = process.env.GATEWAY_OWNER_TOKEN || '';
const OUT = process.env.SHOT_DIR || '';
const EXPECTED = JSON.parse(process.env.EXPECTED_CLIENTS || '[]');

if (!OWNER) throw new Error('GATEWAY_OWNER_TOKEN is missing');

process.on('uncaughtException', (error) => {
  console.error('FAIL:', (error && error.stack) || String(error));
  process.exit(1);
});
process.on('unhandledRejection', (error) => {
  console.error('FAIL:', (error && error.stack) || String(error));
  process.exit(1);
});

const errors = [];
const steps = [];
function step(name) { steps.push(name); }

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1280, height: 1000 } });
// The session is established through the same endpoint the form uses, so the page then boots
// itself exactly as it does for the owner; the inline script still has to render everything.
const login = await context.request.post(BASE + '/v1/owner/login', { data: { token: OWNER } });
if (login.status() !== 200) throw new Error('owner login failed: ' + login.status() + ' ' + (await login.text()).slice(0, 200));
const page = await context.newPage();
page.on('pageerror', (error) => errors.push('pageerror: ' + error.message));
page.on('console', (message) => {
  if (message.type() === 'error') errors.push('console: ' + message.text());
});

await page.goto(BASE + '/owner', { waitUntil: 'networkidle' });
step('console page loads');

// The owner session cookie was set through the same endpoint the form uses, so the page must
// boot straight into the console.
try {
  await page.waitForSelector('#app:not(.hidden)', { timeout: 30000 });
  await page.waitForSelector('#clients tr', { timeout: 30000 });
} catch (error) {
  console.error('BODY:', (await page.innerText('body')).slice(0, 700));
  console.error('NOTICE:', await page.innerText('#notice').catch(() => 'n/a'));
  throw error;
}
step('owner session boots the console');

// --- the production failure --------------------------------------------------------
const bodyText = await page.innerText('body');
assert.ok(!bodyText.includes('join is not a function'), 'the console reported the production error');
const rows = await page.$$eval('#clients tr', (items) => items.map((row) => row.innerText));
assert.ok(rows.length >= EXPECTED.length, 'expected at least ' + EXPECTED.length + ' rows, saw ' + rows.length);
for (const expected of EXPECTED) {
  const row = rows.find((text) => text.includes(expected.id));
  assert.ok(row, 'client row missing: ' + expected.id);
  // The platform grant is rendered into the row's input — this is the exact expression that
  // threw `join is not a function` in production.
  const grant = await page.locator('#clients tr', { hasText: expected.id }).locator('input').inputValue();
  if (expected.platforms) {
    assert.equal(grant, expected.platforms.join(','), expected.id + ' grant');
  }
  if (expected.noPlatforms) assert.equal(grant, '', 'malformed row must show no grant: ' + expected.id);
  if (expected.revoked) assert.ok(/revoked/i.test(row), 'revoked row not marked: ' + row);
  if (expected.disabled) assert.ok(/disabled|enable/i.test(row), 'disabled row not marked: ' + row);
}
step('populated, empty, malformed, disabled and revoked rows all render');

// --- platform editing --------------------------------------------------------------
const firstId = EXPECTED.find((entry) => entry.editable).id;
const firstRow = page.locator('#clients tr', { hasText: firstId });
await firstRow.locator('input').fill('made-eg');
await firstRow.getByText('save grant').click();
await page.waitForTimeout(600);
const afterEdit = await page.innerText('body');
assert.ok(afterEdit.includes(firstId), 'row disappeared after saving the grant');
step('platform grant edited from the console');

// --- create a client through the form ----------------------------------------------
const name = 'browser-check-' + Date.now().toString(36);
await page.fill('#create-form [name=name]', name);
await page.selectOption('#create-form [name=kind]', 'chatgpt').catch(() => {});
await page.fill('#create-form [name=scopes]', 'mcp.access rfq.read');
await page.fill('#create-form [name=platforms]', 'made-eg');
await page.selectOption('#create-form [name=platform_mode]', 'selected').catch(() => {});
await page.click('#create-form button[type=submit]');
await page.waitForFunction((label) => document.body.innerText.includes(label), name, { timeout: 30000 });
const secret = await page.innerText('#secret').catch(() => '');
assert.ok(secret.includes('New secret'), 'the created client token was not shown');
step('client created from the console');

// --- enable/disable and revoke -----------------------------------------------------
const newRow = page.locator('#clients tr', { hasText: name });
await newRow.getByText('disable').click();
await page.waitForTimeout(800);
const disabledText = await page.innerText('body');
assert.ok(disabledText.includes(name), 'client vanished after disabling');
await page.locator('#clients tr', { hasText: name }).getByText('enable').click();
await page.waitForTimeout(800);
step('enable/disable toggles from the console');

// --- security controls -------------------------------------------------------------
const controls = await page.$$eval('#controls button', (items) => items.map((b) => b.innerText));
assert.ok(controls.some((text) => text.startsWith('kill_switch')), 'no kill-switch control: ' + controls.join('|'));
const mcp = page.locator('#controls button', { hasText: 'enable_mcp' });
const before = await mcp.innerText();
await mcp.click();
await page.waitForTimeout(800);
const after = await page.locator('#controls button', { hasText: 'enable_mcp' }).innerText();
assert.notEqual(before, after, 'the control did not change: ' + before);
await page.locator('#controls button', { hasText: 'enable_mcp' }).click();
await page.waitForTimeout(600);
step('security controls render and toggle');

if (OUT) {
  fs.mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: OUT + '/owner-console.png', fullPage: true });
}

await browser.close();
assert.deepEqual(errors, [], 'browser reported errors: ' + errors.join('; '));
console.log(JSON.stringify({ ok: true, steps, rows: rows.length }));
