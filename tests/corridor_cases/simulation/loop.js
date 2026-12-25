'use strict';

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
  }
  return value;
}

globalThis.__wf_internal = {
  processShim: {env: {ROGUE_CORRIDOR_PROFILE: 'trial_preview'}},
  makeRequire: () => name => name === './rogue-wide-decimal-v1'
    ? {hash: value => __wf_sha256_hex(JSON.stringify(canonical(value)))}
    : {canContinue: () => false},
};

let state;

globalThis.__wf_dispatch = (op, raw) => {
  const body = JSON.parse(raw);
  if (op === 'init') return JSON.stringify({content_version: 'sha256:' + 'a'.repeat(64), profile: 'trial_preview'});
  if (op === 'start') {
    const config = JSON.parse(__wf_vfs_read('out/lib/rogue-relic-config-v6.json'));
    state = {run_id: body.run_id, seed: body.seed, status: 'active', floor: 0, act: 1, revision: 1,
      gold: config.gold === 20 ? '90071992547409931234567' : String(config.gold), lives: 5, max_lives: 6,
      reachable: [5], themes: ['test-theme'], map: {floors: [[{node_id: 5, floor: 1, kind: 'event'},
        {node_id: 99, floor: 1, kind: 'battle'}]]}};
  } else if (op === 'move') {
    if (body.node_id === 0) return JSON.stringify({error: {code: 'INVALID_CHOICE'}});
    if (body.node_id === 99) state.pending = {kind: 'battle', node_id: 99, quest_id: 607};
    state.position = body.node_id;
    state.floor = 1;
    state.revision++;
  } else if (op === 'bind_battle') {
    state.pending.play_bind = body.play_id;
    state.pending.bound_party = {main: [1, 2, 3], unison: []};
    state.pending.scaling_ticket = {sha256: state.gold};
  } else if (op === 'settle_battle') {
    state.last_result = {accomplished: body.is_accomplished === true};
    state.pending = null;
    state.status = 'cleared';
  } else {
    throw new Error('Unexpected fixture operation: ' + op);
  }
  return JSON.stringify({run: state});
};
