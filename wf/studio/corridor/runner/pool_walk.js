(function (global) {
  'use strict';
  const load = global.__wf_internal.makeRequire('/wf/out/lib');

  function roomShop(room, observeShop) {
    const {withRoom} = load('./room-services.cjs');
    const {core} = load('./rogue-coop-runs-v1');
    const rules = core();
    const nodes = room.map.floors.flat();
    const floor = nodes.find(n => n.node_id === room.position)?.floor ?? 0;
    const shop = nodes.find(n => n.kind === 'shop' && n.floor > floor);
    if (!shop) return [];
    const prior = nodes.find(n => n.next?.includes(shop.node_id));
    if (!prior) return [];
    return withRoom({...room}, room.clock_ms, () => room.members.map(member => {
      const {run, meta} = structuredClone(room.runs[member.player_id]);
      run.map = structuredClone(room.map);
      run.position = prior.node_id;
      run.floor = prior.floor;
      run.act = prior.act;
      run.act_floor = prior.act_floor;
      const env = global.__room_scope().env(member.player_id, run);
      const moved = rules.opMove(env, run, meta, {node_id: shop.node_id, revision: run.revision});
      if (moved.error) return {seat: member.seat, node: shop.node_id, error: moved.error};
      rules.completeTeamCostNode(run, 'move', moved);
      run.revision++;
      if (observeShop) return observeShop(rules, env, run, meta, member.seat, shop.node_id);
      rules.normalizeRun(env, run);
      const refresh = rules.opShopService(env, run, meta, {kind: 'refresh', revision: run.revision});
      return {seat: member.seat, node: shop.node_id, error: refresh.error ?? null};
    }));
  }

  // The L1 fixture already supplies scripted settlements and personal choice policy.
  // Replay its opening and first battle, then preview the first shop on each
  // seat's detached run. A shelf-only observer can use the route after choosing a starter.
  // The room's C1 replay ends before the detached shop.
  function roomWalk({seed, now, seats, element_mode}, observeShop) {
    const {Room} = load('./room-runtime.cjs');
    const {nextIntent} = load('./fixture-driver.cjs');
    const host = new Room({world_seed: seed, now_ms: now, seats, element_mode, ascension: 0});
    const initial = host.full(), revisions = [];
    let battles = 0;
    for (let i = 0; i < 50; i++) {
      if ((battles || observeShop) && host.room.phase === 'ROUTE') break;
      const next = nextIntent(host.room);
      if (!next) break;
      revisions.push(host.step(next.seat, next.intent));
      if (next.intent.op === 'battle_finish') battles++;
    }
    const final = host.full();
    const shopFork = (battles || observeShop) && host.room.phase === 'ROUTE' ? roomShop(host.room, observeShop) : [];
    return {initial, revisions, final, coverage: {battles, shop_fork: shopFork}};
  }

  global.__wf_pool_walk = (lane, step, script, dispatch, observeShop) => {
    const body = {seed: script.seed, now: script.now_ms, ...step.body};
    return lane === 'room' ? roomWalk(body, observeShop) : JSON.parse(dispatch('gate_simulate_seed', JSON.stringify({
      seed: body.seed, fixed_now: body.now, element_mode: body.element_mode, ascension: '0', max_steps: 38,
    })));
  };
})(globalThis);
