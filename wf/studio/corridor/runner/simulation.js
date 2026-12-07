(function (global) {
  'use strict';
  const load = global.__wf_internal.makeRequire('/wf/out/lib');
  const {scriptResult, ticket, hashTicket} = global.__wf_simulation_battle;
  const automatic = (op, body = {}) => ({op, body});
  const usable = row => row && row.available !== false && !row.disabled && row.type !== 'unavailable';
  const partySlots = ['main', 'unison', 'weapons', 'souls'];
  const restOptions = (run, pending) => {
    const used = pending.sr006_actions ?? [];
    return [
      ...(!used.includes('heal') ? [{option: 'heal'}] : []),
      ...['upgrade', 'mastery'].filter(option => !used.includes(option)).flatMap(option =>
        (run.roster ?? []).map(row => ({option, character_id: row.character_id}))),
      {option: 'continue'}, {option: 'leave'},
    ];
  };
  const location = run => ({
    act: Number(run.act ?? 1), floor: Number(run.floor ?? 0),
    map_number: Number(run.sr006?.r9?.map_number ?? 0),
  });

  function eventOptions(pending) {
    const options = pending.options ?? pending._event?.options ?? [];
    return options.map((row, index) => {
      const first = (row.targets ?? row.target_choices ?? row.candidates ?? [])[0];
      const target = first && typeof first === 'object'
        ? first.target_id ?? first.id ?? first.character_id ?? first.equipment_id ?? first.relic_id : first;
      return {option_id: row.option_id ?? row.id ?? index, option_index: index, index,
        ...(target == null ? {} : {target_id: target, character_id: target, equipment_id: target}),
        altar_index: row.altar_index, contract_ids: Array.isArray(pending.contracts) ? [] : undefined};
    });
  }

  function choices(run, repaired, party, partyApplied) {
    const p = run.pending;
    const one = (op, body) => [automatic(op, body)];
    const options = (op, rows) => rows.map(body => automatic(op, body));
    if (run.status === 'choosing_start' && p?.kind !== 'start_pack') {
      return options('choose_start', run.start_options.filter(row => usable(row) &&
        (run.element_mode === 'all' ? Number(row.element) === 0 : Number(row.element) > 0))
        .map(row => ({element: row.element})));
    }
    switch (p?.kind) {
      case 'start_pack': return options('choose_pack', p.packs.filter(usable).map(row => ({index: row.index})));
      case 'event': return options('event_choose', eventOptions(p));
      case 'shop': return one('shop_service', {kind: 'leave'});
      case 'rest': return options('rest_choose', restOptions(run, p));
      case 'supply_overflow': return one('resolve_supply', {offer_id: p.offer_id, decline: true});
      case 'reward': {
        const step = p.steps[p.step_index];
        const allowed = (step.choices ?? []).flatMap((row, index) => !usable(row) ? [] : [{
          index, choice_id: row.choice_id ?? row.id, offer_id: step.offer_id, reward_claim_id: step.reward_claim_id,
        }]);
        return options('reward_pick', [...allowed, {index: -1, reward_claim_id: step.reward_claim_id}]);
      }
      case 'battle': {
        if (p.play_bind) return one('settle_battle');
        const selected = run.selected_party ?? {set_index: 0, party_index: 0};
        if (party && !partyApplied) return one('party_set', {...selected, ...party});
        if (repaired === 1) return one('party_autofill', selected);
        if (repaired === 3) {
          const mains = (run.roster ?? []).filter(row => !row.allowed_run_positions || row.allowed_run_positions.includes('main'))
            .sort((a, b) => Number(a.team_cost ?? a.cost ?? 0) - Number(b.team_cost ?? b.cost ?? 0) ||
              Number(a.character_id) - Number(b.character_id));
          if (mains.length < 3) return [];
          const patch = Object.fromEntries(partySlots.map(slot => [slot, [null, null, null]]));
          return one('party_set', {...selected, ...patch, main: mains.slice(0, 3).map(row => row.character_id)});
        }
        return one('bind_battle', {node_id: p.node_id, quest_id: p.quest_id});
      }
      case undefined:
        if (run.status === 'cleared' && load('./rogue-r9-endless-v1').canContinue(run)) return one('continue_endless');
        return options('move', (run.reachable ?? []).map(node_id => ({node_id})));
      default: return [];
    }
  }

  function observe(result, run, action, observed) {
    const {op, body} = action;
    const loc = location(run);
    const position = run.position;
    const current = {step: result.steps.length, ...loc, position, op};
    const node = op === 'move' && run.map?.floors?.flat().find(row => String(row.node_id) === String(body.node_id));
    const reached = Number(node?.floor ?? loc.floor);
    const priorFloor = observed.floors.get(loc.map_number) ?? 0;
    if (reached > priorFloor) {
      observed.floors.set(loc.map_number, reached);
      result.floor += reached - priorFloor;
    }
    const themes = run.sr005?.themes ?? run.themes ?? [];
    if (themes.length && !observed.maps.has(loc.map_number)) {
      observed.maps.add(loc.map_number);
      for (const theme of themes) count(result.theme_frequency, String(theme));
      result.maps.push({step: current.step, map_number: loc.map_number, themes});
    }
    result.economy.push({...current, gold: run.gold, lives: run.lives, max_lives: run.max_lives,
      relics: run.relics?.length ?? 0, supplies: run.supplies?.length ?? 0, roster: run.roster?.length ?? 0});
    if (op === 'move') {
      result.path.push({...current, floor: reached, node_id: body.node_id, kind: node?.kind ?? run.pending?.kind});
    }
    const p = run.pending;
    if (!p) return;
    const step = p.kind === 'reward' ? p.steps[p.step_index] : null;
    const label = p.kind === 'reward' ? step?.type ?? 'reward' : p.kind;
    const cards = p.kind === 'start_pack' ? p.packs.filter(usable).flatMap(pack => [
      ...(pack.characters ?? []), ...(pack.weapons ?? []), ...(pack.souls ?? []),
    ]) : p.kind === 'shop' ? [...(p.stock ?? []), ...(p.sr006_supply_stock ?? []), ...(p.growth_items ?? [])] : step?.choices;
    if (!cards) return;
    const entries = cards.filter(usable).map(row => {
      const id = row.character_id ?? row.equipment_id ?? row.weapon_id ?? row.ability_soul_id ??
        row.relic_id ?? row.supply_id ?? row.id;
      return [String(row.kind ?? row.type ?? label), id, row.price ?? null, row.half_price ?? null,
        row.sold ?? null, row.slot ?? null];
    });
    const offer = JSON.stringify([loc.map_number, position, label, step?.offer_id, step?.reward_claim_id,
      p.refresh_count, step?.reroll_count, entries]);
    if (observed.offers.has(offer)) return;
    observed.offers.add(offer);
    result.offers.push({...current, source: label, entries});
    if (op !== 'shop_buy') {
      for (const [kind, id] of entries) {
        if (id != null) count(result.pool_frequency, `${label}/${kind}/${id}`);
      }
    }
  }

  function count(counts, key) {
    counts[key] = (counts[key] ?? 0) + 1;
  }

  function walk(script, dispatch) {
    const {seed, now_ms: now, steps: [step]} = script;
    const {ascension, element_mode, entry_mode, max_steps, stop_at, path, party, battle_mode, real_results} = step.body;
    const {default_capabilities, default_client_boons} = JSON.parse(dispatch('init', '{}'));
    const base = {client_capabilities: default_capabilities, client_battle_boons: default_client_boons};
    const call = (op, body) => JSON.parse(dispatch(op, JSON.stringify({...base, ...body})));
    const result = {seed, floor: 0, status: 'unstarted', stop: 'step_budget', cleared: false,
      battle_source: battle_mode, steps: [], path: [], maps: [], economy: [], offers: [],
      pool_frequency: Object.create(null), theme_frequency: Object.create(null), rejections: [], battles: []};
    const planned = new Map(path.map(row => [row.at, row]));
    const observed = {maps: new Set(), offers: new Set(), floors: new Map()};
    let run, partyApplied = false, repaired = 0, rejected = 0;
    let actEnd = null, milestone = false;
    const start = automatic('start', {
      seed, started_at: now, ascension: String(ascension), element_mode, entry_mode,
      run_id: 'rcl1-studio-' + seed, player_id: 1,
      ...(entry_mode === 'endless' ? {local_profile: {cloud: {modes: {
        ['solo_' + element_mode]: {highest_cleared: 10, formal_a10_clear: true},
      }}}} : {}),
    });

    for (let index = 1; index <= max_steps; index++) {
      global.__wf_gc?.();
      if (run) {
        const loc = location(run);
        if (run.status === 'cleared' && !run.pending && loc.map_number === 0) {
          result.stop = 'run_end';
          break;
        }
        if (stop_at === 'act_end' && actEnd && (!run.pending || loc.act !== actEnd.act ||
            loc.map_number !== actEnd.map_number)) {
          result.stop = 'act_end';
          break;
        }
        if (!['active', 'choosing_start', 'cleared'].includes(run.status)) {
          result.stop = 'run_end';
          break;
        }
      }
      const hand = planned.get(index);
      const candidates = index === 1 ? [start] : choices(run, repaired, party, partyApplied);
      const action = hand ?? candidates[rejected];
      if (!action) {
        result.stop = rejected ? 'choices_exhausted' : 'no_action';
        if (run?.pending) result.pending = run.pending.kind;
        break;
      }

      const {op} = action;
      let body = {...action.body, revision: run?.revision, run_id: run?.run_id ?? start.body.run_id};
      if (op === 'bind_battle') body.play_id = 'ccl_studio_' + seed + '_' + index;
      if (op === 'settle_battle') {
        const p = run.pending;
        const entry = ticket(run, p);
        const hash = hashTicket(entry);
        const real = real_results?.[hash];
        result.battles.push({step: index, ...entry, sha256: hash,
          source: battle_mode === 'real' && !real ? null : battle_mode});
        if (battle_mode === 'real' && !real) {
          result.stop = 'battle_adapter_required';
          break;
        }
        const settlement = battle_mode === 'real' ? real : scriptResult(run, p);
        body = {...settlement, play_id: p.play_bind, route: 'finish'};
      }
      const before = run && location(run);
      const pendingKind = run?.pending?.kind;
      const response = call(op, body);
      const error = response.error?.code ?? response.error ?? (response.ok === false ? 'RULE_REJECTED' : null);
      const row = {step: index, op, choice: action.body, ...(before ?? {act: 1, floor: 0, map_number: 0}),
        ...(hand ? {manual: true} : {}), ...(error ? {error} : {})};
      result.steps.push(row);
      if (error) {
        result.rejections.push(row);
        if (op === 'bind_battle' && error === 'TEAM_COST_EXCEEDED' && !party && (repaired === 0 || repaired === 2)) {
          repaired++;
        } else if (!hand) {
          rejected++;
        }
        if (op === 'start' || op === 'settle_battle') {
          result.stop = 'rule_rejected';
          break;
        }
        continue;
      }
      rejected = 0;
      if (op === 'party_set' || op === 'party_autofill') {
        partyApplied = true;
        if (repaired) repaired++;
      }
      run = response.rogue_corridor_run ?? response.run;
      if (!run) {
        result.stop = 'rule_state_missing';
        break;
      }
      if (op === 'settle_battle') {
        const last = result.battles.at(-1);
        last.settled = true;
        if (battle_mode === 'real') last.statistics = {
          clear: run.last_result?.accomplished === true, elapsed_ms: body.statistics.elapsed_time_ms,
          logical_damage: body.statistics.rogue_scaling?.logical_damage,
        };
        repaired = 0;
      }
      const loc = location(run);
      if (op === 'settle_battle' && run.last_result?.accomplished === true) {
        const node = run.map?.floors?.[loc.floor - 1]?.find(row => row.node_id === run.position);
        const beforeNode = result.battles.at(-1);
        if (node?.kind === 'boss' && (Number(run.act_floor) === 20 || loc.floor === Number(run.final_floor))) {
          if (!(ascension === 10 && loc.map_number === 0 && loc.floor === 60)) actEnd ??= loc;
        }
        if (beforeNode.map_number === 0 && loc.map_number > 0) {
          milestone = true;
          actEnd ??= before;
        }
      }
      if (before && (loc.act > before.act || loc.map_number > before.map_number) && op !== 'move') actEnd ??= before;
      if (before && before.map_number === 0 && loc.map_number > 0) milestone = true;
      if (op === 'settle_battle') row.pending_after = run.pending?.kind ?? null;
      if (pendingKind) row.pending_before = pendingKind;
      observe(result, run, action, observed);
    }
    if (run) {
      const loc = location(run);
      result.status = run.status;
      result.cleared = milestone || (run.status === 'cleared' && !run.pending);
      result.last = loc;
      if (result.stop === 'step_budget' && !run.pending) {
        if (run.status === 'cleared' && loc.map_number === 0 ||
            !['active', 'choosing_start', 'cleared'].includes(run.status)) result.stop = 'run_end';
        else if (actEnd && stop_at === 'act_end') result.stop = 'act_end';
      }
    }
    result.unused_path = path.filter(row => row.at > result.steps.length).map(row => row.at);
    return result;
  }

  global.__wf_simulate_run = walk;
})(globalThis);
