import assert from "node:assert/strict";
import { readFile, mkdir } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/views/boss/stageAuthoring.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
});
const { moveWave, stageRequest, stageLocation } = await import(
  "data:text/javascript;base64," + Buffer.from(outputText).toString("base64")
);

test("wave reorder retains stable input IDs and leaves the original list untouched", () => {
  const original = ["0", "1", "2"];
  assert.deepEqual(moveWave(original, 1, -1), ["1", "0", "2"]);
  assert.deepEqual(moveWave(original, 1, 1), ["0", "2", "1"]);
  assert.equal(moveWave(original, 0, -1), original);
  assert.equal(moveWave(original, 2, 1), original);
  assert.deepEqual(original, ["0", "1", "2"]);
});

test("stage operations bind the displayed server revision", () => {
  assert.deepEqual(stageRequest({ changeset: { revision: 8 } }, "stage_encounter", { waveOrder: ["1", "0"] }),
    { operation: "stage_encounter", expectedRevision: 8, spec: { waveOrder: ["1", "0"] } });
});

for (const [rule, logical, key, tab] of [
  ["boss.stage-encounter", "master/battle/zone.orderedmap", ["slots", 2], "encounter"],
  ["boss.stage-objects", "battle/terrain/studio/stage_fixture.amf3.deflate", ["references", 0], "terrain"],
  ["boss.stage-phases", "master/general_boss/state.orderedmap", ["1", "missing"], "behavior"],
  ["boss.stage-rewards", "master/quest/advent/advent_event_quest.orderedmap", ["900", "6"], "rewards"],
]) {
  test("route invalid " + tab + " references into their editor", () => {
    assert.deepEqual(stageLocation(rule, logical, key), { tab, key: key.join("/") });
  });
}

const studioUrl = process.env.WF_STAGE_S09_URL;

test("browser exercises both stage entries and legacy links against the fixture Studio", {
  skip: !studioUrl && "set WF_STAGE_S09_URL to a running fixture Studio",
  timeout: 120000,
}, async () => {
  const { chromium } = await import("playwright");
  const browser = await chromium.launch({ channel: "chrome" });
  const page = await browser.newPage({ viewport: { width: 1600, height: 1050 } });
  page.setDefaultTimeout(15000);
  const shots = process.env.WF_STAGE_S09_SHOTS;
  if (shots) await mkdir(shots, { recursive: true });
  const shot = (name) => shots && page.screenshot({ fullPage: false, path: path.join(shots, "stage-S09-" + name + "-r2.png") });
  const tab = (name) => page.getByRole("tab", { name, exact: true }).click();
  const fill = (label, value) => page.getByLabel(label, { exact: true }).fill(value);
  const write = async () => {
    const result = page.waitForResponse((response) => response.request().method() === "POST" &&
      response.url().includes("/api/boss/drafts/") && !response.url().includes("?preview"));
    await page.getByRole("button", { name: "写入草稿", exact: true }).click();
    const response = await result;
    assert.equal(response.status(), 200, await response.text());
    const body = await response.json();
    await page.getByText("修订 " + body.changeset.revision, { exact: false }).first().waitFor();
    return body;
  };
  const save = async () => {
    await page.getByRole("link", { name: /本次修改/ }).first().click();
    const result = page.waitForResponse((response) => response.url().endsWith("/save"));
    await page.getByRole("button", { name: /^保存/ }).first().click();
    const response = await result;
    assert.equal(response.status(), 200, await response.text());
    await page.getByRole("button", { name: "关闭", exact: true }).click();
  };
  const rejectAndLocate = async (target) => {
    await page.getByRole("button", { name: "定位引用", exact: true }).first().click();
    await page.waitForFunction((name) =>
      document.activeElement?.closest("[data-stage-anchor]")?.getAttribute("data-stage-anchor") === name, target);
  };
  const seed = async () => {
    await fill("来源 field_data", "one");
    await fill("等级", "20");
    await page.getByLabel("推荐属性", { exact: true }).selectOption("2");
    return write();
  };
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));

  try {
    await page.goto(studioUrl + "/#/content/boss");
    await page.getByRole("link", { name: /新建副本/ }).click();
    await page.getByRole("heading", { name: "新建副本", exact: true }).waitFor();
    await shot("new");
    await page.getByRole("button", { name: "创建空白草稿" }).click();
    await page.waitForURL(/q\/stage%3A[0-9]+\/encounter/);
    await fill("来源 field_data", "unknown_field");
    await fill("等级", "20");
    await rejectAndLocate("encounter");
    const seeded = await seed();
    const practice = seeded.questId;
    await fill("追加来源 field_data", "two");
    await write();
    await fill("追加来源 field_data", "two");
    await fill("追加来源波号", "1");
    const appended = await write();
    assert.equal(appended.checks.findLast((check) => check.rule === "boss.stage-encounter").waves.length, 3);
    await page.getByRole("button", { name: "上移波次 2", exact: true }).click();
    await write();
    await page.getByRole("button", { name: "删除波次 1", exact: true }).click();
    await page.getByRole("button", { name: "取消", exact: true }).click();
    await page.getByRole("button", { name: "删除波次 1", exact: true }).click();
    await page.getByRole("button", { name: "确认删除", exact: true }).click();
    const deleted = await write();
    assert.deepEqual(deleted.checks.findLast((check) => check.rule === "boss.stage-encounter").waves, ["0", "1"]);
    const waves = page.locator('ul[data-stage-key="waveOrder"]');
    const waveText = await waves.innerText();
    assert.match(waveText, /单人 · 首领 ·\s*原生/);
    assert.match(waveText, /协力 · 首领 ·\s*原生/);
    assert.match(waveText, /单人／协力 · 杂兵 ·\s*原生/);
    assert.doesNotMatch(waveText, /\b(single|multi|coop|original|minion)\b/);
    assert.equal(await waves.evaluate((list) => getComputedStyle(list).listStyleType), "none");
    await page.evaluate(() => scrollTo(0, 0));
    await shot("waves");
    await tab("地形");
    await page.locator("canvas").waitFor();
    await page.getByLabel("操作", { exact: true }).selectOption("delete");
    await page.getByLabel("站位名称", { exact: true }).selectOption("boss");
    await rejectAndLocate("terrain");
    await page.getByRole("button", { name: "放弃改动" }).click();
    await fill("站位名称", "fixture_s09");
    await fill("x", "42");
    await fill("y", "80");
    await fill("width", "10");
    await fill("height", "10");
    await write();
    await page.setViewportSize({ width: 1040, height: 950 });
    await page.getByRole("button", { name: "试战", exact: true }).click();
    await page.getByRole("complementary", { name: "试战栏" }).waitFor();
    assert.equal(await page.getByRole("button", { name: "预演", exact: true }).count(), 0);
    await page.keyboard.press("Escape");
    if (await page.getByRole("complementary", { name: "试战栏" }).isVisible()) {
      await page.getByRole("button", { name: "关闭", exact: true }).click();
    }
    const topbar = page.locator(".topbar");
    await page.evaluate(() => scrollTo(0, 0));
    assert.equal((await topbar.boundingBox()).y, 0);
    await page.evaluate(() => scrollTo(0, 400));
    await page.waitForFunction(() => window.scrollY > 100);
    assert.equal((await topbar.boundingBox()).y, 0);
    assert.equal(await topbar.evaluate((bar) => bar.contains(document.elementFromPoint(10, 10))), true);
    await page.locator('[data-stage-anchor="terrain"] button').last().scrollIntoViewIfNeeded();
    assert.equal(await page.locator('[data-stage-anchor="terrain"] button').last().evaluate((button) => {
      const rect = button.getBoundingClientRect();
      return button.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
    }), true);
    await page.evaluate(() => scrollTo(0, 0));
    await shot("terrain");
    await tab("行为");
    await fill("原生 Boss 来源", "missing_boss");
    await rejectAndLocate("behavior");
    await tab("入口");
    await fill("练习目录 ID", "92");
    await fill("来源练习 quest ID", "1");
    await fill("名称", "S09 练习");
    const practiceAttached = await write();
    assert.equal(practiceAttached.checks.findLast((check) => check.rule === "boss.stage-practice").category, 15);
    await save();
    await page.goto(studioUrl + "/#/content/boss");
    const savedDraft = page.getByRole("link", { name: new RegExp(practice) });
    await savedDraft.click();
    await tab("入口");
    await page.getByText("practice:" + practice.split(":")[1], { exact: true }).last().waitFor();

    await page.goto(studioUrl + "/#/content/boss/q/stage%3A900006/encounter");
    await seed();
    await tab("入口");
    await page.getByLabel("入口类型").selectOption("advent");
    await fill("活动 ID", "900");
    await fill("来源难度键", "1");
    await fill("名称（可选）", "S09 Advent");
    const activity = await write();
    assert.equal(activity.checks.findLast((check) => check.rule === "boss.stage-activity").category, 7);
    await tab("奖励");
    await fill("首通奖励组（- 清除）", "99999");
    await page.getByLabel("编辑私有计分组和稀有池").check();
    await rejectAndLocate("rewards");
    await fill("首通奖励组（- 清除）", "");
    await fill("段位经验", "9");
    await page.getByLabel("编辑私有计分组和稀有池").check();
    await write();
    await save();
    await page.goto(studioUrl + "/#/content/boss");
    await page.getByRole("link", { name: /stage:900006/ }).click();
    await tab("入口");
    await page.getByText("advent_event:900/6", { exact: true }).last().waitFor();

    await page.goto(studioUrl + "/#/content/boss/new/hard_multi%3A1006%2F1");
    await page.getByRole("heading", { name: "新建共同决战", exact: true }).waitFor();
    await page.goto(studioUrl + "/#/content/boss/q/hard_multi%3A1006%2F1");
    await page.getByRole("tab", { name: "总览", exact: true }).waitFor();
    await page.getByLabel("阶段结构图").waitFor();
    assert.equal(await page.getByRole("button", { name: "写入草稿", exact: true }).count(), 0);
    await page.goto(studioUrl + "/#/content/boss/q/boss_battle%3A1%2F99%2F1");
    const hidden = page.getByRole("row").filter({ hasText: "1099031" }).getByRole("link");
    await hidden.waitFor();
    assert.equal(await page.getByRole("button", { name: "写入草稿", exact: true }).count(), 0);
    await hidden.click();
    await page.waitForURL(/99%2F31/);
    await page.getByLabel("阶段结构图").waitFor();
    assert.deepEqual(problems, []);
  } catch (error) {
    const visible = (await page.locator("body").innerText()).slice(0, 1600);
    throw new Error(page.url() + "\n" + visible, { cause: error });
  } finally {
    await browser.close();
  }
});
