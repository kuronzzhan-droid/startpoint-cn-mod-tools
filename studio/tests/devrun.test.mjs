import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

async function loadTs(relativePath, replacements = [], compilerOptions = {}) {
  let source = await readFile(new URL(relativePath, import.meta.url), "utf8");
  for (const [pattern, replacement] of replacements) {
    source = source.replace(pattern, replacement);
  }
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext, ...compilerOptions },
  });
  return import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));
}

const devrunApi = await loadTs("../src/devrunApi.ts", [
  [/import \{ get \} from "\.\/requests";/, "const get = async (url) => (await fetch(url)).json();"],
]);

test("DevRun normalizes the page revision and shares the same quest, party and options with Player", () => {
  assert.equal(devrunApi.draftRequestRevision("3-2026-12-08T10:30:00"), 3);
  assert.equal(devrunApi.draftRequestRevision("base"), undefined);
  const quest = { quest_category: 15, quest_id: 1 };
  const party = { characters: [{ id: 199053, mana_node_ids: [398106213] }] };
  const settings = { auto: false, time_limit_sec: 45 };
  const simulation = devrunApi.devBattleSpec(quest, party, settings);
  const { seed, ...player } = devrunApi.devBattleSpec(quest, party, settings, { seed: "fixed" });
  assert.equal(seed, "fixed");
  assert.deepEqual(player, simulation);
  assert.deepEqual(simulation, { ...quest, party, ...settings, skill_demo: false });
});

const stageApi = await loadTs("../src/bossApi.ts", [
  [/import \{[\s\S]*?\} from "\.\/api";/, "const deliveryApi = () => ({});"],
]);

test("stage trial uses the compiled entry from the displayed revision", () => {
  for (const [category, questId, selector, kind] of [
    [7, 900006, "advent_event:900/6", "advent_event"],
    [15, 1200000, "practice:1200000", "practice"],
  ]) {
    const readback = stageApi.stageEntryQuest({ category, questId: String(questId), selector, name: "New stage" });
    assert.deepEqual(readback, { quest_category: category, quest_id: questId, selector, kind, name: "New stage" });
    const report = { revision: 5, draftHash: "a".repeat(64), entry: { category, questId, selector, kind } };
    assert.deepEqual(devrunApi.boundStageQuest(report, 5, readback), readback);
    assert.equal(devrunApi.boundStageQuest(report, 6, readback), null);
    assert.equal(devrunApi.boundStageQuest(report, 5, { ...readback, quest_id: 1 }), null);
    assert.equal(devrunApi.boundStageQuest(report, 5, { ...readback, selector: "stage:" + questId }), null);
    assert.equal(devrunApi.boundStageQuest({ ...report, draftHash: undefined }, 5, readback), null);
  }
});

test("unmounted, invalid and shared entries cannot become a stage trial target", () => {
  for (const questId of ["0", "-1", "1x", "2147483648"]) {
    assert.equal(stageApi.stageEntryQuest({ category: 15, questId, selector: "practice:" + questId }), undefined);
  }
  assert.equal(stageApi.stageEntryQuest(null), undefined);
  const expected = stageApi.stageEntryQuest({ category: 26, questId: "1006001", selector: "hard_multi:1006/1" });
  assert.equal(devrunApi.boundStageQuest({
    revision: 2, draftHash: "a".repeat(64), entry: { category: 26, questId: 1006001, selector: expected.selector },
  }, 2, expected), null);
});

const battleView = await loadTs("../src/views/devrun/BattleCard.tsx", [
  [/import \{ useEffect, useRef, useState \} from "preact\/hooks";/, `
    let snapshot = null;
    export const setSnapshot = (value) => { snapshot = value; };
    const useEffect = () => {};
    const useRef = (current) => ({ current });
    const useState = (value) => [value === null ? snapshot : value, () => {}];
    const h = (tag, attrs, ...children) => ({ tag, attrs, children });`],
  [/import \{[\s\S]*?\} from "\.\.\/\.\.\/devrunApi";/, 'const questUnavailable = (quest) => quest.quest_category === 26 ? "共同决战" : null; const battleIsActive = (job) => ["queued", "starting", "running"].includes(job.status);'],
], { jsx: ts.JsxEmit.React, jsxFactory: "h" });

const battleProps = {
  kind: "boss", subjectId: "practice:1", candidate: {}, issueCount: 0,
  selectedQuest: { quest_id: 1, quest_category: 15, name: "练习木桩" },
  party: {}, partyLabel: "测试队伍",
};

function viewText(node) {
  if (typeof node === "string") return node;
  return node?.children?.map(viewText).join(" ") ?? "";
}

test("BattleCard renders the shared gate queue label and uses no fabricated slot count", () => {
  const status = { player: { available: true } };
  battleView.setSnapshot({ status: "queued", stageLabel: "Unity/Player 已占 1/1，等待中" });
  assert.match(viewText(battleView.BattleCard({ ...battleProps, status })), /已占 1\/1/);
  battleView.setSnapshot({ status: "queued", stageLabel: "等待 Unity 统一闸放行" });
  const waiting = viewText(battleView.BattleCard({ ...battleProps, status }));
  assert.match(waiting, /等待 Unity 统一闸放行/);
  assert.doesNotMatch(waiting, /2\/2/);
});

test("BattleCard shows the shared entrypoint's error and configuration key", () => {
  battleView.setSnapshot(null);
  const status = { player: { available: false, path: "WFPort.exe", error: "未找到项目的 Unity 统一启动入口",
    configKey: "devrun.unity_gate", hint: "需要包含开发通道的 PC 客户端" } };
  const text = viewText(battleView.BattleCard({ ...battleProps, status }));
  assert.match(text, /未找到项目的 Unity 统一启动入口/);
  assert.match(text, /devrun\.unity_gate/);
  assert.doesNotMatch(text, /WFPort\.exe/);
});

test("parseIssueRowKey handles bracket row index, skill slash tier, and plain keys", () => {
  assert.deepEqual(devrunApi.parseIssueRowKey("1110031[0]"), { key: "1110031", rowIndex: 0, level: null });
  assert.deepEqual(devrunApi.parseIssueRowKey("111003/2"), { key: "111003", rowIndex: 0, level: "2" });
  assert.deepEqual(devrunApi.parseIssueRowKey("111003"), { key: "111003", rowIndex: null, level: null });
});

test("formatDelta respects lowerIsBetter for clearTime and deathCount", () => {
  const faster = devrunApi.formatDelta(-2500, { kind: "ms", lowerIsBetter: true });
  assert.deepEqual(faster, { text: "-2.5s", tone: "good" });

  const slower = devrunApi.formatDelta(1500, { kind: "ms", lowerIsBetter: true });
  assert.deepEqual(slower, { text: "+1.5s", tone: "bad" });

  const moreDmg = devrunApi.formatDelta(350000, { kind: "damage" });
  assert.equal(moreDmg.tone, "good");
  assert.match(moreDmg.text, /^\+350\.0k$/);

  const zero = devrunApi.formatDelta(0, { kind: "count", lowerIsBetter: true });
  assert.deepEqual(zero, { text: "±0", tone: "neutral" });
});

test("damage delta uses the current metric's unit and the baseline percentage", () => {
  assert.deepEqual(devrunApi.formatDelta(777, { kind: "damage", current: 5770777, baseline: 5770000 }),
    { text: "+0.0008M (+0.01%)", tone: "good" });
  assert.deepEqual(devrunApi.formatDelta(-1234, { kind: "damage", current: 48766, baseline: 50000 }),
    { text: "-1.2k (-2.47%)", tone: "bad" });
  assert.equal(devrunApi.formatDelta(-10, { kind: "ms", lowerIsBetter: true }).text, "±0.0s");
});

test("aggregateBreakdown and aggregateByCharacter compute shares and sorted character deltas", () => {
  const runs = [
    {
      damageBreakdown: { normalAttack: 100, skill: 500, powerFlip: 200, ability: 100, multiball: 100 },
      byCharacter: [
        { slot: 0, characterId: 111003, totalDamage: 600 },
        { slot: 1, characterId: 111001, totalDamage: 400 },
      ],
    },
    {
      damageBreakdown: { normalAttack: 300, skill: 500, powerFlip: 0, ability: 100, multiball: 100 },
      byCharacter: [
        { slot: 0, characterId: 111003, totalDamage: 800 },
        { slot: 1, characterId: 111001, totalDamage: 200 },
      ],
    },
  ];
  const baseRuns = [
    {
      byCharacter: [
        { slot: 0, characterId: 111003, totalDamage: 500 },
        { slot: 1, characterId: 111001, totalDamage: 300 },
      ],
    },
  ];

  const bd = devrunApi.aggregateBreakdown(runs);
  assert.equal(bd.total, 1000);
  const skillSeg = bd.segments.find((s) => s.key === "skill");
  assert.equal(skillSeg.value, 500);
  assert.equal(skillSeg.pct, 50);

  const rows = devrunApi.aggregateByCharacter(runs, baseRuns);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].characterId, 111003);
  assert.equal(rows[0].meanDamage, 700);
  assert.equal(Math.round(rows[0].deltaPct), 40);
  assert.equal(rows[1].characterId, 111001);
  assert.equal(rows[1].deltaPct, 0);
});

test("bossQuestOption preserves distinct practice, boss, Advent and shared battle identities", () => {
  assert.deepEqual(devrunApi.bossQuestOption({ id: "1", name: "木桩", kind: "practice" }), {
    quest_category: 15, quest_id: 1, name: "木桩", kind: "practice", selector: undefined,
  });
  assert.equal(devrunApi.bossQuestOption({ id: "2001001", name: "领主", kind: "boss_battle" }).quest_category, 2);
  const shared = devrunApi.bossQuestOption({ id: "3001001", name: "共斗", kind: "hard_multi" });
  assert.equal(shared.quest_category, 26);
  assert.match(devrunApi.questUnavailable(shared), /共同决战/);
  assert.equal(devrunApi.bossQuestOption({ id: "3001001", name: "活动", kind: "advent" }).quest_category, 7);
  for (const id of ["", "42.5", "2e3", "-1", "2147483648", "bad"]) {
    assert.equal(devrunApi.bossQuestOption({ id, name: "错误", kind: "practice" }).quest_id, 0);
  }
});

test("selected baseline labels distinguish absent, invalid, and chosen reference", () => {
  const quest = { questCategory: 15, questId: 200001 };
  assert.equal(devrunApi.baselineLabel({ kind: "absent", ...quest }), "基底缺少关卡 15/200001，显示候选指标");
  assert.equal(devrunApi.baselineLabel({ kind: "invalid", ...quest }), "基底对照失败 15/200001");
  assert.equal(devrunApi.baselineLabel({ kind: "reference", ...quest }), "参考关 15/200001");
  assert.equal(devrunApi.baselineLabel({ kind: "same", ...quest }), "基底同关 15/200001");
  assert.equal(devrunApi.baselineLabel({ kind: "disabled", ...quest }), undefined);
});

test("draftRequestRevision binds persisted Studio revision keys", () => {
  assert.equal(devrunApi.draftRequestRevision("42-2026-12-08"), 42);
  assert.equal(devrunApi.draftRequestRevision("0"), 0);
  assert.equal(devrunApi.draftRequestRevision("base"), undefined);
  assert.equal(devrunApi.draftRequestRevision("9007199254740992"), undefined);
});

test("DevRun POST clients send the same revision and candidate hash", async (t) => {
  const ref = { kind: "boss", id: "practice:200001", revision: 5, draftHash: "b".repeat(64) };
  const spec = { quest_category: 15, quest_id: 200001, party: { characters: [{ id: 111003 }] } };
  const baselineQuest = { quest_category: 7, quest_id: 600001 };
  const calls = [];
  t.mock.method(globalThis, "fetch", (url, init) => {
    calls.push([url, JSON.parse(init.body)]);
    return Promise.resolve(Response.json({ ok: true }));
  });
  const api = devrunApi.devrunApi;
  await api.validate(ref);
  await api.simulate({ ...ref, spec, seeds: 3, baselineQuest });
  const requestId = "job-aabbccdd";
  await api.battle({ ...ref, spec, requestId });
  await api.exportDraft(ref);
  assert.deepEqual(calls, [
    ["/api/devrun/validate", ref],
    ["/api/devrun/simulate", { ...ref, spec, seeds: 3, baselineQuest }],
    ["/api/devrun/battle", { ...ref, spec, requestId }],
    ["/api/devrun/export", ref],
  ]);
});

test("battle polling publishes once per completed request and ignores a late GET after abort", async () => {
  const controller = new AbortController();
  const published = [];
  let pending = 0;
  let maxPending = 0;
  let release;
  const read = (_id, signal) => {
    assert.equal(signal, controller.signal);
    pending++;
    maxPending = Math.max(pending, maxPending);
    return new Promise((resolve) => { release = (job) => { pending--; resolve(job); }; });
  };
  const task = devrunApi.followBattle({ id: "job-a", status: "queued" }, controller.signal,
    (job) => published.push(job.status), read, async () => {});
  await Promise.resolve();
  assert.deepEqual(published, ["queued"]);
  release({ id: "job-a", status: "running" });
  await new Promise(setImmediate);
  controller.abort();
  release({ id: "job-a", status: "completed" });
  await task;
  assert.equal(maxPending, 1);
  assert.deepEqual(published, ["queued", "running"]);

  const closed = new AbortController();
  closed.abort();
  await devrunApi.followBattle({ id: "job-late-post", status: "queued" }, closed.signal,
    () => assert.fail("late POST must not publish"), () => assert.fail("late POST must not poll"));
});

test("BattleCard latches submission synchronously and uses one cancellable ID", async () => {
  const source = await readFile(new URL("../src/views/devrun/BattleCard.tsx", import.meta.url), "utf8");
  assert.match(source, /if .*task\.current\) return;/);
  assert.match(source, /task\.current = request;[\s\S]*await devrunApi\.battle/);
  assert.match(source, /requestId: request\.id.*controller\.signal/);
  assert.match(source, /current\.controller\.abort\(\);[\s\S]*devrunApi\.cancel\(current\.id\)/);
  assert.match(source, /addEventListener\("pagehide", pageHidden\)/);
  assert.match(source, /disabled=\{[^}]*submitting/);
});

test("clear-time and delta use cleared samples and surface seed failures in both runs", () => {
  const report = {
    summary: { clearTime: { mean: 200000 }, clearTimeClearedOnly: { mean: 18000 } },
    baseline_summary: { clearTime: { mean: 10000 }, clearTimeClearedOnly: { mean: 22000 } },
    runs: [{ seed: "a", outcome: "exception", exception: "数据错误\nstack" }],
    baseline_runs: [{ seed: "b", outcome: "exception" }],
  };
  assert.deepEqual(devrunApi.clearedTimeMetric(report), { current: 18000, delta: -4000 });
  assert.deepEqual(devrunApi.simulationErrors(report), ["改后种子 a · 数据错误", "改前种子 b · 执行异常"]);
  report.summary.clearTimeClearedOnly = { mean: null };
  assert.deepEqual(devrunApi.clearedTimeMetric(report), { current: null, delta: null });
});

test("overview requests its own category and stage from the server", async (t) => {
  const fetchCall = t.mock.method(globalThis, "fetch", async () => new Response('{"last":null}'));
  await devrunApi.devrunApi.lastSimulate("boss_battle:1/2", { quest_category: 2, quest_id: 1234 });
  const [url] = fetchCall.mock.calls[0].arguments;
  const query = new URL(url, "http://localhost").searchParams;
  assert.deepEqual(Object.fromEntries(query), { kind: "boss", id: "boss_battle:1/2", category: "2", questId: "1234" });
});

test("draft-save validation is owned by each always-mounted detail and shared by both dock placements", async () => {
  for (const file of ["CharacterDetail.tsx", "boss/BossDetail.tsx"]) {
    const source = await readFile(new URL("../src/views/" + file, import.meta.url), "utf8");
    assert.equal(source.match(/const validation = useDevRunValidation\(/g)?.length, 1);
    assert.ok(source.indexOf("const validation = useDevRunValidation(") < source.search(/if \(error(?:\)| &&)/));
    assert.equal(source.match(/validation=\{validation\}/g)?.length, 2);
  }
  const dock = await readFile(new URL("../src/views/devrun/DevRunDock.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(dock, /useDevRunValidation\(/);
});

test("simulate cancels when detached and displays only real progress", async () => {
  const source = await readFile(new URL("../src/views/devrun/SimulateCard.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(source, /seedStep|setInterval/);
  assert.match(source, /addEventListener\("pagehide", pageHidden\)/);
  assert.match(source, /abortRef\.current\?\.abort\(\);[\s\S]*devrunApi\.cancel\(request\)/);
  assert.match(source, /运行中/);
});

test("boss targets round-trip through the existing router and distinguish same-wave slots", async () => {
  const targets = await loadTs("../src/views/boss/devrunTargets.ts");
  const router = await loadTs("../src/router.ts", [
    [/import .* from "preact\/hooks";/, ""],
  ]);
  const boss = { wave: "3", code: "dragon", mode: "multi", slot: 4 };
  const key = targets.enemyTargetKey(boss);
  for (const target of [
    { kind: "enemy", wave: "3", key },
    { kind: "wave", wave: "3", key: undefined },
    { kind: "position", wave: "3", key: "出口/左" },
    { kind: "object", wave: "3", key: "0" },
    { kind: "behavior", wave: "3", key: "dragon" },
  ]) {
    const route = router.parse(router.href({ work: "content", shop: "boss", quest: "boss_battle:1/2",
      tab: "encounter", sub: targets.encodeBossTarget(target) }));
    assert.deepEqual(targets.decodeBossTarget(route.sub), target);
  }
  assert.notEqual(key, targets.enemyTargetKey({ ...boss, slot: 5 }));
  assert.equal(targets.decodeBossTarget("delivery"), undefined);
});

test("quest overview leaves unresolved aggregate HP unknown", async () => {
  const source = await readFile(new URL("../src/views/boss/BossStageOverview.tsx", import.meta.url), "utf8");
  assert.match(source, /formatNumberCompact\(doc\.total_hp\)\s*:\s*"未知"/);
  assert.doesNotMatch(source, /hp_boss|总 HP 系数/);
});
