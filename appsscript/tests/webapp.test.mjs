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

function loadWebApp({ agent = '', client = '' }) {
  const tokens = { AGENT_TOKEN: agent, CLIENT_TOKEN: client };
  const configSrc = readFileSync(join(here, '..', 'Config.js'), 'utf8');
  const apiSrc = readFileSync(join(here, '..', 'WebAppApi.js'), 'utf8');
  const ctx = vm.createContext({
    PropertiesService: {
      getScriptProperties: () => ({
        getProperty: (k) => tokens[k] ?? null,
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
  const ctx = loadWebApp({ agent: 'secret-token-123' });
  assert.equal(ctx.checkToken_('secret-token-123', 'AGENT_TOKEN'), true);
  assert.equal(ctx.checkToken_('secret-token-124', 'AGENT_TOKEN'), false);
  assert.equal(ctx.checkToken_('', 'AGENT_TOKEN'), false);
  assert.equal(ctx.checkToken_('secret-token-1234', 'AGENT_TOKEN'), false);
});

test('checkToken_ fails when no token is configured', () => {
  const ctx = loadWebApp({ agent: '' });
  assert.equal(ctx.checkToken_('anything', 'AGENT_TOKEN'), false);
});

test('constantTimeEquals_ compares correctly', () => {
  const ctx = loadWebApp({ agent: 'x' });
  assert.equal(ctx.constantTimeEquals_('abc', 'abc'), true);
  assert.equal(ctx.constantTimeEquals_('abc', 'abd'), false);
  assert.equal(ctx.constantTimeEquals_('abc', 'ab'), false);
  assert.equal(ctx.constantTimeEquals_('', ''), true);
});

test('doPost rejects invalid JSON and bad token', () => {
  const ctx = loadWebApp({ agent: 'tok' });
  const badJson = ctx.doPost({ postData: { contents: '{not json' } });
  assert.match(badJson.getContent(), /invalid JSON/);
  const badToken = ctx.doPost({
    postData: { contents: JSON.stringify({ token: 'wrong', action: 'sync' }) },
  });
  assert.match(badToken.getContent(), /unauthorized/);
});

test('doPost rejects unknown action', () => {
  const ctx = loadWebApp({ agent: 'tok' });
  const res = ctx.doPost({
    postData: { contents: JSON.stringify({ token: 'tok', action: 'drop_tables' }) },
  });
  assert.match(res.getContent(), /unknown action/);
});

test('doPost reports missing spreadsheet configuration to an authenticated agent', () => {
  const ctx = loadWebApp({ agent: 'tok' });
  const res = ctx.doPost({
    postData: { contents: JSON.stringify({ token: 'tok', action: 'sync' }) },
  });
  assert.deepEqual(JSON.parse(res.getContent()), {
    success: false,
    error: 'spreadsheet not configured: run setupRai in the editor',
  });
});

test('each token only opens its own actions', () => {
  const ctx = loadWebApp({ agent: 'agent-tok', client: 'client-tok' });
  const call = (token, action) =>
    ctx.doPost({ postData: { contents: JSON.stringify({ token, action }) } }).getContent();
  assert.match(call('client-tok', 'sync'), /unauthorized/);
  assert.match(call('client-tok', 'claim'), /unauthorized/);
  assert.match(call('client-tok', 'setup'), /unauthorized/);
  assert.match(call('agent-tok', 'submit'), /unauthorized/);
  assert.match(call('agent-tok', 'view'), /unauthorized/);
  assert.doesNotMatch(call('client-tok', 'view'), /unauthorized|unknown action/);
  assert.match(call('client-tok', 'drop_tables'), /unknown action/);
  assert.match(call('client-tok', 'toString'), /unknown action/);
  assert.match(call('wrong', 'drop_tables'), /unauthorized/);
});

test('an empty CLIENT_TOKEN never matches', () => {
  const ctx = loadWebApp({ agent: 'a', client: '' });
  assert.equal(ctx.checkToken_('', 'CLIENT_TOKEN'), false);
  assert.equal(ctx.checkToken_('a', 'CLIENT_TOKEN'), false);
});
