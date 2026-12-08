(function (global) {
  'use strict';
  const dispatch = global.__wf_dispatch;
  const {makeRequire, processShim} = global.__wf_internal;
  const load = makeRequire('/wf/out/lib');

  function probe(lane, flagKeys) {
    const all = lane === 'solo' ? JSON.parse(dispatch('init', '{}')) :
      load('./rogue-coop-runs-v1').core().loadAll();
    return {
      content_version: all.content_version ?? all.cfg.content_version,
      profile: all.profile,
      flags: Object.fromEntries(flagKeys.map(key => [key, processShim.env[key] ?? null])),
    };
  }

  function roomHashes(value) {
    const {receive} = load('./apply-patch.cjs');
    let member = receive(null, value.initial);
    const rows = [{rev: member.rev, c1: member.state_hash}];
    for (const frame of value.revisions) {
      if (frame.rev !== member.rev + 1 || frame.base_rev !== member.rev ||
          frame.base_hash !== member.state_hash || frame.host_epoch !== member.host_epoch) {
        throw new Error('ORACLE_ROOM_REVISION:' + frame.rev);
      }
      member = receive(member, frame);
      rows.push({rev: member.rev, c1: member.state_hash});
    }
    const final = receive(null, value.final);
    if (final.rev !== member.rev || final.state_hash !== member.state_hash ||
        final.session_id !== member.session_id || final.host_epoch !== member.host_epoch) {
      throw new Error('ORACLE_ROOM_FINAL_STATE');
    }
    return rows;
  }

  function finishStep(lane, step, value) {
    if (value?.error || value?.ok === false) {
      return {op: step.op, error: value.error ?? {code: 'RULE_REJECTED'}, value};
    }
    const c1 = lane === 'room' && value?.initial && Array.isArray(value.revisions) && value.final
      ? roomHashes(value) : undefined;
    return {op: step.op, value, c1};
  }

  function bodyFor(step, seed, now) {
    const body = step.body ?? {};
    switch (step.op) {
      case 'gate_simulate_seed':
      case 'difficulty_curve':
      case 'difficulty_checkpoint': return {...body, seed, fixed_now: now};
      case 'start': return {...body, seed, started_at: now};
      case 'room_gate': return {...body, seed, fixed_now: now, raw: false};
      case 'room_trace':
      case 'room_create': return {...body, world_seed: seed, now_ms: now};
      default: return body;
    }
  }

  global.__wf_dispatch = function (op, raw) {
    if (op !== 'oracle_run') return dispatch(op, raw);
    const {lane, flag_keys: flagKeys, expected, case: script} = JSON.parse(raw);
    raw = '';
    const RealDate = global.Date;
    const now = script.now_ms;
    global.Date = class FixedDate extends RealDate {
      constructor(...args) { super(...(args.length ? args : [now])); }
      static now() { return now; }
    };
    try {
      const observer = script.pool_trace ? global.__wf_install_pool_trace() : null;
      const identity = probe(lane, flagKeys);
      if (identity.content_version !== expected.content_version || identity.profile !== expected.profile ||
          flagKeys.some(key => identity.flags[key] !== expected.flags[key])) {
        return JSON.stringify({identity});
      }
      let member = null;
      const receive = lane === 'room' ? load('./apply-patch.cjs').receive : null;
      const steps = script.steps.map(step => {
        let value;
        let observations;
        const poolWalk = observer && ['pool_walk', 'room_pool_walk'].includes(step.op);
        if (observer) observer.begin(poolWalk && lane === 'solo');
        try {
          const body = bodyFor(step, script.seed, now);
          const difficulty = global.__wf_difficulty;
          const shopWalk = script.shop_trace && ['shop_walk', 'room_shop_walk'].includes(step.op);
          value = step.op === 'simulate_run' && lane === 'solo' ? global.__wf_simulate_run(script, dispatch)
            : shopWalk ? global.__wf_shop_walk(lane, step, script, dispatch)
            : poolWalk ? global.__wf_pool_walk(lane, step, script, dispatch)
            : Object.hasOwn(difficulty ?? {}, step.op) ? difficulty[step.op](body)
            : JSON.parse(dispatch(step.op, JSON.stringify(body)));
        } catch (error) {
          return {op: step.op, error: {name: error.name, message: error.message}, thrown: true};
        } finally {
          if (observer) observations = observer.end();
        }
        const row = finishStep(lane, step, value);
        if (observations?.length) row.pool_trace = observations;
        if (receive && !row.error && ['room_create', 'room_import', 'room_step', 'room_full'].includes(step.op)) {
          const previous = step.op === 'room_step' ? member : null;
          member = receive(previous, value);
          row.c1 = [{rev: member.rev, c1: member.state_hash}];
        }
        return row;
      });
      return JSON.stringify({identity, steps});
    } finally {
      global.Date = RealDate;
    }
  };
})(globalThis);
