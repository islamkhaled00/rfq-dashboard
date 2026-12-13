// Regression for the production failure `(c.platforms || []).join is not a function`:
// D1 stores `platforms` and `scopes` as TEXT, so every read path must normalise them to arrays,
// and anything malformed must read as an empty list (default deny).
import assert from 'node:assert/strict';
import { readList, readPlatforms, modeOf, clientSummary } from './worker.js';

const cases = [];
function check(name, fn) { fn(); cases.push(name); }

// 1. What D1 actually returns: JSON text in a TEXT column.
check('text columns become arrays', () => {
  const row = { id: 'cli_1', kind: 'chatgpt', scopes: '["mcp.access","rfq.read"]',
                platforms: '["made-eg","tenders-sa"]', platform_mode: 'selected',
                revoked: 0, enabled: 1, created_at: '2026-01-01', expires_at: null,
                last_used: null, request_count: 0, error_count: 0 };
  const view = clientSummary(row);
  assert.ok(Array.isArray(view.platforms), 'platforms must be an array');
  assert.ok(Array.isArray(view.scopes), 'scopes must be an array');
  assert.equal(view.platforms.join(','), 'made-eg,tenders-sa');
  assert.equal(view.scopes.join(' '), 'mcp.access rfq.read');
  assert.equal(view.platform_mode, 'selected');
});

// 2. Empty, null and disabled/revoked records must still list.
check('empty, null and revoked rows list safely', () => {
  for (const row of [
    { id: 'a', scopes: '[]', platforms: '[]', platform_mode: 'none', revoked: 0, enabled: 1 },
    { id: 'b', scopes: null, platforms: null, platform_mode: null, revoked: 0, enabled: 1 },
    { id: 'c', scopes: '["rfq.read"]', platforms: null, revoked: 1, enabled: 0 },
  ]) {
    const view = clientSummary(row);
    assert.deepEqual(view.platforms, []);
    assert.ok(Array.isArray(view.scopes));
    assert.equal(typeof view.revoked, 'boolean');
    assert.equal(typeof view.enabled, 'boolean');
  }
});

// 3. Malformed text never becomes a grant.
check('malformed values read as empty', () => {
  for (const value of ['["made-eg"', 'not json', '{"a":1}', '[]', '', null, undefined, 42, {}]) {
    assert.deepEqual(readList(value), [], 'readList(' + JSON.stringify(value) + ')');
  }
  assert.deepEqual(readPlatforms({ platforms: '["made-eg"', platform_mode: 'selected' }), []);
  assert.equal(modeOf({ platforms: '["made-eg"', platform_mode: 'selected' }), 'selected');
  assert.deepEqual(readList(['a', 3, ' b ', '']), ['a', 'b']);
});

// 4. Unknown platform names are dropped, so a tampered row cannot widen access.
check('unknown platforms are dropped', () => {
  assert.deepEqual(readPlatforms({ platforms: '["made-eg","../etc","tenders-sa"]' }),
                   ['made-eg', 'tenders-sa']);
  assert.deepEqual(readPlatforms({ platforms: '["../../admin"]' }), []);
});

// 5. modeOf: a row whose declared mode is invalid falls back to what the data supports.
check('modeOf never upgrades a row', () => {
  assert.equal(modeOf({ platform_mode: 'all', platforms: '[]' }), 'all');
  assert.equal(modeOf({ platform_mode: null, platforms: '["made-eg"]' }), 'selected');
  assert.equal(modeOf({ platform_mode: null, platforms: 'broken' }), 'none');
});

console.log(JSON.stringify({ passed: cases.length, cases }));
