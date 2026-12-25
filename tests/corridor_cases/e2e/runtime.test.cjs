'use strict';

const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {createHash} = require('node:crypto');
const {test} = require('node:test');
const {runInNewContext} = require('node:vm');

const root = __dirname;
const fixture = readFileSync(join(root, 'runtime.js'), 'utf8');
const cases = JSON.parse(readFileSync(join(root, 'cases.json'), 'utf8'));

test('all four acceptance inputs pin both languages and expected export disposition', () => {
  assert.deepEqual(cases.map(entry => entry.id),
    ['relic-supply-event', 'pool-shop', 'theme-encounter', 'curve-endless']);
  for (const entry of cases) {
    assert.ok(entry.text.zh && entry.text.en && entry.text.zh !== entry.text.en);
    assert.equal(entry.export, entry.blocker ? 'blocked' : 'ready');
  }
  const {expected} = cases.find(entry => entry.id === 'curve-endless');
  const wide = expected.r9['/laws/regeneration_base_triggers'];
  assert.equal(typeof wide, 'string');
  assert.ok(BigInt(wide) > BigInt(Number.MAX_SAFE_INTEGER));
});

test('fixture binds the candidate host and enforces the selected node and play ID', () => {
  const {theme, source} = cases.find(entry => entry.id === 'theme-encounter');
  const files = {
    'assets/rogue-content/active.json': {content_version: 'fixture-version'},
    'assets/rogue-content/base/rogue_corridor_v1.json': {shop: {refresh_price: 51}},
    'out/lib/content-v3j/themes-sr005-v1.json': {themes: [theme]},
    'out/lib/content-v3j/official-sr005.json': {sources: {7: source}},
  };
  const vm = {
    __wf_vfs_read: key => JSON.stringify(files[key]),
    __wf_sha256_hex: value => createHash('sha256').update(value).digest('hex'),
  };
  runInNewContext(fixture, vm);
  const call = (op, body = {}) => JSON.parse(vm.__wf_dispatch(op, JSON.stringify(body)));
  const host = call('start', {run_id: 'fixture-run', seed: 31}).run.map.floors[0][0].difficulty_v6;
  assert.equal(host.actual_source_quest_id, 7);
  assert.equal(host.native_quest_id, 107);
  assert.equal(host.native_manifest_hash, source.native_manifest_hash);
  assert.equal(call('move', {node_id: 1}).error.code, 'INVALID_CHOICE');
  call('move', {node_id: 99});
  call('bind_battle', {play_id: 'fixture-play'});
  assert.throws(() => call('settle_battle', {play_id: 'other'}), /Ticket play ID mismatch/);
  assert.equal(call('settle_battle', {play_id: 'fixture-play', is_accomplished: true}).run.status, 'cleared');
});
