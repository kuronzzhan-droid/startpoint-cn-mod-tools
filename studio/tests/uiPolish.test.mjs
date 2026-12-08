import assert from "node:assert/strict";
import path from "node:path";
import test from "node:test";

const studioUrl = process.env.WF_CHAR_UI_URL;

test("character steps, growth cap, native mana paths and detail layout in Studio", {
  skip: !studioUrl && "set WF_CHAR_UI_URL to the local character fixture",
  timeout: 90000,
}, async () => {
  const { chromium } = await import("playwright");
  const browser = await chromium.launch({ channel: "chrome" });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1200 } });
  page.setDefaultTimeout(10000);
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  const shots = process.env.WF_CHAR_UI_SHOTS;
  const shot = (name) => shots && page.screenshot({
    fullPage: false, path: path.join(shots, "char-C12B-" + name + "-r2.png"),
  });
  const steps = page.getByRole("navigation", { name: "角色草稿步骤" });
  const choose = (label) => steps.getByRole("button", { name: label }).click();

  try {
    await page.goto(studioUrl + "/#/content/characters");
    await page.getByText(/打开角色可查看；新建和修改只写草稿，导出前不改游戏数据。/).waitFor();
    await page.getByRole("link", { name: /CDN actor/ }).waitFor();
    await shot("list");
    await page.getByRole("link", { name: /新建角色$/ }).click();
    await choose("2 基础与成长");
    await page.getByLabel("星级", { exact: true }).selectOption("3");
    const cap = page.getByRole("row", { name: /超限上限（Lv100）/ });
    await cap.waitFor();
    assert.equal(await page.locator('[data-authoring-field^="sample."]').filter({ has: page.locator("th") }).count(), 4);
    const stepBoxes = await steps.getByRole("button").evaluateAll((buttons) =>
      buttons.map((button) => button.getBoundingClientRect().top));
    assert.equal(stepBoxes.length, 8);
    assert.equal(new Set(stepBoxes).size, 1);
    assert.equal(await steps.locator('[aria-current="step"]').innerText(), "2 基础与成长");
    await page.getByLabel("Lv100 HP").fill("1234");
    await cap.getByText("1234", { exact: true }).waitFor();
    await page.getByLabel("星级", { exact: true }).selectOption("5");
    await page.getByRole("row", { name: /超限上限（Lv120）/ }).waitFor();
    await page.getByLabel("Lv120（需要服务端资格）").check();
    await page.getByLabel("超限上限（Lv120） HP").fill("4321");
    await shot("form");
    await choose("8 语音");
    assert.equal(await steps.locator('[aria-current="step"]').innerText(), "8 语音");

    await page.goto(studioUrl + "/#/content/characters/199053/authoring/mana");
    await page.getByRole("heading", { name: /New actor/ }).waitFor();
    const road = page.getByLabel("1板第 1 行路径");
    await road.locator('option[value="qwa"]').waitFor({ state: "attached" });
    assert.equal(await road.evaluate((control) => control.tagName), "SELECT");
    assert.deepEqual(await road.locator("option").evaluateAll((options) => options.map((option) => option.value)),
      ["", "qwa", "ss"]);
    await road.selectOption("qwa");
    const saved = page.waitForResponse((response) => response.request().method() === "POST" &&
      response.url().endsWith("/api/studio/characters/create"));
    await page.getByRole("button", { name: "保存草稿", exact: true }).click();
    assert.equal((await saved).status(), 200);
    await page.reload();
    await road.waitFor();
    assert.equal(await road.inputValue(), "qwa");
    assert.match(await steps.locator('[aria-current="step"]').innerText(), /5 玛纳\/觉醒 ✓/);
    assert.equal(await page.locator(".char-header h1 .el-badge").count(), 0);
    assert.equal(await page.locator(".char-header > .avatar, .char-header > .el-badge").count(), 1);
    await choose("2 基础与成长 ✓");
    await page.getByRole("row", { name: /超限上限（Lv100）/ }).waitFor();
    const dock = page.getByRole("complementary", { name: "试战栏" });
    assert.equal((await dock.boundingBox()).width, 340);
    await choose("5 玛纳/觉醒 ✓");
    await road.locator('option[value="qwa"]').waitFor({ state: "attached" });
    await page.getByText("v34", { exact: true }).first().waitFor();
    await shot("detail-wide");
    await choose("6 文案 ✓");
    await page.getByLabel("称号", { exact: true }).waitFor();
    await page.setViewportSize({ width: 1100, height: 1000 });
    await page.getByRole("button", { name: "试战", exact: true }).click();
    await dock.waitFor();
    await shot("detail-narrow");
    assert.deepEqual(problems, []);
  } catch (error) {
    const visible = (await page.locator("body").innerText()).slice(0, 1800);
    throw new Error(page.url() + "\n" + visible, { cause: error });
  } finally {
    await browser.close();
  }
});
