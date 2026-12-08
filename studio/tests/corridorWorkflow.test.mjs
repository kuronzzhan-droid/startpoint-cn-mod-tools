import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const el = (type, props) => ({ type, props });
const component = name => ({ [name]: () => null })[name];
const empty = () => {};
const modules = new Map();
function load(file, stubs = {}, states = []) {
  if (!modules.has(file)) {
    const source = readFileSync(new URL("../src/" + file, import.meta.url), "utf8");
    const result = ts.transpileModule(source, { compilerOptions: {
      module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, jsxImportSource: "preact",
      target: ts.ScriptTarget.ES2022,
    } });
    modules.set(file, new vm.Script(result.outputText, { filename: file }));
  }
  const exports = {};
  const defaults = {
    "preact/jsx-runtime": { jsx: el, jsxs: el, Fragment: "fragment" },
    "preact/hooks": {
      useState: initial => [(states.length ? states.shift() : initial), empty],
      useRef: current => ({ current }),
      useEffect: empty,
      useCallback: fn => fn,
    },
  };
  const fallback = name => new Proxy({}, { get: (_, key) => component(String(key || name)) });
  modules.get(file).runInNewContext({
    exports, require: name => stubs[name] ?? defaults[name] ?? fallback(name),
    AbortController, performance, clearTimeout, setTimeout,
  });
  return exports;
}

function find(root, predicate) {
  if (Array.isArray(root)) return root.flatMap(node => find(node, predicate));
  if (!root || typeof root !== "object") return [];
  return [...(predicate(root) ? [root] : []), ...find(root.props?.children, predicate)];
}

const route = "views/corridor/";
const workflow = load(route + "workflow.ts");
const draft = { workspace: { revision: 7, source: { rule_target: {} }, locks_ok: true }, configured: true };
const registry = {};
const fixture = (type, id, pointer) => ({
  entity_type: type, entity_id: id, pointer, code: "B-005", message: "缺少英文", severity: "block",
});
const sampleReport = findings => ({ revision: 7, input_digest: "fixture-digest", blockers: findings.length, findings });
const moduleParts = node => node.type?.name;

test("遗物页定位补给条目并保留校验的 JSON Pointer", () => {
  const finding = fixture("sr006_supply", "sp/23", "/data/effective_inputs/sr006/supplies/23");
  const checked = workflow.validationCardReport(sampleReport([finding]), 12);
  assert.equal(checked.issues[0].column, finding.pointer);
  const href = workflow.findingLink(checked.findings[0]);
  const { parse } = load("router.ts");
  const selected = parse(href);
  assert.equal(selected.id, "sp/23");
  const { Corridor } = load(route + "Corridor.tsx", {
    "./workflow": workflow,
    "../devrun/DevRunDock": { useIsNarrowDock: () => false },
  }, [false, null, draft, registry]);
  const screen = Corridor(selected);
  assert.equal(find(screen, node => moduleParts(node) === "RelicsPage")[0].props.id, "sp/23");
  assert.equal(find(screen, node => moduleParts(node) === "CorridorDock")[0].props.revision, 7);
});

test("事件页卡 D 先校验当前修订，再用本次摘要导出并展示诊断", async () => {
  const calls = [];
  const finding = fixture("event", "EV-7", "/data/events/0/options");
  const { corridorWorkflow } = load("corridorApi.ts", { "./api": {
    post: async (url, body) => {
      calls.push([url, JSON.parse(JSON.stringify(body))]);
      if (url.endsWith("/validate")) return sampleReport([finding]);
      return { status: "blocked", files: [], counts: {}, blockers: [finding], exportId: "fixture" };
    },
  } });
  const { CorridorDock } = load(route + "CorridorDock.tsx", {
    "../../corridorApi": { corridorWorkflow }, "./workflow": workflow,
  });
  const screen = CorridorDock({ revision: 7, ticket: null, drawer: false, onLocate: empty });
  const exportProps = find(screen, node => moduleParts(node) === "ExportCard")[0].props;
  const { ExportCard } = load("views/devrun/ExportCard.tsx");
  const card = ExportCard(exportProps);
  await find(card, node => node.type === "button")[0].props.onClick();
  assert.deepEqual(calls, [
    ["/api/corridor/devrun/validate", { revision: 7 }],
    ["/api/corridor/devrun/export", { revision: 7, inputDigest: "fixture-digest" }],
  ]);
  assert.equal(workflow.findingLink(finding), "#/corridor/events/EV-7");
  const story = fixture("event_story", "EV-7", "/data/effective_inputs/story_extension/keys");
  const { parse } = load("router.ts");
  assert.equal(parse(workflow.findingLink(story)).id, "story:event_extension/EV-7");
  const result = await exportProps.exportValidated(
    workflow.validationCardReport(sampleReport([finding]), 0), new AbortController().signal);
  const rendered = load("views/devrun/ExportCard.tsx", {}, [result]).ExportCard(exportProps);
  assert.ok(find(rendered, node => node.props.role === "status").length);
  assert.ok(find(rendered, node => node.type === "button" && node.props.children === "打开输出目录").length);
});

test("跑局页窄屏抽屉读取当前节点，C11 能力不足时试战按钮置灰", () => {
  const selection = { jobId: "run-1", seed: 5, ticketSha256: "a".repeat(64), revision: 7, nodeId: 12 };
  const { Corridor } = load(route + "Corridor.tsx", {
    "./workflow": workflow, "../devrun/DevRunDock": { useIsNarrowDock: () => true },
  }, [true, selection, draft, registry]);
  const screen = Corridor({ page: "run" });
  assert.equal(find(screen, node => node.type === "button" && node.props.children === "试战").length, 1);
  assert.equal(find(screen, node => moduleParts(node) === "RunPanel").length, 1);
  const [drawer] = find(screen, node => moduleParts(node) === "Drawer");
  const [dock] = find(drawer, node => moduleParts(node) === "CorridorDock");
  assert.equal(dock.props.drawer, true);
  assert.equal(dock.props.ticket, selection);
  assert.equal(find(screen, node => node.type === "nav").at(0).props.children.length, 8);

  const state = [undefined, null, null, { available: false, reason: "等待 C11 票据能力" }];
  const { CorridorDock } = load(route + "CorridorDock.tsx", { "./workflow": workflow }, state);
  const dockTree = CorridorDock(dock.props);
  const [battle] = find(dockTree, node => moduleParts(node) === "NodeBattle");
  const card = battle.type(battle.props);
  assert.equal(find(card, node => node.props.role === "status")[0].props.children, "等待 C11 票据能力");
  assert.equal(find(card, node => node.type === "button" && node.props.children === "在游戏里试战")[0].props.disabled, true);
});
