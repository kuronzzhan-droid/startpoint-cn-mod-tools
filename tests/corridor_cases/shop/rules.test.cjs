'use strict';
const assert = require('node:assert/strict');
const {test} = require('node:test');
const {createRequire} = require('node:module');
const {join} = require('node:path');
const {shopWitness} = require('./witness.cjs');

const root = process.env.WF_CORRIDOR_RULE_ROOT;
const value = root ? shopWitness(createRequire(join(root, 'rogue-shop-v3h.js'))) : null;
const check = (name, run) => test(name, {skip: !value && 'pin WF_CORRIDOR_RULE_ROOT'}, () => run(value));

check('global price fallback and per-item and service override precedence', ({precedence}) => {
  assert.deepEqual(precedence, {fallback: 100, override: 83, blocked: null,
    disabledService: 'SERVICE_DISABLED_BY_POLICY', heal: 45});
});
check('duplicate relic prices use frozen 25% markup and round up', ({duplicates}) => {
  assert.deepEqual(duplicates, [150, 188, 225]);
});
check('SP22 coupon compounds with half-price; display refresh reads frozen rule', ({discounts}) => {
  assert.equal(discounts.couponUse, null);
  assert.equal(discounts.coupon, '0.3');
  assert.equal(discounts.halfAndCoupon, 79);
  assert.deepEqual(discounts.refreshDisplay, [30, 42]);
});
check('one purchase charges exactly the quote and consumes one slot', ({result}) => {
  assert.equal(result.purchase, null);
  assert.equal(result.sold, true);
  assert.equal(result.initial.gold - result.gold, result.initial.price);
  assert.equal(result.spent - result.initial.spent, result.initial.price);
  assert.equal(result.owned, result.initial.owned + 1);
});
check('old revision and retry at current revision leave the transaction singular', ({result}) => {
  assert.equal(result.stale, 'STALE_REVISION');
  assert.equal(result.repeated, 'SOLD_OUT');
  assert.equal(result.initial.gold - result.gold, result.initial.price);
});
check('selling stays disabled throughout the run', ({sale}) => {
  assert.equal(sale, 'SALE_DISABLED');
});
check('campfire excludes cleansing; shop removes the curse and charges its quote', ({camp, cleanse}) => {
  assert.ok(!camp.options.includes('cleanse'));
  assert.equal(camp.error, 'SR006_CLEANSE_SHOP_ONLY');
  assert.equal(cleanse.error, null);
  assert.equal(cleanse.before - cleanse.after, cleanse.price);
  assert.equal(cleanse.removed, true);
});
check('SP23 is map-only, reveals the current act and cannot be consumed twice', ({reveal}) => {
  assert.deepEqual(reveal, {locked: 'SR006_SUPPLY_BATTLE_LOCKED', used: null,
    retry: 'SR006_MAP_SUPPLY_REQUIRED', acts: [2], stillOwned: false});
});
