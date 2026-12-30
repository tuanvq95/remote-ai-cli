/**
 * WebAppApi pure-logic tests: token check + constant-time compare.
 * Run: node --test appsscript/tests/
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const here = dirname(fileURLToPath(import.meta.url));

function loadWebApp(token) {
  const configSrc = readFileSync(join(here, '..', 'Config.js'), 'utf8');
  const apiSrc = readFileSync(join(here, '..', 'WebAppApi.js'), 'utf8');
  const ctx = vm.createContext({
    PropertiesService: {
      getScriptProperties: () => ({
        getProperty: (k) => (k === 'AGENT_TOKEN' ? token : null),
        setProperty: () => {},
      }),
    },
    LockService: { getScriptLock: () => ({ waitLock: () => {}, releaseLock: () => {} }) },
    ContentService: {
      createTextOutput: (s) => ({ setMimeType: () => ({ getContent: () => s }) }),
      MimeType: { JSON: 'application/json' },
    },
    console,
  });
  vm.runInContext(configSrc, ctx);
  vm.runInContext(apiSrc, ctx);
  return ctx;
}

test('checkToken_ accepts the exact token only', () => {
  const ctx = loadWebApp('secret-token-123');
  assert.equal(ctx.checkToken_('secret-token-123'), true);
  assert.equal(ctx.checkToken_('secret-token-124'), false);
  assert.equal(ctx.checkToken_(''), false);
  assert.equal(ctx.checkToken_('secret-token-1234'), false);
});

test('checkToken_ fails when no token is configured', () => {
  const ctx = loadWebApp('');
  assert.equal(ctx.checkToken_('anything'), false);
});

test('constantTimeEquals_ compares correctly', () => {
  const ctx = loadWebApp('x');
  assert.equal(ctx.constantTimeEquals_('abc', 'abc'), true);
  assert.equal(ctx.constantTimeEquals_('abc', 'abd'), false);
  assert.equal(ctx.constantTimeEquals_('abc', 'ab'), false);
  assert.equal(ctx.constantTimeEquals_('', ''), true);
});

test('doPost rejects invalid JSON and bad token', () => {
  const ctx = loadWebApp('tok');
  const badJson = ctx.doPost({ postData: { contents: '{not json' } });
  assert.match(badJson.getContent(), /invalid JSON/);
  const badToken = ctx.doPost({
    postData: { contents: JSON.stringify({ token: 'wrong', action: 'sync' }) },
  });
  assert.match(badToken.getContent(), /unauthorized/);
});

test('doPost rejects unknown action', () => {
  const ctx = loadWebApp('tok');
  const res = ctx.doPost({
    postData: { contents: JSON.stringify({ token: 'tok', action: 'drop_tables' }) },
  });
  assert.match(res.getContent(), /unknown action/);
});

test('doPost reports missing spreadsheet configuration to an authenticated agent', () => {
  const ctx = loadWebApp('tok');
  const res = ctx.doPost({
    postData: { contents: JSON.stringify({ token: 'tok', action: 'sync' }) },
  });
  assert.deepEqual(JSON.parse(res.getContent()), {
    success: false,
    error: 'spreadsheet not configured: run setupRai in the editor',
  });
});
