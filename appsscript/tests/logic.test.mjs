/**
 * Logic tests for the Apps Script pure functions (Node, no Apps Script API).
 * Run: node --test appsscript/tests/
 *
 * Only Config.js logic is exercised here; the spreadsheet/properties layers
 * are covered by the S2 exit criteria on a real deployment.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const here = dirname(fileURLToPath(import.meta.url));
const configSrc = readFileSync(join(here, '..', 'Config.js'), 'utf8');

function loadConfig() {
  const ctx = vm.createContext({});
  vm.runInContext(configSrc, ctx);
  return ctx;
}

const C = loadConfig();

test('safeText escapes formula injection', () => {
  assert.equal(C.safeText('=SUM(A1)'), "'=SUM(A1)");
  assert.equal(C.safeText('+cmd'), "'+cmd");
  assert.equal(C.safeText('-cmd'), "'-cmd");
  assert.equal(C.safeText('@x'), "'@x");
  assert.equal(C.safeText('plain text'), "'plain text");
  assert.equal(C.safeText('50%'), "'50%"); // would be stored as 0.5
  assert.equal(C.safeText("'quoted"), "''quoted"); // keeps the user's own quote
  assert.equal(C.safeText(null), '');
  assert.equal(C.safeText(undefined), '');
});

test('safeText truncates oversized cells', () => {
  const out = C.safeText('x'.repeat(60000));
  assert.equal(out.length, 45001); // 45000 + the text marker
});

test('parseCommand classifies prompts and controls', () => {
  const p = C.parseCommand('sửa file config');
  assert.equal(p.kind, 'prompt');
  assert.equal(p.raw, 'sửa file config');

  const s = C.parseCommand('/stop');
  assert.equal(s.kind, 'control');
  assert.equal(s.name, '/stop');

  const n = C.parseCommand('/new proj-a claude api');
  assert.equal(n.kind, 'control');
  assert.equal(n.name, '/new');
  assert.equal(n.args, 'proj-a claude api');

  const u = C.parseCommand('/launch');
  assert.equal(u.kind, 'unknown');

  assert.equal(C.parseCommand('   '), null);
  assert.equal(C.parseCommand(''), null);
});

test('simpleId is unique enough', () => {
  const ids = new Set(Array.from({ length: 1000 }, () => C.simpleId('r')));
  assert.ok(ids.size > 990);
});
