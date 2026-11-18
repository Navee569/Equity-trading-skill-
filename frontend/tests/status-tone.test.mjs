import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
const source = readFileSync(new URL('../src/statusTone.ts', import.meta.url), 'utf8');
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const module = { exports: {} };
runInNewContext(compiled, { module, exports: module.exports });
const { statusTone } = module.exports;
test('missing proof and blocked states never display positive readiness', () => {
  for (const status of ['UNVERIFIED', 'NOT_VERIFIED', 'NO_VERIFIED_EXECUTION_WINDOW',
    'WORKERS_RUNNING_SOURCE_READINESS_UNVERIFIED', 'NOT_CONNECTED', 'FAILED',
    'RISK_OFF', 'PAUSED', 'HALTED', 'DISCONNECTED', 'STALE', 'not verified']) {
    assert.equal(statusTone(status), 'negative', status);
  }
});
test('verified and balanced states retain positive presentation', () => {
  for (const status of ['VERIFIED', 'VERIFIED_CONTINUOUS_CASH_WINDOW',
    'BALANCED', 'RUNNING', 'CONNECTED', 'FILLED', 'PASS']) {
    assert.equal(statusTone(status), 'positive', status);
  }
  assert.equal(statusTone(undefined), 'muted');
  assert.equal(statusTone('PENDING'), 'warning');
});
