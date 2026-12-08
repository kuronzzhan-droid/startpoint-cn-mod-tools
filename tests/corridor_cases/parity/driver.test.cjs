'use strict';

const assert = require('node:assert/strict');
const {test} = require('node:test');
const {gzipSync} = require('node:zlib');
const {readVfs, run} = require('../../../wf/studio/corridor/runner/node/host.cjs');

function pack(entries = []) {
  function integer(n) {
    const value = Buffer.alloc(4);
    value.writeUInt32LE(n);
    return value;
  }
  return Buffer.concat([Buffer.from('WFVFS1\0\0'), integer(entries.length),
    ...entries.flatMap(pair => pair.flatMap(part => {
      const value = Buffer.from(part);
      return [integer(value.length), value];
    }))]);
}

const source = `
globalThis.__wf_internal = {makeRequire: () => {}, processShim: {env: {FEATURE: 'on'}}};
globalThis.__wf_dispatch = (op, raw) => {
  if (op === 'init') return JSON.stringify({profile: 'fixture', content_version: 'fixture'});
  if (op === 'error') throw new Error('FIXTURE_REJECTION');
  const body = JSON.parse(raw);
  return JSON.stringify({state: body, fixedClock: new Date().getTime(), now: Date.now()});
};
`;
function request(flag = 'on') {
  return {
    source: gzipSync(source).toString('base64'),
    vfs: gzipSync(pack()).toString('base64'),
    lane: 'solo',
    expected: {profile: 'fixture', content_version: 'fixture', flags: {FEATURE: flag}},
    flag_keys: ['FEATURE'],
    case: {id: 'fixed clock', seed: 17, now_ms: 12345, steps: [
      {op: 'start', body: {seed: 4, started_at: 5, damage: '9007199254740993123'}},
      {op: 'error'},
    ]},
  };
}

test('read VFS fields and reject duplicate or truncated packs', () => {
  const vfs = pack([['test.txt', 'fixture']]);
  assert.equal(readVfs(vfs).get('test.txt').toString(), 'fixture');
  assert.throws(() => readVfs(vfs.subarray(0, vfs.length - 1)), /Truncated/);
  assert.throws(() => readVfs(pack([['same', 'a'], ['same', 'b']])), /Duplicate/);
});

test('inject root seed and clock and retain wide decimal as a string', () => {
  const result = JSON.parse(run(request()));
  assert.deepEqual(result.steps[0].value, {
    state: {seed: 17, started_at: 12345, damage: '9007199254740993123'},
    fixedClock: 12345,
    now: 12345,
  });
  assert.deepEqual(result.steps[1], {
    op: 'error', error: {name: 'Error', message: 'FIXTURE_REJECTION'}, thrown: true,
  });
});

test('environment mismatch stops before running operations', () => {
  const result = JSON.parse(run(request('off')));
  assert.deepEqual(result, {identity: {profile: 'fixture', content_version: 'fixture', flags: {FEATURE: 'on'}}});
});
