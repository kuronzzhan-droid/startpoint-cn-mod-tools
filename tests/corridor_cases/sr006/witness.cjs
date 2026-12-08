/* Run the actual SR-006 modules against an isolated, deterministic save. */
function sr006Witness(load, draft) {
  const R = load('./rogue-relic-rules-v6');
  const S = load('./rogue-supplies-v6');
  const B = load('./rogue-supply-battle-v6');
  const E = load('./rogue-effect-table-v6');
  const N = load('./rogue-relic-native-v6');
  const G = load('./rogue-relic-growth-v6');
  const O = load('./rogue-relic-operations-v6');
  const W = load('./rogue-wide-decimal-v1');
  const cfg = structuredClone(load('./rogue-relic-config-v6.json'));
  cfg.supply_catalog = structuredClone(load('./rogue-supply-catalog-v6'));
  const table = structuredClone(E.table());
  if (draft) {
    cfg.relics.push(draft.relic);
    table.entries.push(...draft.entries);
    if (draft.registerSupplyFixture) {
      // Test-only catalogue adapter for a prospective ID. The real JS catalogue
      // and native dispatcher keep their fixed registrations.
      const template = cfg.supply_catalog.find((row) => row.supply_id === 'SP03');
      const item = draft.entries.find((row) => row.kind === 'supply');
      cfg.supply_catalog.push({ ...template, supply_id: item.id, effect_rows: item.effects });
    }
  }
  const run = {
    run_id: 'sr006-fixture', revision: 3, seed: 606, status: 'active', gold: 900, relic_level: '0',
    element_mode: 'all', start_element: 1, relics: [], stats: { gold_spent: 0 },
    roster: [{ character_id: 101, element: 1, level: 80 }], map: { floors: [[{ node_id: 1, kind: 'battle' }]] },
    sr009: {},
    sr006: { version: R.VERSION, config: cfg, config_hash: W.hash(cfg), manifest_sha256: W.hash(cfg.relics),
      effect_table: table, receipts: {}, battle_receipts: {}, serial: 0, gold_ledger: [], used_shop: {} },
    pending: { kind: 'battle', node_id: 1, source: 'battle' },
  };
  const env = {};
  const call = (action) => {
    try { return action()?.error?.code ?? null; }
    catch (error) { return error.code ?? error.message; }
  };
  S.freeze(run);
  const byMode = (profile) => ({
    relics: cfg.relics.filter((row) => R.allowed(profile, row)).map((row) => row.relic_id),
    supplies: cfg.supply_catalog.filter((row) => S.allowed(profile, row)).map((row) => row.supply_id),
  });
  const modes = Object.fromEntries(['fixed', 'all'].flatMap((element_mode) =>
    [false, true].map((coop) => [element_mode + (coop ? '/coop' : '/solo'),
      byMode({ ...run, element_mode, ...(coop ? { coop_v1: {} } : {}) })])));
  const endless = {
    ordinary: R.allowed(run, R.definition(run, 'Z01')),
    denied: R.grant(env, run, 'Z01')?.code,
  };
  run.sr006.r9 = { mode: 'endless' };
  endless.eligible = R.allowed(run, R.definition(run, 'Z01'));
  const rng = { weighted: (options) => options[0][0], pick: (options) => options[0] };
  const onlyEndless = (row) => row.endless_only;
  endless.offers = [R.select(env, run, rng, 2, {}, [], onlyEndless).map((row) => row.id),
    R.select({ offer_purpose: 'endless_boss' }, run, rng, 2, {}, [], onlyEndless).map((row) => row.id)];
  delete run.sr006.r9;
  const relicId = draft?.relic.relic_id ?? 'C01';
  const receipt = (key) => R.grant(env, run, relicId, { source_receipt: key });
  const basePrice = cfg.economy.relic_prices.common;
  const quotes = [G.quote(run, basePrice, { relic_id: relicId })];
  receipt('grant-1');
  quotes.push(G.quote(run, basePrice, { relic_id: relicId }));
  receipt('grant-1');
  receipt('grant-2');
  quotes.push(G.quote(run, basePrice, { relic_id: relicId }));
  const relicTicket = N.ticket(run, { main: [101] }, 301, 'play01');
  const relicCard = R.card(run, R.definition(run, relicId));

  const supplyId = draft?.entries.find((row) => row.kind === 'supply').id ?? 'SP03';
  const supply = S.give(run, supplyId);
  const draftRegistrationError = supply.error?.code ?? null;
  const battle = supply.item ?? S.give(run, 'SP03').item;
  const oil = S.give(run, 'SP16').item;
  S.give(run, 'SP14');
  const overflow = S.give(run, 'SP01', { kind: 'drop', cashout: true }).pending;
  const beforeOverflow = run.supplies.map((row) => row.instance_id);
  const wrongOffer = call(() => S.resolve(run, { offer_id: 'wrong', decline: true }));
  const replace = call(() => S.resolve(run, { offer_id: overflow.offer_id, replace_instance_id: beforeOverflow[2] }));
  const replayOverflow = call(() => S.resolve(run, { offer_id: overflow.offer_id, decline: true }));
  const invalidTarget = call(() => B.issue(run, 301, 'play01', [oil.instance_id], { [oil.instance_id]: 7 }));
  const ticket = B.issue(run, 301, 'play01', [oil.instance_id], { [oil.instance_id]: 4 });
  const replayTicket = B.issue(run, 301, 'play01', [], {});
  const use = { instance_id: battle.instance_id, slot: 0, sequence: '1', frame: '30' };
  const context = (uses, hash = ticket.sha256) => ({
    statistics: { battle_supply_usage: uses, battle_supply_ticket_sha256: hash, battle_supply_elapsed_frames: '60' },
  });
  const duplicateUse = call(() => B.settlementUsage(run, run.pending, context([use, { ...use, sequence: '2', frame: '60' }])));
  const wrongDigest = call(() => B.settlementUsage(run, run.pending, context([use], '0'.repeat(64))));
  const beforeSettle = run.supplies.map((row) => row.instance_id);
  const uses = B.settlementUsage(run, run.pending, context([use]));
  B.commit(run, run.pending, uses);
  const afterSettle = run.supplies.map((row) => row.instance_id);
  const settlement = run.sr006.receipts.play01;
  const replayCommit = call(() => B.commit(run, run.pending, uses));
  const replayRollback = call(() => B.rollback(run, { ticket_sha256: ticket.sha256 }, {}));

  run.pending = { kind: 'shop', node_id: 2, refresh_count: 0 };
  S.decorate(run);
  const stock = run.pending.sr006_supply_stock[0];
  const beforeGold = run.gold;
  const fullShop = { ...run, supply_slots: run.supplies.length };
  const fullShopError = call(() => O.purchase(env, fullShop, { slot: stock.slot, revision: run.revision }));
  const fullShopGold = fullShop.gold;
  const shopBuy = call(() => O.purchase(env, run, { slot: stock.slot, revision: run.revision }));
  const replayPurchase = call(() => O.purchase(env, run, { slot: stock.slot, revision: run.revision }));
  return {
    catalogue: { relics: cfg.relics, supplies: cfg.supply_catalog, table, capacity: cfg.supplies, modes },
    endless, relic: { quotes, ticket: relicTicket, card: relicCard, receipts: {
      first: run.sr006.receipts['grant-1'], second: run.sr006.receipts['grant-2'],
    } },
    supply: { draftRegistrationError, overflow, beforeOverflow, wrongOffer, replace, replayOverflow, invalidTarget,
      ticket, replayHash: replayTicket.sha256, duplicateUse, wrongDigest, beforeSettle, afterSettle, settlement,
      replayCommit, replayRollback,
      shop: { stock, beforeGold, afterGold: run.gold, fullShopError, fullShopGold, shopBuy, replayPurchase } },
  };
}

if (typeof module !== 'undefined') module.exports = sr006Witness;
