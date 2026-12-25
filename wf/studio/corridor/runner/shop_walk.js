(function (global) {
  'use strict';
  const load = global.__wf_internal.makeRequire('/wf/out/lib');

  function shelf(run) {
    const p = run.pending;
    if (p?.kind !== 'shop') return null;
    const stock = [...p.stock, ...(p.sr006_supply_stock ?? []), ...(p.growth_items ?? [])];
    return {
      gold: run.gold, refresh_count: p.refresh_count ?? 0, discount: p.supply_discount ?? null,
      supply_slots: run.supply_slots ?? null, supplies_owned: run.supplies?.length ?? null,
      stock: stock.map(item => ({
        slot: item.slot, type: item.type, id: item.id ?? item.supply_id ?? item.kind,
        instance: item.stock_instance_id ?? null, base_price: item.base_price ?? null,
        price: item.price ?? null, half_price: !!item.half_price, sold: !!item.sold,
        unavailable_reason: item.unavailable_reason ?? null,
        duplicate_markup_bps: item.duplicate_markup_bps ?? null, modes: item.modes ?? null,
      })),
      services: structuredClone(p.services),
    };
  }

  function observe(core, env, run, meta, seat, node) {
    const decorate = () => {
      core.normalizeRun(env, run);
      if (run.sr006) load('./rogue-relic-rules-v6').decorate(run);
    };
    decorate();
    const before = shelf(run);
    if (!before) return {seat, node, before};
    const refresh = [];
    for (let i = 0; i < (run.coop_v1 ? 1 : 2); i++) {
      const gold = run.gold;
      const quoted = run.pending.services.refresh_price ?? null;
      const body = {kind: 'refresh', revision: run.revision};
      const result = core.opShopService(env, run, meta, body);
      if (!result.error) {
        core.completeTeamCostNode(run, 'shop_service', result, body);
        run.revision++;
        decorate();
      }
      refresh.push({quoted, charged: gold - run.gold, error: result.error?.code ?? null, shelf: shelf(run)});
      if (result.error) break;
    }
    return {seat, node, before, refresh};
  }

  function solo(body, dispatch) {
    const core = load('./rogue-corridor').__test;
    const move = core.opMove;
    let visit;
    core.opMove = function (env, run, meta, command) {
      const out = move.call(this, env, run, meta, command);
      if (!visit && !out.error && run.pending?.kind === 'shop') {
        visit = observe(core, env, structuredClone(run), structuredClone(meta), 0, run.pending.node_id);
      }
      return out;
    };
    try {
      const value = global.__wf_pool_walk('solo', {body}, {seed: body.seed, now_ms: body.now}, dispatch);
      if (value.error) return value;
      return {coverage: {shops: visit ? [visit] : []}};
    } finally {
      core.opMove = move;
    }
  }

  global.__wf_shop_walk = (lane, step, script, dispatch) => {
    const body = {...step.body, seed: script.seed, now: script.now_ms};
    if (lane === 'solo') return solo(body, dispatch);
    const replay = global.__wf_pool_walk(lane, step, script, dispatch, observe);
    return {
      initial: replay.initial, revisions: replay.revisions, final: replay.final,
      coverage: {shops: replay.coverage.shop_fork},
    };
  };
})(globalThis);
