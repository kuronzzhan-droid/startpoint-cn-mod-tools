'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const driver = fs.readFileSync(path.join(__dirname, '../../../wf/studio/corridor/runner/difficulty.js'), 'utf8');

function probes(dispatch, modules = {}) {
  const context = vm.createContext({
    __wf_dispatch: (op, raw) => JSON.stringify(dispatch(op, JSON.parse(raw))),
    __wf_sha256_hex: value => createHash('sha256').update(value).digest('hex'),
    __wf_internal: {makeRequire: () => name => {
      if (!Object.hasOwn(modules, name)) throw Error(`Unexpected module ${name}`);
      return modules[name];
    }},
  });
  vm.runInContext(driver, context);
  return context.__wf_difficulty;
}

test('takes the delivered checkpoint and trace without modifying the saved fields', () => {
  const save = {run: {gold: '9007199254740993'}};
  const trace = [{name: 'bind_battle'}, {name: 'settle_battle'}];
  const values = [{pending:true}, {checkpoint:save, frozen_blobs:{sha:'blob'}, pending:true}, {trace}];
  const receives = [];
  const ops = probes((op, body) => {
    receives.push([op, body]);
    return values.shift();
  });
  const body = {seed: 91000, capture: 4, max_steps: 8};
  assert.deepEqual(JSON.parse(JSON.stringify(ops.difficulty_checkpoint(body))), {
    save, trace, frozen_blobs: {sha:'blob'},
  });
  assert.deepEqual(receives, [['gate_step_seed', body], ['gate_step_seed', {resume:true}],
    ['gate_step_seed', {resume:true}]]);
});

test('cold replay retains ordered response and save digests without retaining the replies', () => {
  const seen = [];
  const ops = probes((op, body) => {
    seen.push([op, body]);
    if (op === 'import_save') return {restored:true};
    if (op === 'export_save') return {save:{gold:'9007199254740993'}};
    return {ok:true};
  });
  const save = {gold:'9007199254740993'};
  const blob = {sha:'fixture'};
  const actions = [{op:'bind_battle', body:{node_id:2}}, {op:'settle_battle', body:{logical_damage:'9007199254740993'}}];
  const result = ops.difficulty_replay({save, frozen_blobs:blob, actions});
  assert.deepEqual(seen, [['import_save', {save, frozen_blobs:blob}], ['bind_battle', actions[0].body],
    ['settle_battle', actions[1].body], ['export_save', {}]]);
  assert.equal(result.outputs.length, 2);
  assert.equal(result.outputs[0].sha256, createHash('sha256').update('{"ok":true}').digest('hex'));
  assert.match(result.state_sha256, /^[0-9a-f]{64}$/);
  assert.equal(result.save, undefined);
});

test('reports exhausted budget and propagates reducer rejection', () => {
  const ops = probes(() => ({pending:true}));
  assert.equal(ops.difficulty_checkpoint({max_steps:4}).error.code, 'DIFFICULTY_CHECKPOINT_MISSING');
  const denied = probes(() => ({error:{code:'A10_TWO_WAVE_NATIVE_BINDING_UNVERIFIED'}}));
  assert.equal(denied.difficulty_checkpoint({max_steps:4}).error.code, 'A10_TWO_WAVE_NATIVE_BINDING_UNVERIFIED');
});

test('passes wide strings and seat/mode options to the real-kernel interface verbatim', () => {
  const scaling = {};
  const endless = {x:'17.2248'};
  const fields = {party_size:1, element_mode:'all', endless_map:'9007199254740993'};
  const base = {hp:'9007199254740993123', attack:'9007199254740993'};
  const ops = probes(() => assert.fail('Unexpected dispatch'), {
    './content-v3j/uncapped-scaling-v1.json': scaling,
    './rogue-r9-config-v1.json': {endless},
    './rogue-scaling-math-v1': {row(config, where, input) {
      assert.equal(config, scaling);
      assert.equal(where.endless_config, endless);
      assert.equal(where.endless_map, fields.endless_map);
      assert.equal(where.party_size, fields.party_size);
      assert.equal(where.element_mode, fields.element_mode);
      assert.equal(input, base);
      return input;
    }},
  });
  assert.equal(ops.difficulty_kernel({where:fields, base}), base);
});
