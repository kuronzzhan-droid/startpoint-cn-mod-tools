// Execute the current resolver and settlement code with candidate assets and a fake inventory.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");

const root = path.resolve(process.argv[2]);
const fixture = JSON.parse(fs.readFileSync(0, "utf8"));

function source(file, dependencies) {
    const filename = path.join(root, "out/lib", file);
    const exports = {};
    const load = (id) => {
        if (Object.hasOwn(dependencies, id)) return dependencies[id];
        if (id.endsWith(".json")) return fixture.assets[path.posix.normalize(id).replace(/^(\.\.\/)+/, "")] ?? {};
        throw new Error(`Unsupported resolver dependency: ${id}`);
    };
    runInNewContext(fs.readFileSync(filename, "utf8"), {
        exports, require: load, __dirname: path.dirname(filename), console, process: { env: {} },
    }, { filename, timeout: 5000 });
    return exports;
}

const types = { ...source("types/quest.js", {}), ...source("types/rewards.js", {}) };
const bossTables = source("boss/boss-tables.js", {});
const assets = source("assets.js", {
    "./types": types,
    "./boss/boss-tables": bossTables,
    "./abyss-modes": {},
    "./lazy-masters": {},
    "./equipment-awakening-rules": {},
    fs: { readFileSync: () => "{}" },
    path,
    "./content-master": {},
    "./quest/finish/rogue-drop-schedule": {},
    "./gacha-master": { lazy: true },
});

if (fixture.group !== undefined) test("Advent resolver and settlement read same-ID common, rare and clear rewards", () => {
    const quest = assets.getQuestFromCategorySync(7, Number(fixture.quest));
    const group = Number(fixture.group);
    assert.equal(quest.scoreRewardGroupId, group);
    assert.equal(quest.rankPointReward, 9);
    assert.equal(quest.manaReward, 29);
    assert.equal(quest.element, 2);
    const grants = [];
    const inventory = {};
    const settle = source("quest.js", {
        "./assets": assets,
        "./types": types,
        crypto: { randomInt: () => 0 },
        "../data/domains/player": {},
        "../data/domains/item": {
            givePlayerItemSync(_player, item, count) {
                grants.push([item, count]);
                inventory[item] = (inventory[item] ?? 0) + count;
                return inventory[item];
            },
        },
        "./character": {},
        "./equipment": {},
        "./game-logging": { gameVerboseLog() {} },
        "./mana": {},
        "./boss/reward-profile": source("boss/reward-profile.js", {}),
    });
    const drops = settle.givePlayerScoreRewardsSync(1, group, quest.scoreRewardGroup, false, quest.element);
    assert.equal(drops.drop_score_reward_ids[0].number, 3);
    assert.equal(drops.drop_rare_reward_ids[0].number, 2);
    assert.equal(drops.drop_rare_reward_ids[0].group_id, group);
    settle.givePlayerRewardSync(1, quest.clearReward, quest.element);
    settle.givePlayerRewardSync(1, quest.sPlusReward, quest.element);
    assert.deepEqual(grants, [[101, 3], [102, 2], [101, 5], [102, 6]]);
});

test("Practice resolver keeps the new quest reward-free and leaves the old row alone", () => {
    const rows = fixture.assets["assets/practice_quest.json"];
    const candidates = fixture.practiceEntries ?? { [fixture.quest]: {} };
    for (const [id, expected] of Object.entries(candidates)) {
        const quest = assets.getQuestFromCategorySync(15, Number(id));
        assert.ok(quest);
        for (const [key, value] of Object.entries(expected)) assert.equal(quest[key], value);
        for (const field of ["rankPointReward", "characterExpReward", "manaReward", "poolExpReward"]) {
            assert.equal(rows[id][field], 0);
            assert.equal(quest[field], 0);
        }
        assert.equal(quest.scoreRewardGroupId, undefined);
        assert.equal(quest.clearReward, undefined);
        assert.equal(quest.sPlusReward, undefined);
    }
    const old = assets.getQuestFromCategorySync(15, 1);
    assert.ok(old);
    assert.equal(old.name, fixture.oldName ?? rows["1"].name);
    assert.equal(fixture.assets["assets/practice_quest.json"]["1"].clearRewardId, 1);
});
