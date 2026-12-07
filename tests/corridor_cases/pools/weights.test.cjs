'use strict';

const assert = require('node:assert/strict');
const {test} = require('node:test');
const {readFileSync} = require('node:fs');
const {dirname, join} = require('node:path');
const {createHash} = require('node:crypto');
const {gzipSync, gunzipSync} = require('node:zlib');
const {readVfs, run} = require('../../../wf/studio/corridor/runner/node/host.cjs');

const configKey = 'out/lib/content-v3j/mod-weight-v1.json';
const lockPath = process.env.WF_CORRIDOR_ORACLE_LOCK;
const skip = !lockPath && 'WF_CORRIDOR_ORACLE_LOCK must pin the solo candidate';
const hash = raw => createHash('sha256').update(raw).digest('hex');
const int = n => { const bytes = Buffer.alloc(4); bytes.writeUInt32LE(n); return bytes; };
const pack = files => Buffer.concat([Buffer.from('WFVFS1\0\0'), int(files.size),
  ...Array.from(files).flatMap(([key, data]) => {
    const name = Buffer.from(key);
    return [int(name.length), name, int(data.length), data];
  })]);

const probe = readFileSync(join(__dirname, 'weights-probe.js'));


function sample(patch) {
  const lock = JSON.parse(readFileSync(lockPath, 'utf8').replace(/^\uFEFF/, '')).solo;
  const manifestRaw = readFileSync(lock.manifest_path);
  assert.equal(hash(manifestRaw), lock.manifest_sha256);
  const manifest = JSON.parse(manifestRaw);
  assert.equal(manifest.candidate_union_rules_id, lock.rules_id);
  const artifact = name => {
    const raw = readFileSync(join(dirname(lock.manifest_path), name));
    assert.equal(hash(raw), manifest.artifacts[name].sha256);
    return gunzipSync(raw);
  };
  const entries = readVfs(artifact('corridor-solo-vfs.bin.gz'));
  const config = JSON.parse(entries.get(configKey));
  entries.set(configKey, Buffer.from(JSON.stringify({...config, ...patch})));
  const source = Buffer.concat([artifact('corridor-solo-runtime.js.gz'), Buffer.from(probe)]);
  const report = JSON.parse(run({
    source: gzipSync(source).toString('base64'), vfs: gzipSync(pack(entries)).toString('base64'),
    lane: 'solo', expected: {profile: lock.profile, content_version: manifest.content_version, flags: lock.flags},
    flag_keys: Object.keys(lock.flags), timeout_ms: 30000,
    case: {id:'c07', seed:85000, now_ms:1764650000000, steps:[{op:'c07_sample'}]},
  }));
  assert.ifError(report.steps[0].error);
  return report.steps[0].value;
}

test('128 fixed seeds preserve neutral order, exclude zero/disabled IDs, and follow affinity', {skip}, () => {
  const result = sample({enabled: false});
  assert.equal(result.count, 128);
  for (const row of result.entries) {
    assert.deepEqual(row.picks[0], row.raw, row.source);
    assert.deepEqual(row.tiers, row.rawTiers, row.source);
    assert.ok(row.picks.flat().every(id => id === 'skill' || id === 'pf'), row.source);
    assert.deepEqual(row.weights.map(weights => weights[2]), [0, 0, 0]);
    assert.ok(row.weights[1][0] > row.weights[0][0] && row.weights[2][0] < row.weights[0][0], row.source);
    const skills = picks => picks.filter(id => id === 'skill').length;
    assert.ok(skills(row.picks[1]) > skills(row.picks[0]) && skills(row.picks[2]) < skills(row.picks[0]), row.source);
  }
});

test('128 fixed seeds exercise MOD scale, zero tier weight, and per-offer cap', {skip}, () => {
  const high = sample({enabled:true, tier4_factor:1, natural_share_cap:1, max_mod_per_offer:3});
  const low = sample({enabled:true, tier4_factor:0.13, natural_share_cap:1, max_mod_per_offer:3});
  const zero = sample({enabled:true, tier4_factor:0, natural_share_cap:1, max_mod_per_offer:3});
  assert.ok(high.adjusted[3][1] > low.adjusted[3][1] && low.adjusted[3][1] > 0);
  assert.equal(zero.adjusted[3][1], 0);
  assert.equal(high.capped[3][1], 0);
  for (const [i, row] of high.entries.entries()) {
    const mods = entry => entry.tiers.filter(tier => tier === 4).length;
    assert.ok(mods(row) > mods(low.entries[i]), row.source);
    assert.equal(mods(zero.entries[i]), 0, row.source);
  }
});
