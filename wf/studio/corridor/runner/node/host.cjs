'use strict';

const {createHash} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {gunzipSync} = require('node:zlib');
const vm = require('node:vm');

function readVfs(pack) {
  if (pack.subarray(0, 8).toString() !== 'WFVFS1\0\0' || pack.length < 12) {
    throw new Error('Invalid WFVFS1 header');
  }
  const count = pack.readUInt32LE(8);
  let offset = 12;
  function field() {
    const length = pack.readUInt32LE(offset);
    offset += 4;
    if (length > pack.length - offset) throw new Error('Truncated WFVFS1 field');
    const value = pack.subarray(offset, offset + length);
    offset += length;
    return value;
  }
  const entries = new Map();
  for (let i = 0; i < count; i++) {
    const key = field().toString('utf8');
    if (entries.has(key)) throw new Error('Duplicate WFVFS1 key');
    entries.set(key, field());
  }
  if (offset !== pack.length) throw new Error('Unexpected WFVFS1 tail');
  // Alias expansion is owned by the product shim, as in the PC host.
  return entries;
}

function run(request) {
  const entries = readVfs(gunzipSync(Buffer.from(request.vfs, 'base64')));
  const hash = value => createHash('sha256').update(value).digest('hex');
  const context = vm.createContext({
    __wf_vfs_keys: () => [...entries.keys()],
    __wf_vfs_has: key => entries.has(key),
    __wf_vfs_read: key => entries.get(key)?.toString('utf8') ?? null,
    __wf_vfs_len: key => entries.get(key)?.length ?? 0,
    __wf_vfs_sha256: key => hash(entries.get(key)),
    __wf_sha256_hex: hash,
    __room_sha256_bytes: hash,
    console: undefined,
  });
  const evaluate = (source, filename, timeout = 30000) =>
    vm.runInContext(source, context, {filename, timeout});
  evaluate(gunzipSync(Buffer.from(request.source, 'base64')).toString('utf8'), 'corridor-runtime.js');
  evaluate(readFileSync(join(__dirname, '..', 'difficulty.js'), 'utf8'), 'oracle-difficulty.js');
  if (request.case.pool_trace) {
    evaluate(readFileSync(join(__dirname, '..', 'pool_trace.js'), 'utf8'), 'pool-trace.js');
  }
  if (request.case.pool_trace || request.case.shop_trace) {
    evaluate(readFileSync(join(__dirname, '..', 'pool_walk.js'), 'utf8'), 'pool-walk.js');
  }
  if (request.case.shop_trace) {
    evaluate(readFileSync(join(__dirname, '..', 'shop_walk.js'), 'utf8'), 'shop-walk.js');
  }
  if (request.case.steps.some(step => step.op === 'simulate_run')) {
    for (const name of ['simulation_battle.js', 'simulation.js']) {
      evaluate(readFileSync(join(__dirname, '..', name), 'utf8'), name);
    }
  }
  evaluate(readFileSync(join(__dirname, '..', 'dispatch.js'), 'utf8'), 'oracle-dispatch.js');
  context.oracleRequest = JSON.stringify({
    lane: request.lane, flag_keys: request.flag_keys, expected: request.expected, case: request.case,
  });
  return evaluate("__wf_dispatch('oracle_run', oracleRequest)", 'oracle-run.js', request.timeout_ms);
}

if (require.main === module) {
  process.stdout.write(run(JSON.parse(readFileSync(0, 'utf8'))));
}

module.exports = {readVfs, run};
