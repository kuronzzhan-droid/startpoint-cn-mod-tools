/* Put real shop reducers over an isolated deterministic save. */
function shopWitness(load) {
  const rules = load('./rogue-relic-rules-v6');
  const supplies = load('./rogue-supplies-v6');
  const growth = load('./rogue-relic-growth-v6');
  const operations = load('./rogue-relic-operations-v6');
  const policy = load('./rogue-pool-policy-v3g');
  const shop = load('./rogue-shop-v3h');
  const wide = load('./rogue-wide-decimal-v1');
  const config = structuredClone(load('./rogue-relic-config-v6.json'));
  config.supply_catalog = structuredClone(load('./rogue-supply-catalog-v6'));
  const table = load('./rogue-effect-table-v6').table();
  const env = {data: {policy: {shop: {
    item_overrides: {character: {'101': {price_override: 83, half_price_eligible: false}, '102': {enabled: false}}},
    service_overrides: {heal: {price_override: 45}, refresh: {enabled: false}},
  }}}};
  const code = value => value?.error?.code ?? null;
  const fixture = () => {
    const run = {
      run_id: 'shop-fixture', revision: 3, seed: 606, status: 'active', gold: 900,
      relic_level: '0', relics: [], roster: [], act: 2, floor: 24, position: 6, stats: {gold_spent: 0},
      sr006: {version: rules.VERSION, config, config_hash: wide.hash(config), manifest_sha256: wide.hash(config.relics),
        effect_table: table, receipts: {}, serial: 0, gold_ledger: [], items: [], used_shop: {}},
      pending: {kind: 'shop', node_id: 6, refresh_count: 0, stock: [], services: {}},
    };
    supplies.freeze(run);
    return run;
  };
  const run = fixture();
  const precedence = {
    fallback: policy.price(env, 'character', 100, 100),
    override: policy.price(env, 'character', 101, 100, {halfPrice: true}),
    blocked: policy.price(env, 'character', 102, 100),
    disabledService: shop.servicePrice(env, run, 'refresh', 25).unavailable_reason,
    heal: shop.servicePrice(env, run, 'heal', 60).price,
  };
  rules.decorate(run);
  const base = config.economy.relic_prices.common;
  const quote = (discount = false) => growth.quote(run, base, {relic_id: 'C01', half_price: discount}).price;
  const duplicates = [quote()];
  for (let i = 1; i <= 2; i++) {
    rules.grant(env, run, 'C01', {source_receipt: 'grant-' + i});
    duplicates.push(quote());
  }

  const coupon = supplies.give(run, 'SP22').item;
  const couponUse = code(supplies.use(env, run, {instance_id: coupon.instance_id}, {}));
  const discounts = {couponUse, coupon: run.pending.supply_discount, halfAndCoupon: quote(true),
    refreshDisplay: [run.pending.services.refresh_price]};
  run.pending.refresh_count = 1;
  rules.decorate(run);
  discounts.refreshDisplay.push(run.pending.services.refresh_price);

  const item = run.pending.sr006_supply_stock[0];
  const initial = {gold: run.gold, spent: run.stats.gold_spent, price: item.price, owned: run.supplies.length};
  const buy = {slot: item.slot, revision: run.revision};
  const op = (name, body) => operations.operation(env, run, {}, body, name, {});
  const sale = code(op('shop_service', {kind: 'sell_character', revision: run.revision}));
  const purchase = code(op('shop_buy', buy));
  run.revision++;
  const stale = code(op('shop_buy', buy));
  const repeated = code(op('shop_buy', {...buy, revision: run.revision}));
  const result = {purchase, stale, repeated, sold: item.sold, initial, gold: run.gold,
    spent: run.stats.gold_spent, owned: run.supplies.length};

  const curse = {relic_id: 'X01', instance_id: 'curse1'};
  run.relics.push(curse);
  const shelf = run.pending;
  run.pending = {kind: 'rest', node_id: 7, options: ['cleanse'], action_previews: {cleanse: {effective: true}}};
  rules.decorate(run);
  const camp = {options: run.pending.options,
    error: code(op('rest_choose', {option: 'cleanse', revision: run.revision}))};
  run.pending = shelf;
  rules.decorate(run);
  const cleanse = {price: shelf.services.cleanse_curse.price, before: run.gold};
  cleanse.error = code(op('shop_service', {kind: 'cleanse_curse', curse_instance_id: curse.instance_id,
    revision: run.revision}));
  cleanse.after = run.gold;
  cleanse.removed = !run.relics.some(r => r.instance_id === curse.instance_id);

  const spyglass = supplies.give(run, 'SP23').item;
  run.pending = {kind: 'battle', node_id: 7};
  const locked = code(supplies.use(env, run, {instance_id: spyglass.instance_id}, {}));
  run.pending = null;
  const used = code(supplies.use(env, run, {instance_id: spyglass.instance_id}, {}));
  const retry = code(supplies.use(env, run, {instance_id: spyglass.instance_id}, {}));
  return {precedence, duplicates, discounts, result, sale, camp, cleanse,
    reveal: {locked, used, retry, acts: run.sr006.revealed_acts, stillOwned: run.supplies.includes(spyglass)}};
}

function roomReveal(load, seats) {
  const operations = load('./rogue-room-actions-v6');
  const supplies = load('./rogue-supplies-v6');
  const store = load('./rogue-coop-store-v1');
  const common = load('./rogue-coop-common-v1');
  const runs = load('./rogue-coop-runs-v1');
  // Adapt DB persistence to detached fixture rows. The real SP23 dispatcher,
  // consumption, peer updates and revision increments still run.
  const members = Array.from({length: seats}, (_, seat) => ({player_id: seat + 1}));
  const values = new Map(members.map(({player_id}) => [player_id, {run: {
    run_id: 'room-spyglass-' + player_id, revision: 5, act: 2, supplies: [], supply_slots: 3,
    coop_v1: {}, pending: null, relics: [], sr006: {config: {}, supply_serial: 0},
  }}]));
  const run = values.get(1).run;
  const item = supplies.give(run, 'SP23').item;
  const restore = [store.run, store.saveRun, common.alive, runs.env];
  store.run = (_db, _session, player) => values.get(player);
  store.saveRun = (_db, _session, player, row) => values.set(player, row);
  common.alive = () => members;
  runs.env = () => ({});
  try {
    const body = {instance_id: item.instance_id};
    const first = operations.operation({}, {}, 1, 'use_supply', body, values.get(1));
    const repeated = operations.operation({}, {}, 1, 'use_supply', body, values.get(1));
    return {used: first.key === item.instance_id, repeated: repeated !== undefined,
      rows: [...values.values()].map(value => ({
        acts: value.run.sr006.revealed_acts, owned: value.run.supplies.length, revision: value.run.revision,
      }))};
  } finally {
    [store.run, store.saveRun, common.alive, runs.env] = restore;
  }
}

if (typeof module !== 'undefined') module.exports = {shopWitness, roomReveal};
