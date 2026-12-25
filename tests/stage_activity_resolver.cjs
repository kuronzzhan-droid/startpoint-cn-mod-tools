// Read current resolver functions with isolated candidate tables.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");

const root = path.resolve(process.argv[2]);
const { assets: docs, event, quest, source: donor } = JSON.parse(fs.readFileSync(0, "utf8"));

function asset(name) {
    const key = path.posix.normalize(name.replaceAll("\\", "/")).match(/assets\/[^/]+$/)?.[0];
    return structuredClone(docs[key] ?? {});
}

function load(file, dependencies = {}) {
    const filename = path.join(root, "out/lib", file);
    const module = { exports: {} };
    runInNewContext(fs.readFileSync(filename, "utf8"), {
        module, exports: module.exports, console, __dirname: path.dirname(filename),
        process: { env: { CN_LAZY_TABLES: "0" } },
        require(id) {
            if (Object.hasOwn(dependencies, id)) return dependencies[id];
            if (id.endsWith(".json")) return asset(id);
            throw new Error(`Unsupported resolver dependency ${id}`);
        },
    }, { filename, timeout: 5000 });
    return module.exports;
}

const mirrorFs = { readFileSync: (name) => JSON.stringify(asset(name)) };
const lazyTable = load("lazy-table.js", { "node:fs": mirrorFs });
const lazyMasters = load("lazy-masters.js", { "node:path": path, "./lazy-table": lazyTable });
const assets = load("assets.js", {
    "./types": { ...load("types/quest.js"), ...load("types/shop.js"), ...load("types/rewards.js") },
    "./boss/boss-tables": load("boss/boss-tables.js"),
    "./abyss-modes": {},
    "./lazy-masters": lazyMasters,
    "./equipment-awakening-rules": {},
    fs: mirrorFs,
    path,
    "./content-master": { serverEventShopIdMap: docs["assets/event_item_shop_id_map.json"] },
    "./quest/finish/rogue-drop-schedule": {},
    "./gacha-master": { lazy: true },
});

test("category 7 resolves the draft ID with its own settlement and source remains readable", () => {
    const current = assets.getQuestFromCategorySync(7, Number(quest));
    assert.equal(current.eventId, Number(event));
    assert.equal(current.rankPointReward, 9);
    assert.equal(current.scoreRewardGroupId, Number(quest));
    assert.equal(current.element, 3);
    assert.equal(current.maxContinueCount, 2);
    assert.equal(current.clearReward.count, 5);
    assert.equal(current.sPlusReward.count, 6);
    assert.equal(current.startTime, "2026-01-04 00:00:00");
    assert.equal(current.endTime, "2026-02-10 00:00:00");
    assert.equal(assets.getQuestFromCategorySync(7, Number(donor)).rankPointReward, 1);
    assert.equal(assets.getQuestFromCategorySync(26, Number(quest)), null);
});

test("event catalog and purchase index resolve the same two products", () => {
    const catalog = assets.getEventShopItemsSync(0, Number(event));
    assert.deepEqual(Object.keys(catalog), ["7001", "7002"]);
    for (const [id, product] of Object.entries(catalog)) {
        assert.equal(assets.getShopItemSync(4, Number(id)), product);
    }
});

test("the native continue-cost resolver reads the same quest ID", () => {
    const resolver = load("continue-cost.js", { fs: mirrorFs, path });
    const cost = resolver.getContinueItemCost(Number(quest));
    assert.equal(cost.item_id, 101);
    assert.equal(cost.amount, 2);
    assert.equal(resolver.getContinueItemCost(Number(donor)).item_id, 101);
});
