import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/views/abilityModel.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { EMPTY_PENDING, buildRequest, pendingCount, setIdentityText, setSkillText, setCustom } =
  await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));

test("text tab sends identity, leader, override and both tier assertions in one request", () => {
  let pending = setIdentityText(EMPTY_PENDING, "0", "旧名", "角色名");
  pending = setIdentityText(pending, "3", "", "称号");
  pending = { ...pending, leaderName: { old: "旧队长名", new: "队长名" } };
  pending = setSkillText(pending, "private_skill", "2", "c1", "攻击敌人", "攻击全体敌人");
  pending = setCustom(pending, "desc_override", "desc_override_private_1", null, "自身攻击力+10%", ["101"]);
  const entries = ["1", "2"].map((level) => ({
    table: "action_skill", key: "private_skill", level, rows: [["星芒", "攻击敌人"]],
  }));
  const request = buildRequest(pending, entries);
  assert.equal(pendingCount(pending), 5);
  assert.deepEqual(request.text, {
    desc_override: { desc_override_private_1: { old: null, new: "自身攻击力+10%" } },
    character_text: {
      "0": { old: "旧名", new: "角色名" },
      "3": { old: "", new: "称号" },
      "10": { old: "旧队长名", new: "队长名" },
    },
  });
  assert.deepEqual(request.operations.map(({ level, cells }) => [level, cells]), [
    ["1", [{ column: "c1", old: "攻击敌人", new: "攻击敌人" }]],
    ["2", [{ column: "c1", old: "攻击敌人", new: "攻击全体敌人" }]],
  ]);
});

test("restoring the original name leaves title and ability changes in the pending request", () => {
  const op = { op: "set_cells", table: "ability", key: "1011" };
  let pending = setIdentityText({ ...EMPTY_PENDING, ops: [op] }, "0", "旧名", "角色名");
  pending = setIdentityText(pending, "3", "", "称号");
  pending = setIdentityText(pending, "0", "旧名", "旧名");
  assert.equal(pendingCount(pending), 2);
  assert.deepEqual(buildRequest(pending, []), {
    operations: [op], text: { character_text: { "3": { old: "", new: "称号" } } },
  });
  assert.deepEqual(EMPTY_PENDING.identityText, {});
});
