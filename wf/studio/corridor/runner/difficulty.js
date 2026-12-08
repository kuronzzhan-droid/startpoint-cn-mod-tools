(function (global) {
  'use strict';
  const {makeRequire} = global.__wf_internal;
  const load = makeRequire('/wf/out/lib');
  const dispatch = global.__wf_dispatch;
  const call = (op, body = {}) => JSON.parse(dispatch(op, JSON.stringify(body)));

  function summarize(run) {
    const r9 = run.sr006?.r9;
    const pressure = load('./rogue-pressure-v4t');
    const floors = (run.map?.floors ?? []).map(layer => layer.map(node => {
      const plan = node.difficulty_v6;
      return {
        node_id: node.node_id, act: node.act, floor: node.floor, act_floor: node.act_floor,
        kind: node.kind, next: node.next, boss_index: node.r9_boss_index,
        reward_source: node.reward_source, host_quest_id: plan?.native_quest_id,
        source_quest_id: plan?.actual_source_quest_id, native_manifest_hash: plan?.native_manifest_hash,
        hp: plan?.target_hp, attack: plan?.target_atk_envelope, scale: node.enemy_scale,
        exact: plan?.exact, wave_count: node.scaling_waves?.length,
        affixes: node.sr006_affix?.affixes?.map(row => row.id),
      };
    }));
    return {
      ascension: run.ascension, element_mode: run.sr009?.element_mode ?? run.element_mode ?? run.entry_element_mode,
      status: run.status,
      revision: run.revision, floor: run.floor, final_floor: run.final_floor,
      profile: run.v3n?.difficulty?.profile, rules_hash: run.sr009?.rules_hash,
      map_hash: run.sr009?.map_hash, map_number: r9?.map_number, cycle: run.sr009?.cycle,
      themes: run.sr005?.themes ?? run.themes, challenges: r9?.local_challenges?.map(row => row.id),
      gold: run.gold, lives: run.lives, max_lives: run.max_lives,
      gold_bps: run.v4t?.row.gold_bps,
      gold_for_10000: Object.fromEntries(Object.keys(run.v4t?.row.gold_bps ?? {}).map(
        source => [source, pressure.gold(run, source, 10000)])),
      damage_policy: load('./rogue-r9-rules-v1').policy(run), floors,
    };
  }

  function checkpoint(body, includeTrace = true) {
    if (!Number.isSafeInteger(body.max_steps) || body.max_steps < 1) {
      return {error: {code: 'DIFFICULTY_STEP_BUDGET_REQUIRED'}};
    }
    let result = call('gate_step_seed', body);
    // R8 advances exactly four reducer steps per call. The extra calls cover yields
    // where it emits a snapshot and allow one final resume to obtain the battle trace.
    const maxCalls = Math.ceil(body.max_steps / 4) + 3;
    for (let i = 0; result.pending && !result.checkpoint && i < maxCalls; i++) {
      result = call('gate_step_seed', {resume: true});
    }
    if (!result.checkpoint) return result.error ? result : {error: {code: 'DIFFICULTY_CHECKPOINT_MISSING'}, result};
    const {checkpoint: save, frozen_blobs} = result;
    if (!includeTrace) return summarize(save.run);
    for (let i = 0; result.pending && i < maxCalls; i++) result = call('gate_step_seed', {resume: true});
    if (!result.trace) return result.error ? result : {error: {code: 'DIFFICULTY_TRACE_MISSING'}, result};
    return {save, frozen_blobs, trace: result.trace};
  }

  function replay(body) {
    const restored = call('import_save', {save: body.save, frozen_blobs: body.frozen_blobs});
    if (!restored.restored) return {error: restored.error ?? {code: 'DIFFICULTY_RESTORE_FAILED'}};
    delete body.save;
    delete body.frozen_blobs;
    global.__wf_gc?.();
    const outputs = [];
    for (const {op, body: args} of body.actions) {
      const raw = dispatch(op, JSON.stringify(args));
      const result = JSON.parse(raw);
      if (result.error || result.ok === false) {
        return {error: result.error ?? {code: 'DIFFICULTY_REPLAY_REJECTED'}, operation: op};
      }
      outputs.push({op, sha256: global.__wf_sha256_hex(raw)});
      global.__wf_gc?.();
    }
    const exported = dispatch('export_save', '{}');
    return {restored, outputs, state_sha256: global.__wf_sha256_hex(exported),
      ...(body.return_save ? {save: JSON.parse(exported).save} : {})};
  }

  function kernel({where, base}) {
    const scaling = load('./content-v3j/uncapped-scaling-v1.json');
    const endless = load('./rogue-r9-config-v1.json').endless;
    return load('./rogue-scaling-math-v1').row(scaling, {...where, endless_config: endless}, base);
  }

  global.__wf_difficulty = {
    difficulty_curve: body => checkpoint({...body, capture: 0, max_steps: 32, entry_mode: 'main'}, false),
    difficulty_checkpoint: body => checkpoint(body),
    difficulty_replay: replay,
    difficulty_kernel: kernel,
    room_difficulty_endless: body => {
      const error = load('./rogue-r9-endless-v1').entryError({coop_v1_new_run: true}, body);
      return error ? {error} : {ok: true};
    },
  };
})(globalThis);
