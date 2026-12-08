// Load real resolver and route functions against an isolated catalog and in-memory ledger.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");

const root = path.resolve(process.argv[2]);
const { event, ids, start, end, original, deleted } = JSON.parse(fs.readFileSync(0, "utf8"));
const [first, second] = ids.map(Number);
const itemMap = "assets/event_item_shop_id_map.json";
const date = value => new Date(value.replace(" ", "T") + "Z");

function harness(docs) {
    function asset(name) {
        const key = name.replaceAll("\\", "/").match(/assets\/[^/]+$/)?.[0];
        return structuredClone(docs[key] ?? {});
    }
    function load(file, dependencies = {}) {
        const filename = path.join(root, "out", file);
        const module = { exports: {} };
        runInNewContext(fs.readFileSync(filename, "utf8"), {
            module, exports: module.exports, Date, console, __dirname: path.dirname(filename),
            process: { env: { CN_LAZY_TABLES: "0" } },
            require(id) {
                if (Object.hasOwn(dependencies, id)) return dependencies[id];
                if (id.endsWith(".json")) return asset(id);
                throw new Error(`Unsupported shop dependency ${id}`);
            },
        }, { filename, timeout: 5000 });
        return module.exports;
    }
    const mirrorFs = { readFileSync: name => JSON.stringify(asset(name)) };
    const lazyTable = load("lib/lazy-table.js", { "node:fs": mirrorFs });
    const shopTypes = load("lib/types/shop.js");
    const types = { ...shopTypes, ...load("lib/types/quest.js"), ...load("lib/types/rewards.js") };
    const assets = load("lib/assets.js", {
        "./types": types, "./boss/boss-tables": load("lib/boss/boss-tables.js"), "./abyss-modes": {},
        "./lazy-masters": load("lib/lazy-masters.js", { "node:path": path, "./lazy-table": lazyTable }),
        "./equipment-awakening-rules": {}, fs: mirrorFs, path,
        "./content-master": { serverEventShopIdMap: docs[itemMap] },
        "./quest/finish/rogue-drop-schedule": {}, "./gacha-master": { lazy: true },
    });
    const clock = { now: date(start) };
    const utils = { getServerDate: () => clock.now, getServerTime: () => clock.now.valueOf() / 1000,
        generateDataHeaders: () => ({}) };
    const sales = load("lib/shop-sales.js", { "./types/shop": shopTypes, "../utils": utils, "./time-utils": {} });
    const player = { freeMana: 0, paidMana: 0, freeVmoney: 0, vmoney: 0, bondToken: 0 };
    const balance = new Map([[101, 100]]);
    const purchased = new Map();
    const grants = [];
    const shop = load("routes/api/shop.js", {
        "../../../assets/cdn_general_shop_whitelist.json": [],
        "../../lib/assets": assets, "../../lib/types": types, "../../utils": utils,
        "../../lib/shop-sales": sales, "../../lib/game-logging": { gameVerboseLog() {} },
        "../../data/activeAccount": { resolvePlayerIdSync: () => 1 },
        "../../data/domains/session": { getSession: () => ({ accountId: 1 }) },
        "../../data/domains/player": { getPlayerSync: () => player, updatePlayerSync() {} },
        "../../data/domains/item": {
            getPlayerItemSync: (_, id) => balance.get(id),
            updatePlayerItemSync: (_, id, quantity) => balance.set(Number(id), quantity),
        },
        "../../data/domains/shopPurchase": {
            getPlayerShopPurchaseCountSync: (_, id) => purchased.get(id) ?? 0,
            addPlayerShopPurchaseCountSync: (_, id, count) => purchased.set(id, (purchased.get(id) ?? 0) + count),
        },
        "../../lib/quest": { givePlayerRewardsSync: (_, rewards) => { grants.push(...rewards); return {}; } },
        "../../lib/mission": { reconcileAwakeUnlockCharacterList: (_, list) => list,
            mergeMissionSettlementResponse() {}, settleMissionCategories() {}, getDegreeMissionIdsForConditionTypes() {} },
        "../../lib/mission/route-active-response": { attachActiveMissionDelta() {} },
        "../../lib/abyss-shop-degree-reward": { grantPurchasedAbyssShopDegreeRewardSync: () => [] },
        "../../lib/persistence-coordinator": { runPersistenceTransaction: (_, apply) => apply() },
        "../../data/domains/active_mission_counters": {}, "../../data/domains/equipment": {},
        "../../data/domains/degree": {}, "../../lib/stamina": {}, "../../lib/equipment": {},
        "../../lib/equipment-enhancement": {}, "../../lib/mission/counters": {},
        "../../lib/free-first-deduction": {}, "../../lib/equipment-degree-rewards": {},
    });
    async function buy(id, number, now = date(start)) {
        clock.now = now;
        const routes = {};
        await shop.default({ post: (name, handler) => { routes[name] = handler; }, route() {} });
        const reply = {
            status(code) { this.code = code; return this; },
            header() { return this; },
            send(body) { return { code: this.code, body }; },
        };
        return routes["/buy"]({ body: { viewer_id: 1, shop_type: 4, shop_item_id: id, number } }, reply);
    }
    return { assets, buy, balance, purchased, grants, sales, types };
}

test("real catalog and ID resolvers agree and the deletion removes both entries", () => {
    const { assets } = harness(original);
    const catalog = assets.getEventShopItemsSync(0, Number(event));
    assert.deepEqual(Object.keys(catalog), ids);
    for (const id of ids) assert.equal(assets.getShopItemSync(4, Number(id)), catalog[id]);
    const after = harness(deleted).assets;
    assert.equal(after.getShopItemSync(4, first), null);
    assert.deepEqual(Object.keys(after.getEventShopItemsSync(0, Number(event))), [ids[1]]);
});

test("expired and not-yet-open items leave the offline ledger untouched", async () => {
    const { buy, balance, purchased, grants } = harness(original);
    for (const now of [new Date(date(start).valueOf() - 1), new Date(date(end).valueOf() + 1)]) {
        const response = await buy(first, 1, now);
        assert.equal(response.code, 400);
        assert.match(response.body.message, /not currently available/);
    }
    assert.equal(balance.get(101), 100);
    assert.equal(purchased.size, 0);
    assert.equal(grants.length, 0);
});

test("the exact stock boundary buys, then one extra is rejected without additional charges", async () => {
    const { assets, buy, balance, purchased, grants, sales, types } = harness(original);
    const item = assets.getShopItemSync(4, first);
    assert.equal((await buy(first, item.stock)).code, 200);
    assert.equal(purchased.get(first), item.stock);
    assert.equal(balance.get(101), 100 - item.stock * item.costs[0].amount);
    assert.equal(grants[0].count, item.stock * item.rewards[0].count);
    const response = await buy(first, 1);
    assert.equal(response.code, 400);
    assert.match(response.body.message, /purchase limit reached/);
    assert.equal(balance.get(101), 100 - item.stock * item.costs[0].amount);
    assert.equal(grants.length, 1);
    assert.equal(sales.buildShopSalesEntry(4, first, item, Object.fromEntries(purchased)).stock_quantity, 0);
    assert.equal(assets.getShopItemSync(4, second).rewards[0].type, types.ShopItemRewardType.EQUIPMENT);
});
