'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const { resolve } = require('node:path');
const witness = require('./witness.cjs');

const source = process.env.WF_CORRIDOR_SR006_SERVER;
const load = source ? createRequire(resolve(source, 'out/lib/rogue-relic-rules-v6.js')) : null;
const options = { skip: !load && 'Set WF_CORRIDOR_SR006_SERVER to the read-only integrated sample' };
let saved;
const baseline = () => saved ??= witness(load);

test('SR-006 current directory aligns all 91 + 2 relics and 27 supplies', options, () => {
  const { relics, supplies, table, modes } = baseline().catalogue;
  const relicEntries = table.entries.filter((row) => row.kind === 'relic');
  const supplyEntries = table.entries.filter((row) => row.kind === 'supply');
  assert.equal(relics.filter((row) => !row.endless_only).length, 91);
  assert.deepEqual(relics.filter((row) => row.endless_only).map((row) => row.relic_id), ['Z01', 'Z02']);
  assert.equal(supplies.length, 27);
  assert.deepEqual(relics.map((row) => row.relic_id), relicEntries.map((row) => row.id));
  assert.deepEqual(supplies.map((row) => row.supply_id), supplyEntries.map((row) => row.id));
  for (const [i, definition] of relics.entries()) {
    const entry = relicEntries[i];
    assert.equal(definition.name, entry.name, entry.id);
    assert.equal(definition.rarity, entry.rarity, entry.id);
    const mechanics = (rows) => rows.map(({ note, ...wire }) => wire);
    assert.deepEqual(mechanics(definition.effect_rows), mechanics(entry.effects), entry.id);
  }
  for (const [i, definition] of supplies.entries()) {
    const entry = supplyEntries[i];
    assert.equal(definition.name, entry.name);
    assert.equal(definition.rarity, entry.rarity);
    assert.equal(definition.category, entry.use);
    assert.deepEqual(definition.effect_rows, entry.effects);
    assert.equal(definition.modes.includes('solo'), entry.modes !== 'coop');
    assert.equal(definition.modes.includes('coop'), entry.modes !== 'solo');
  }
  assert.ok(!modes['fixed/solo'].supplies.includes('SP13') && !modes['all/coop'].supplies.includes('SP10'));
  assert.deepEqual(baseline().endless, { ordinary: false, denied: 'SR006_RELIC_MODE_LOCKED',
    eligible: true, offers: [[], ['Z01', 'Z02']] });
});

test('duplicate relics stack effects and price while retry preserves the source receipt', options, () => {
  const { quotes, ticket, card, receipts } = baseline().relic;
  assert.deepEqual(quotes.map((quote) => quote.price), [150, 188, 225]);
  assert.deepEqual(quotes.map((quote) => quote.owned_copies), [0, 1, 2]);
  assert.notEqual(receipts.first.instance_id, receipts.second.instance_id);
  assert.equal(ticket.behaviors[0].count, '2');
  assert.equal(ticket.behaviors[0].effects[0].value, '12000');
  assert.deepEqual(ticket.behaviors[0].effects, card.effect_rows);
  assert.deepEqual(ticket.assembly[0].values_bps, [['12000', '12000']]);
});

test('targeting, consumption, receipt replay and shop capacity use the same frozen rules', options, () => {
  const result = baseline().supply;
  assert.equal(result.beforeOverflow.length, 3);
  assert.equal(result.overflow.decline_gold, '10');
  assert.equal(result.wrongOffer, 'SR006_SUPPLY_OFFER_MISMATCH');
  assert.equal(result.replace, null);
  assert.equal(result.replayOverflow, 'SR006_SUPPLY_OFFER_MISMATCH');
  assert.equal(result.invalidTarget, 'SR006_SUPPLY_ELEMENT_REQUIRED');
  assert.equal(result.ticket.prebattle[0].element, 4);
  assert.equal(result.ticket.prebattle[0].effects[0].value, '8000');
  assert.equal(result.ticket.battle[0].effects[0].value, '50');
  assert.equal(result.ticket.sha256, result.replayHash);
  assert.equal(result.beforeSettle.length - result.afterSettle.length, 1);
  assert.equal(result.duplicateUse, 'SR006_SUPPLY_USAGE_INVALID');
  assert.equal(result.wrongDigest, 'SR006_SUPPLY_TICKET_MISMATCH');
  assert.equal(result.replayCommit, 'SR006_SUPPLY_INVENTORY_CHANGED');
  assert.equal(result.replayRollback, 'SR006_ROLLBACK_NOT_AVAILABLE');
  assert.deepEqual(result.settlement, { supply_ticket: result.ticket.sha256, uses: [{
    instance_id: result.ticket.battle[0].instance_id, slot: 0, sequence: '1', frame: '30',
  }], terminal: true });
  assert.ok(result.shop.stock.sold);
  assert.equal(result.shop.fullShopError, 'SR006_SHOP_REPLACEMENT_REQUIRED');
  assert.equal(result.shop.fullShopGold, result.shop.beforeGold);
  assert.equal(result.shop.beforeGold - result.shop.afterGold, result.shop.stock.price);
  assert.equal(result.shop.shopBuy, null);
  assert.equal(result.shop.replayPurchase, 'SOLD_OUT');
});
