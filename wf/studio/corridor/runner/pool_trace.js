(function (global) {
  'use strict';
  const {makeRequire} = global.__wf_internal;
  const load = makeRequire('/wf/out/lib');
  const identity = value => value?.entry ? identity(value.entry) :
    (value?.id ?? value?.ability_soul_id ?? value?.relic_id ?? value ?? null);

  function candidates(values) {
    return values.map(x => ({
      id: identity(x), tier: x.entry?.tier ?? x.tier ?? null,
      element: x.entry?.element ?? x.element ?? null,
      min_act: x.entry?.min_act ?? x.min_act ?? null,
      starter_eligible: x.entry?.starter_eligible ?? x.starter_eligible ?? null,
    }));
  }

  function cards(values) {
    return (values ?? []).map(x => ({
      id: identity(x), type: x.kind ?? x.type ?? null, tier: x.tier ?? null,
      element: x.element ?? null, price: x.price ?? null, tags: x.archetype_vector ?? null,
      ...(x.kind === 'character_group' ? {characters: cards(x.characters)} : {}),
    }));
  }

  function install() {
    let step, entry, context, previewRefresh;
    const loadFilters = [];
    const add = (stage, data) => {
      if (step && entry) step.push({entry, stage, ...context, ...data});
    };
    const wrap = (object, name, observe) => {
      const original = object[name];
      if (typeof original !== 'function') throw Error('POOL_TRACE_HOOK_MISSING:' + name);
      object[name] = function (...args) { return observe(original.bind(this), args); };
    };
    const inEntry = (name, run, next) => {
      const old = entry, before = context;
      entry = name;
      context = {
        run_id: run?.run_id ?? null, seed: run?.seed ?? null, act: run?.act ?? null,
        element: run?.locked_element ?? run?.start_element ?? null,
      };
      try { return next(); } finally { entry = old; context = before; }
    };
    const filter = (obj, method, stage, input, info = () => ({})) => {
      wrap(obj, method, (fn, args) => {
        const out = fn(...args);
        if (step && entry) {
          const before = input(args);
          const kept = new Set(out.map(identity));
          add(stage, { ...info(args), admitted: candidates(out),
            rejected: before.filter(x => !kept.has(identity(x))).map(identity) });
        }
        return out;
      });
    };
    const wrapRng = (rng, label) => {
      for (const method of ['weighted', 'pick', 'shuffle']) {
        wrap(rng, method, (fn, [values]) => {
          const out = fn(values);
          if (step && entry) {
            const weights = method === 'weighted'
              ? values.map(([x, w]) => [identity(x), w]) : values.map(x => [identity(x), 1]);
            add(method === 'shuffle' ? 'seeded_order' : 'draw', {
              stream: label, method, weights,
              selected: method === 'shuffle' ? out.map(identity) : identity(out),
            });
          }
          return out;
        });
      }
      return rng;
    };
    const named = load('./rogue-random-v3h');
    wrap(named, 'makeRng', (fn, args) => wrapRng(fn(...args), args[1]));

    const mod = load('./rogue-mod-weight-v1');
    wrap(mod, 'scaleEntries', (fn, args) => {
      const before = step && entry ? args[0].map(row => row.slice()) : null;
      const result = fn(...args);
      if (before) add('mod_weight', {before, weights: result.map(row => row.slice()),
        mods_already: args[2] ?? 0, eligible: args[1].length, eligible_mod: args[1].filter(mod.isMod).length});
      return result;
    });
    wrap(mod, 'capRolled', (fn, args) => {
      const before = step && entry ? args[0].slice() : null;
      const out = fn(...args);
      if (before) add('mod_cap', {before, selected: out.slice()});
      return out;
    });
    const supply = load('./rogue-mod-supply-v3l');
    wrap(supply, 'reserve', (fn, args) => {
      const result = fn(...args);
      if (step && entry) add('mod_supply', {source: result.source, probability: result.p_mod_effective,
        slots: result.mod_slots?.map(({slot, id}) => ({slot, id})), denial: result.denial});
      return result;
    });

    const build = load('./rogue-build-v3h');
    wrap(build, 'probabilities', (fn, args) => {
      const out = fn(...args);
      if (step && entry) add('archetype_weight', {
        basis: args[1], options: args[2],
        weights: args[0].map((row, i) => [identity(row), row.base_weight, out[i], row.vector]),
      });
      return out;
    });
    const policy = load('./rogue-pool-policy-v3g');
    const kinds = ['characters', 'weapons', 'souls'];
    wrap(policy, 'apply', (fn, args) => {
      const out = fn(...args);
      for (const kind of kinds) {
        const kept = new Set(out[kind].map(identity));
        const rejected = args[0][kind].filter(x => !kept.has(identity(x))).map(identity);
        if (rejected.length) loadFilters.push({kind, stage: 'load_policy', rejected});
      }
      return out;
    });
    wrap(policy, 'offerEnv', (fn, args) => {
      // The shop's actual entry includes a policy pass before the character draw.
      const out = fn(...args);
      if (step && (entry || args[3] === 'shop')) {
        for (const kind of kinds) {
          const kept = new Set(out.data[kind].map(identity));
          const row = {kind, purpose: args[3] ?? 'reward', floor: args[1],
            admitted: candidates(out.data[kind]), rejected: args[0].data[kind].filter(x => !kept.has(identity(x))).map(identity)};
          if (entry) add('offer_policy', row);
          else step.push({entry: 'shop', stage: 'offer_policy', ...row});
        }
      }
      return out;
    });
    const weapons = load('./rogue-weapon-pool-v3k');
    filter(weapons, 'filter', 'weapon_filter', args => args[2] ?? args[0].data.weapons,
      args => ({source: args[3]?.source ?? null}));
    const souls = load('./rogue-souls-v3');
    filter(souls, 'choices', 'soul_filter', args => args[0].data.souls);
    const chars = load('./rogue-characters-v3i');
    filter(chars, 'filterStandard', 'character_filter', args => args[2] ?? args[0].data.characters,
      args => ({source: args[3]?.source ?? null, channel: args[3]?.channel ?? 'owned'}));
    const pools = load('./rogue-pack-pools-v4d');
    wrap(pools, 'pools', (fn, args) => {
      const out = fn(...args);
      if (step && entry) {
        for (const [kind, rows] of Object.entries(out)) {
          const kept = new Set(rows.map(identity));
          const source = args[0].data[kind === 'soul' ? 'souls' : kind + 's'];
          add('reward_filter', {kind, node: args[2].node_id, admitted: candidates(rows),
            rejected: source.filter(x => !kept.has(identity(x))).map(identity)});
        }
      }
      return out;
    });
    wrap(load('./rogue-tier-policy'), 'offerWeights', (fn, args) => {
      const out = fn(...args);
      if (step && entry) add('offer_weights', {before: args[2], weights: out});
      return out;
    });
    const core = load('./rogue-corridor').__test;
    wrap(core, 'opMove', (fn, args) => {
      if (core.findNode(args[1], Number(args[3].node_id))?.kind !== 'shop') return fn(...args);
      return inEntry('shop', args[1], () => {
        const out = fn(...args);
        const pending = args[1].pending;
        add('result', {node: pending?.node_id, cards: cards(pending?.stock), error: out.error ?? null});
        if (previewRefresh && pending?.kind === 'shop' && !out.error) {
          previewRefresh = false;
          // Preview the reroll on a fork of the same shelf without changing the walk.
          const [env, run, meta] = args;
          core.opShopService(env, JSON.parse(JSON.stringify(run)), JSON.parse(JSON.stringify(meta)),
                             {revision: run.revision, kind: 'refresh'});
        }
        return out;
      });
    });
    wrap(core, 'opShopService', (fn, args) => {
      if (args[3].kind !== 'refresh') return fn(...args);
      return inEntry('reroll', args[1], () => {
        const before = cards(args[1].pending?.stock);
        const out = fn(...args);
        add('result', {before, cards: cards(args[1].pending?.stock), error: out.error ?? null, source: 'shop_refresh'});
        return out;
      });
    });
    wrap(core, 'opRewardReroll', (fn, args) => inEntry('reroll', args[1], () => {
      const out = fn(...args);
      if (out.error) add('result', {error: out.error, source: 'reward_reroll'});
      return out;
    }));
    const starts = load('./rogue-starter-nine-v3i');
    wrap(starts, 'buildPacks', (fn, args) => inEntry('start', args[4]?.run, () => {
      const [, env, element, seed, helpers] = args;
      const traced = step && helpers?.makeRng ? {...helpers, makeRng: (...input) =>
        wrapRng(helpers.makeRng(...input), input[1])} : helpers;
      const packs = fn(args[0], env, element, seed, traced);
      add('result', {element, seed, packs: packs.map(p => ({index: p.index, available: p.available,
        reasons: p.reasons, archetype: p.archetype, characters: cards(p.characters), weapons: cards(p.weapons)}))});
      return packs;
    }));
    wrap(load('./rogue-reward-pack-v4d'), 'steps', (fn, args) => inEntry('battle', args[1], () => {
      const out = fn(...args);
      if (out) add('result', {node: args[2].node_id, offers: out.map(s => ({
        type: s.type, composition: s.rolled_composition, cards: cards(s.choices),
      }))});
      return out;
    }));
    const draw = load('./rogue-character-draw-v3i');
    wrap(draw, 'shopCharacters', (fn, args) => inEntry(args[5]?.refreshCount ? 'reroll' : 'shop', args[2], () => {
      const out = fn(...args);
      add('character_offer', {node: args[3].node_id, cards: cards(out)});
      return out;
    }));
    wrap(draw, 'reroll', (fn, args) => inEntry('reroll', args[2], () => {
      const copy = args.slice();
      if (step) copy[4] = wrapRng({...args[4]}, 'reward_reroll');
      const before = step ? cards(args[3].choices) : null;
      const out = fn(...copy);
      add('result', {before, cards: cards(args[3].choices), error: out.error ?? null});
      return out;
    }));
    return {
      begin(probeRefresh) {
        previewRefresh = probeRefresh;
        step = loadFilters.splice(0).map(row => ({entry: 'start', ...row}));
      },
      end() { const out = step; step = null; return out; },
    };
  }

  global.__wf_install_pool_trace = install;
})(globalThis);
