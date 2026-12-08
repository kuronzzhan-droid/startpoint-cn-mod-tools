'use strict';

// Offline C02-shaped fixture. The production host and simulation driver run it.
const active = 'assets/rogue-content/active.json';
const read = key => JSON.parse(__wf_vfs_read(key));
const identity = () => ({content_version: read(active).content_version, profile: 'trial_preview'});
function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
  }
  return value;
}
globalThis.__wf_internal = {
  processShim: {env: {ROGUE_CORRIDOR_CONTENT_ACTIVE: '/wf/' + active,
    ROGUE_SR005_POOLS: 'on', ROGUE_ENDLESS_V1: 'on', events_v2: true}},
  makeRequire: () => name => {
    if (name === './rogue-wide-decimal-v1') {
      return {hash: value => __wf_sha256_hex(JSON.stringify(canonical(value)))};
    }
    if (name === './rogue-coop-runs-v1') return {core: () => ({loadAll: identity})};
    return {canContinue: () => false};
  },
};

let run;
globalThis.__wf_dispatch = (op, raw) => {
  const body = JSON.parse(raw);
  if (op === 'init') return JSON.stringify(identity());
  if (op === 'read_content') {
    return JSON.stringify(Object.fromEntries(body.keys.map(key => [key, read(key)])));
  }
  if (op === 'start') {
    const rules = read('assets/rogue-content/base/rogue_corridor_v1.json');
    const theme = read('out/lib/content-v3j/themes-sr005-v1.json').themes.at(-1);
    const host = theme.hosts.battle[0];
    const source = read('out/lib/content-v3j/official-sr005.json').sources[host.source_quest_id];
    run = {run_id: body.run_id, seed: body.seed, status: 'active', floor: 0, act: 1,
      revision: 1, gold: String(rules.shop.refresh_price), lives: 5, max_lives: 6,
      reachable: [99], themes: [theme.theme_id], map: {floors: [[{node_id: 99, floor: 1, kind: 'battle',
        difficulty_v6: {native_quest_id: host.quest_id, actual_source_quest_id: host.source_quest_id,
          native_manifest_hash: source.native_manifest_hash}}]]}, srp: identity().content_version};
  } else if (op === 'move') {
    if (body.node_id !== 99) return JSON.stringify({error: {code: 'INVALID_CHOICE'}});
    run.pending = {kind: 'battle', node_id: 99, quest_id: run.map.floors[0][0].difficulty_v6.native_quest_id};
    run.position = 99;
    run.floor = 1;
    run.revision++;
  } else if (op === 'bind_battle') {
    run.pending.play_bind = body.play_id;
    run.pending.bound_party = {main: [1, 2, 3], unison: []};
    run.pending.scaling_ticket = {hp: '100', scale: '1', damage_before: '0', sha256: run.srp};
  } else if (op === 'settle_battle') {
    if (body.play_id !== run.pending.play_bind) throw Error('Ticket play ID mismatch');
    run.last_result = {accomplished: body.is_accomplished === true};
    run.pending = null;
    run.status = 'cleared';
  } else {
    throw Error('Unexpected fixture operation: ' + op);
  }
  return JSON.stringify({run});
};