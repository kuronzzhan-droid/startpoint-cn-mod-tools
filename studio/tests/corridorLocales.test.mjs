import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import test from "node:test";

test("Node reads projected story options by stable key with both languages", () => {
  const script = `
import json
import sys
from wf.studio.corridor.locales_projection import project
data = json.load(sys.stdin.buffer)
result = project({}, stories=data["stories"], story_order=data["order"])
assert not result.issues, result.issues
sys.stdout.buffer.write(result.stories)
`;
  const key = "rogue.event.e999.story";
  const buy = {
    key: "rogue.option.e999.buy",
    label: { zh: "购买", en: "Buy" },
    result: { zh: "支付 {gold} 金币", en: "Pay {gold} gold" },
  };
  const leave = {
    key: "rogue.option.e999.leave",
    label: { zh: "离开", en: "Leave" },
    result: { zh: "", en: "" },
  };
  const stories = { [key]: {
    title: { zh: "小店", en: "Stall" },
    body: { zh: "店主在等你。", en: "The shopkeeper waits." },
    options: [buy, leave],
  } };
  const output = execFileSync(process.env.PYTHON || "python", ["-B", "-c", script], {
    cwd: new URL("../../", import.meta.url),
    input: JSON.stringify({ stories, order: { [key]: [leave.key, buy.key] } }),
    windowsHide: true,
  });
  const projected = JSON.parse(output.toString("utf8"))[key];
  assert.deepEqual(projected.options, [leave, buy]);
  assert.deepEqual(projected.options.find(option => option.key === buy.key).result, buy.result);
});
