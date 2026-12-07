(() => {
  const dispatch = globalThis.__wf_dispatch;
  const load = globalThis.__wf_internal.makeRequire('/wf/out/lib');
  globalThis.__wf_dispatch = (op, body) => {
    if (op !== 'c07_sample') return dispatch(op, body);
    const {makeRng} = load('./rogue-random-v3h');
    const build = load('./rogue-build-v3h');
    const policy = load('./rogue-pool-policy-v3g');
    const mod = load('./rogue-mod-weight-v1');
    const candidates = [
      {id:'skill', base_weight:1, vector:{skill_damage:1}, tier:1},
      {id:'pf', base_weight:1, vector:{power_flip:1}, tier:1},
      {id:'zero', base_weight:0, vector:{skill_damage:1}, tier:1},
      {id:'ban', base_weight:100, enabled:false, vector:{skill_damage:1}, tier:1},
    ];
    const tags = [{}, {skill_damage:1}, {power_flip:1}];
    const rarity = [[1, 7], [2, 2], [3, 1], [4, 2]];
    const legal = [...candidates.filter(x => x.enabled !== false),
      {id:'mod', power_class:'mod_high', tier:4}];
    const adjusted = mod.scaleEntries(rarity.map(row => row.slice()), legal);
    const first = 85000, count = 128;
    return JSON.stringify({count, adjusted, rarity, capped:mod.scaleEntries(rarity.map(row => row.slice()), legal, 3),
      entries:['start','battle','shop','reroll'].map(source => {
        const pool = candidates.filter(x => policy.eligible(x, 1, source === 'shop' ? 'shop' : 'reward')
          && (source !== 'start' || policy.starterEligible(x)));
        const weights = tags.map(basis => build.probabilities(pool, basis, {act:1, enabled:true}));
        const picks = weights.map(rows => Array.from({length:count}, (_, i) =>
          makeRng(first+i,source).weighted(pool.map((x,j) => [x.id,rows[j]]))));
        const raw = Array.from({length:count}, (_, i) => makeRng(first+i,source)
          .weighted(pool.map(x => [x.id,x.base_weight])));
        const tiers = Array.from({length:count}, (_, i) => makeRng(first+i,source+':tier').weighted(adjusted));
        const rawTiers = Array.from({length:count}, (_, i) => makeRng(first+i,source+':tier').weighted(rarity));
        return {source,weights,picks,raw,tiers,rawTiers};
      })});
  };
})();
