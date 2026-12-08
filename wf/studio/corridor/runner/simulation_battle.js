(function (global) {
  'use strict';
  const load = global.__wf_internal.makeRequire('/wf/out/lib');

  function scriptResult(run, pending) {
    // The C02 gate's scripted clear, constructed from the actual bound ticket.
    const t = pending.scaling_ticket;
    if (!t) throw Error('SIMULATION_SCALING_TICKET_REQUIRED');
    const hp = BigInt(t.hp);
    const scale = BigInt(t.scale);
    const hit = t.single_hit_limit != null && hp > BigInt(t.single_hit_limit) ? t.single_hit_limit : t.hp;
    const windows = [];
    let frames = 600n;
    if (t.undying) {
      const limit = BigInt(t.undying.max_loss ?? t.hp);
      if (limit <= 0n) throw Error('SIMULATION_UNDYING_LIMIT_INVALID');
      for (let left = hp; left > 0n; left -= limit) {
        windows.push({window: String(windows.length), hp_loss: String(left > limit ? limit : left)});
      }
      frames = BigInt(windows.length) * BigInt(t.undying.window_frames ?? '600') + 1n;
    }
    const relic = pending.relic_v6_ticket;
    const hash = load('./rogue-wide-decimal-v1').hash;
    const boon = pending.native_battle_boons;
    const party = pending.bound_party;
    return {
      is_accomplished: true, reported_fallen: 0,
      statistics: {
        elapsed_time_ms: 12000, max_combo: 45, max_combo_count: 45, damage_deal_max: hit,
        rogue_fallen_slots: 0, zones: [{members: party.main.map(() => ({encoffin_count: 0}))}],
        party: {main: party.main, unison: party.unison ?? []},
        rogue_scaling: {
          schema: t.schema, ticket_sha256: t.sha256, sequence: '1', elapsed_frames: String(frames),
          hp_remaining: '0', logical_damage: String(hp), cumulative_damage: String(BigInt(t.damage_before) + hp),
          scaled_damage: String(hp / scale), damage_remainder: String(hp % scale), single_hit_max: hit,
          effect_counters: {}, carryover: t.carryover,
          enemy_reports: (t.enemies ?? []).map(enemy => ({
            instance_id: enemy.instance_id, logical_damage: enemy.counted ? enemy.hp : '0',
            hp_remaining: enemy.counted ? '0' : enemy.hp,
          })),
          undying_windows: windows.length ? windows : undefined,
        },
        relic_v6: relic && {ticket_sha256: relic.sha256, assembly_sha256: hash(relic.assembly),
          behaviors_sha256: hash(relic.behaviors), carryover: relic.carryover},
        rogue_battle_boons: boon && {
          schema: boon.schema, manifest_sha256: boon.manifest_sha256, map_sha256: boon.map_sha256,
          mode: pending.native_v7?.weakness?.mode, rejected: [],
          applied: load('./rogue-battle-boons-v2').assembly(
            run, party, boon.owners[0]?.owner ?? 'self', pending.native_v7, boon),
        },
      },
    };
  }

  function ticket(run, pending) {
    const node = run.map?.floors?.flat().find(row => row.node_id === pending.node_id);
    const plan = pending.difficulty_v6 ?? node?.difficulty_v6;
    return {
      run_id: run.run_id, node_id: pending.node_id, play_id: pending.play_bind,
      map_number: Number(run.sr006?.r9?.map_number ?? 0), floor: Number(node?.floor ?? run.floor),
      quest_id: pending.quest_id, host_quest_id: plan?.native_quest_id,
      source_quest_id: plan?.actual_source_quest_id, resource_sha256: plan?.native_manifest_hash,
      seed: run.seed, rule_hash: run.sr009?.rules_hash, map_hash: run.sr009?.map_hash,
      bound_party: pending.bound_party, bound_snapshot: pending.bound_snapshot,
      scaling: pending.scaling_ticket, relic: pending.relic_v6_ticket,
      supplies: pending.battle_supply_ticket, native_v7: pending.native_v7, boons: pending.native_battle_boons,
    };
  }

  const hashTicket = value => load('./rogue-wide-decimal-v1').hash(value);
  global.__wf_simulation_battle = {scriptResult, ticket, hashTicket};
})(globalThis);
