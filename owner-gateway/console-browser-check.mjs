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
const refusals = [];
page.on('console', (message) => {
  // The RFQ relay's documented refusal arrives as a generic "Failed to load resource" line; the
  // response listener below records its URL and status, which is what is asserted by name.
  if (message.type() === 'error' && !message.text().includes('Failed to load resource')) {
    errors.push('console: ' + message.text());
  }
});
// The URL behind a failed request, not just the browser's generic message, so a missing route
// is named in the failure instead of counted.
page.on('response', (response) => {
  if (response.status() >= 400) refusals.push(response.status() + ' ' + new URL(response.url()).pathname);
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
// RC.2-D (7f184a5) replaced the free-text `platforms` input with a `<select multiple>` filled
// from the bridge's platform registry through `/v1/owner/platforms`; the Worker refuses a grant
// the registry does not list. So the picker is driven, not typed into - and its population is
// asserted, because an empty registry is exactly why this step used to fail. Because every
// `refresh()` re-renders that picker, the page is allowed to settle first: a refresh landing
// between the selection and the submit would clear the grant.
await page.waitForLoadState('networkidle');
const name = 'browser-check-' + Date.now().toString(36);
await page.fill('#create-form [name=name]', name);
await page.selectOption('#create-form [name=kind]', 'chatgpt').catch(() => {});
await page.fill('#create-form [name=scopes]', 'mcp.access rfq.read');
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
await page.selectOption('#create-form [name=platform_mode]', 'selected').catch(() => {});
await page.click('#create-form button[type=submit]');
try {
  await page.waitForFunction((label) => document.body.innerText.includes(label), name, { timeout: 30000 });
} catch (error) {
  // A refused creation is the interesting case, so the console's own notice is printed.
  console.error('BODY:', (await page.innerText('body')).slice(0, 1200));
  console.error('NOTICE:', await page.innerText('#notice').catch(() => 'n/a'));
  throw error;
}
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
// RC.2-D (7f184a5) made `refresh()` reload the module panels as well (backup centre, servers,
// RFQ relay, approvals), so a control's label is re-rendered after several round trips. Wait for
// the label the click is supposed to produce instead of sleeping a fixed 800ms - the fixed wait
// is what made this step read the pre-click DOM.
async function toggleControl(label) {
  const locator = page.locator('#controls button', { hasText: label });
  const before = (await locator.innerText()).trim();
  const want = before.endsWith('on') ? 'off' : 'on';
  await locator.click();
  try {
    await page.waitForFunction(([text, expected]) => {
      const button = [...document.querySelectorAll('#controls button')]
        .find((item) => item.textContent.trim().startsWith(text));
      return Boolean(button) && button.textContent.trim().endsWith(expected);
    }, [label, want], { timeout: 30000 });
  } catch (error) {
    console.error('NOTICE:', await page.innerText('#notice').catch(() => 'n/a'));
    throw new Error(label + ' never became ' + want + ' (still ' + before + ')');
  }
  return [before, (await locator.innerText()).trim()];
}

const controls = await page.$$eval('#controls button', (items) => items.map((b) => b.innerText));
assert.ok(controls.some((text) => text.startsWith('kill_switch')), 'no kill-switch control: ' + controls.join('|'));
const [before, after] = await toggleControl('enable_mcp');
assert.notEqual(before, after, 'the control did not change: ' + before);
const [restored, again] = await toggleControl('enable_mcp');
assert.equal(restored, after, 'the control did not return to its previous label: ' + restored);
assert.notEqual(again, restored, 'the control could not be switched back: ' + again);
step('security controls render and toggle');

if (OUT) {
  fs.mkdirSync(OUT, { recursive: true });
  await page.screenshot({ path: OUT + '/owner-console.png', fullPage: true });
}

await browser.close();
// RC.2-D ships `GET /v1/owner/rfq` as WIRED, BLOCKED AT THE BRIDGE
// (`docs/rc2/REMOTE_ADMIN_MATRIX.md` row 1): the Worker relays the bridge's
// `404 not_found: no owner service route for /api/ai/central/requests` and the panel prints that
// refusal. It is the documented answer for this bridge, so it is allowed by name - and only that
// one: any other refused request still fails the check.
const unexpected = refusals.filter((entry) => entry !== '404 /v1/owner/rfq');
assert.deepEqual(unexpected, [], 'unexpected refused requests: ' + refusals.join('; '));
assert.deepEqual(errors, [], 'browser reported errors: ' + errors.join('; '));
console.log(JSON.stringify({ ok: true, steps, rows: rows.length,
  documented_refusals: [...new Set(refusals)] }));
