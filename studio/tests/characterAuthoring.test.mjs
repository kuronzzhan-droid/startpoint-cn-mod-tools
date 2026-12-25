import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

async function load(path) {
  const source = await readFile(new URL(path, import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
  });
  return import("data:text/javascript;base64," + Buffer.from(outputText.replace('"preact/hooks"', JSON.stringify(import.meta.resolve("preact/hooks")))).toString("base64"));
}

const { parse, href } = await load("../src/router.ts");
const { authoringIssue } = await load("../src/views/characterAuthoring/issues.ts");

test("formal creation has its own route and leaves legacy detail, clone and scratch links intact", () => {
  for (const link of [
    "#/content/characters/create", "#/content/characters/create/199053/mana",
    "#/content/characters/124/text", "#/content/characters/new/124",
    "#/scratch/scratch-pixel-fixture/pixel/breakdown",
  ]) assert.equal(href(parse(link)), link);
  assert.equal(parse("#/content/characters/new/124").clone, true);
  assert.equal(parse("#/content/characters/create/199053").create, true);
  assert.equal(parse("#/character/124/voice").tab, "voice");
});

test("formal diagnostics resolve native columns and both nested and absolute mana keys", () => {
  const locate = (table, row_key, column) => authoringIssue({ table, row_key, column }, "199053");
  assert.deepEqual(locate("master/character/character.orderedmap", "199053", "c26"), { step: "base", field: "base.stance" });
  assert.deepEqual(locate("character_status", "199053/42", "c1"), { step: "base", field: "growth.42.atk" });
  assert.deepEqual(locate("mana_board", "199053/1/13", "c5"), { step: "mana", field: "mana.1.13.parent" });
  assert.deepEqual(locate("mana_node", "398106213", "c4"), { step: "mana", field: "mana.1.13.mana_cost" });
  assert.deepEqual(locate("mana_board2_open_condition", "199053", "c1"), { step: "mana", field: "mana.window.1" });
  assert.deepEqual(locate("character_awake_status", "199053", "c0"), { step: "mana", field: "awake.hpPerLargeNode" });
  assert.deepEqual(locate("character_text", "199053", "c3"), { step: "text", field: "text.title" });
  assert.equal(locate("action_skill", "authoring_fixture/2", "c4"), null);
});
