/* Exercise the pinned engine's event reducer with a projected Studio fixture. */
function eventWitness(load, draft) {
  const { event, story } = draft;
  const { createEngine } = load('./rogue-events-v3h');
  const source = load('./content-v3h/rogue-content-v3h.json');
  const storySource = load('./content-v3h/stories.zh-en.json');
  const { loadCatalog } = load('./rogue-content-v3h');
  const catalogKey = 'content-v3h/rogue-content-v3h.json', storyKey = 'content-v3h/stories.zh-en.json';
  const inputs = new Map([
    [catalogKey, { ...source, events: [...source.events, event] }],
    [storyKey, { ...storySource, [event.story_key]: story }],
  ]);
  let loaderError = null;
  try {
    loadCatalog({ parsed: inputs, read: (key) => inputs.get(key), content_version: 'event-fixture' });
  } catch (error) {
    loaderError = error.message;
  }

  const registry = load('./rogue-registry-v3h');
  const other = { ...event, event_id: 'fixture-other', story_key: '', weight: 1 };
  const env = { cfg: { map: { act_floors: 10 } }, data: {},
    v3h: { ...source, events: [other, event], stories: { [event.story_key]: story }, relicById: {} } };
  const options = Object.fromEntries(event.options.map((option) => [option.label_en, option.option_id]));
  const runOf = (gold, seed = 606) => ({ run_id: 'c06', revision: 1, seed, floor: 1, gold, lives: 2, max_lives: 3,
    relics: [], weapons: [], souls: [], roster: [], stats: {},
    v3h: { flags: { event_registry_v2: true, [event.feature_flag]: true }, events_seen: [],
      capability_snapshot: { server: event.requires_capabilities?.server ?? [],
        client: event.requires_capabilities?.client ?? ['event_template_v2'] },
      tokens: [], statuses: [], event_receipts: {}, event_offers: {} } });
  const node = { kind: 'event', node_id: 1, act: 1, floor: 1 };
  const engine = createEngine({ enhanceWeapon: () => { throw new Error('unexpected target execution'); } });
  const poor = runOf(0);
  const poorOffer = engine.offer(env, poor, node, event);
  const rejected = engine.choose(env, poor, poorOffer, { option_id: options.Claim });
  const empty = engine.choose(env, poor, poorOffer, { option_id: options.Upgrade, equipment_id: 99 });
  const left = engine.choose(env, poor, poorOffer, { option_id: options.Leave });
  const single = { ...env, v3h: { ...env.v3h, events: [event] } };
  const declined = engine.pick(single, runOf(0), node);
  const eventCondition = engine.pick(single, { ...runOf(5), lives: 3 }, node)?.event_id;
  const rich = runOf(5);
  const offer = engine.offer(env, rich, node, event);
  const view = engine.view(env, rich, offer);
  const invalid = engine.choose(env, rich, offer, { option_id: options.Claim, equipment_id: 99 });
  const claimed = engine.choose(env, rich, offer, { option_id: options.Claim });
  const repeated = engine.choose(env, rich, offer, { option_id: options.Claim });
  const draw = (weight) => {
    const weighted = { ...env, v3h: { ...env.v3h, events: [other, { ...event, weight }] } };
    return Array.from({ length: 32 }, (_, seed) => engine.pick(weighted, runOf(5, seed), node)?.event_id);
  };
  return { loaderError, normalized: event.options.flatMap((o) => o.effects).map((fx) => registry.createRegistry(source).normalize(fx)),
    view, rejected: rejected.error, empty: empty.error, invalid: invalid.error, declined: declined?.event_id, eventCondition,
    left: left.receipt, poorGold: poor.gold, claimed: claimed.receipt, repeated, gold: rich.gold,
    drawBefore: draw(1), drawAfter: draw(event.weight) };
}
if (typeof module !== 'undefined') module.exports = { eventWitness };
