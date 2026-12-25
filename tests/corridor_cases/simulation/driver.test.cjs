'use strict';

const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const test = require('node:test');
const {gzipSync} = require('node:zlib');
const {run} = require('../../../wf/studio/corridor/runner/node/host.cjs');

const source = gzipSync(readFileSync(join(__dirname, 'loop.js'))).toString('base64');
const key = Buffer.from('out/lib/rogue-relic-config-v6.json');
const value = Buffer.from('{"gold":20}');
const u32 = value => {
  const b = Buffer.alloc(4);
  b.writeUInt32LE(value);
  return b;
};
const vfs = gzipSync(Buffer.concat([Buffer.from('WFVFS1\0\0'), u32(1),
  u32(key.length), key, u32(value.length), value])).toString('base64');

function simulate(options = {}) {
  const flags = {ROGUE_CORRIDOR_PROFILE: 'trial_preview'};
  const output = JSON.parse(run({lane: 'solo', source, vfs, timeout_ms: 1000,
    expected: {flags, profile: 'trial_preview', content_version: 'sha256:' + 'a'.repeat(64)},
    flag_keys: Object.keys(flags),
    case: {seed: 2701, now_ms: 1764650000000, steps: [{op: 'simulate_run', body: {
      ascension: 0, element_mode: 'fixed', entry_mode: 'main', max_steps: 5, stop_at: 'act_end',
      party: null, path: [], battle_mode: 'script', ...options,
    }}]},
  }));
  const [row] = output.steps;
  assert.equal(row.error, undefined, JSON.stringify(row.error));
  return row.value;
}

test('the step budget counts opening and commands even if the rules keep returning the same node', () => {
  const run = simulate();
  assert.equal(run.stop, 'step_budget');
  assert.equal(run.steps.length, 5);
  assert.deepEqual(run.path.map(row => row.node_id), [5, 5, 5, 5]);
  assert.equal(run.economy[0].gold, '90071992547409931234567');
  assert.equal(run.battle_source, 'script');
});

test('a hand-written rejection counts as one step and then restores the fixed strategy', () => {
  const run = simulate({path: [{at: 2, op: 'move', body: {node_id: 0}}]});
  assert.equal(run.rejections.length, 1);
  assert.deepEqual(run.rejections[0], {act: 1, floor: 0, map_number: 0, step: 2, op: 'move',
    choice: {node_id: 0}, manual: true, error: 'INVALID_CHOICE'});
  assert.equal(run.path[0].step, 3);
  assert.equal(run.path[0].node_id, 5);
});

test('real mode requires the exact recorded ticket and counts only its settlement', () => {
  const options = {battle_mode: 'real', path: [{at: 2, op: 'move', body: {node_id: 99}}]};
  const awaiting = simulate(options);
  assert.equal(awaiting.stop, 'battle_adapter_required');
  assert.equal(awaiting.battles[0].source, null);
  const battle = awaiting.battles[0];
  const run = simulate({...options, real_results: {[battle.sha256]: {
    is_accomplished: true, reported_fallen: 0, statistics: {elapsed_time_ms: 1750},
  }}});
  assert.equal(run.battles[0].source, 'real');
  assert.equal(run.battles[0].settled, true);
  assert.deepEqual(run.battles[0].statistics, {clear: true, elapsed_ms: 1750});
  assert.equal(run.stop, 'run_end');
});
