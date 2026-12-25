'use strict';

const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { join } = require('node:path');
const { test } = require('node:test');
const { gunzipSync } = require('node:zlib');

const repo = join(__dirname, '..', '..', '..');
const { readVfs } = require('../../../wf/studio/corridor/runner/node/host.cjs');

test('the Node host reads C12 preview bytes at exact logical keys', () => {
  const projected = spawnSync(process.env.PYTHON || 'python', ['-B', '-c', [
    'from wf.studio.corridor.export_bundle import _pack',
    'from sys import stdout',
    "stdout.buffer.write(_pack({'out/lib/content-v3j/mod-weight-v1.json': b'{\"weight\":\"90071992547409931234567\"}'",
    ", 'assets/corridor/untouched.json': b'\\xef\\xbb\\xbf{}\\r\\n'}))",
  ].join('\n')], { cwd: repo, windowsHide: true });
  assert.equal(projected.status, 0, String(projected.stderr));
  const entries = readVfs(gunzipSync(projected.stdout));
  assert.equal(entries.size, 2);
  assert.equal(JSON.parse(entries.get('out/lib/content-v3j/mod-weight-v1.json')).weight, '90071992547409931234567');
  assert.deepEqual(entries.get('assets/corridor/untouched.json'), Buffer.from('\ufeff{}\r\n'));
});
