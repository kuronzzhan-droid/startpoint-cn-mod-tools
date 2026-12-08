const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { createRequire } = require('node:module');
const { eventWitness } = require('./witness.cjs');

const source = process.env.WF_CORRIDOR_EVENT_SOURCE;
test('event reducer preserves projected identities and issues one receipt', {
  skip: source ? false : 'WF_CORRIDOR_EVENT_SOURCE must point to the read-only rule module directory',
}, () => {
  const load = createRequire(path.resolve(source, 'rogue-events-v3h.js'));
  const fx = (type, value) => ({ type, value, runtime: 'server', scope: 'run', trigger: 'on_choose' });
  const pick = (label_en, effects, requires = {}) => ({
    option_id: 'fixture.' + label_en, label_key: 'text.' + label_en, label_en, effects, requires,
  });
  const options = [pick('Leave', [fx('leave', true)]), pick('Claim', [fx('gain_gold', 17)], { min_gold: 5 }),
    pick('Upgrade', [fx('enhance_weapon', { selection: 'one_run_unupgraded_nontemporary' })])];
  const text = (value) => ({ zh: value, en: value });
  const event = { event_id: 'fixture', story_key: 'fixture.story', weight: 7, rarity: 'common', enabled: true,
    acts: [1], feature_flag: 'events_v2', options };
  const story = { title: text('Title'), body: text('Body'), options: options.map((option) => ({
    key: option.label_key, label: text(option.label_en), result: text('Result ' + option.label_en),
  })) };
  const result = eventWitness(load, { event, story });
  assert.equal(result.invalid.code, 'INVALID_TARGET');
  assert.equal(result.rejected.code, 'OPTION_DISABLED');
  assert.equal(result.empty.code, 'OPTION_DISABLED');
  assert.equal(result.declined, 'traveler_rest');
  assert.equal(result.gold, 22);
  assert.equal(result.poorGold, 0);
  assert.deepEqual(result.view.options.map((option) => option.option_id), options.map((option) => option.option_id));
  assert.deepEqual(result.repeated, { receipt: result.claimed, replay: true });
  assert.equal(result.claimed.story.result.en, 'Result Claim');
  assert.ok(result.drawAfter.filter((id) => id === 'fixture').length > result.drawBefore.filter((id) => id === 'fixture').length);
});
