"""Static read paths. Verification of the selected target is kept in source_map."""
from __future__ import annotations

from dataclasses import dataclass

CONSUMERS = ("node", "solo_vm", "room_vm", "client")
RULE_ENGINES = CONSUMERS[:3]

# Suffixes identify roles only. The reviewed metadata supplies the exact lock key
# (e.g. an installed module versus a manifest member). No suffix fallback is read.
DATA_FILES = {
    "rules": "rogue_corridor_v1.json",
    "relics_v6": "rogue-relic-config-v6.json",
    "effects_v6": "rogue-effect-table-v6.json",
    "legacy_relics": "data/relics.json",
    "legacy_events": "data/events.json",
    "event_catalog": "content-v3h/rogue-content-v3h.json",
    "event_extension": "content-v3j/content-pack-v3m.json",
    "stories": "content-v3h/stories.zh-en.json",
    "story_extension": "content-v3j/stories-v3m.zh-en.json",
    "legacy_encounters": "data/new-mode/encounter_pool.json",
    "sr005": "content-v3j/official-sr005.json",
    "themes": "content-v3j/themes-sr005-v1.json",
    "pool_overlay": "rogue_pool_v3f.json",
    "pool_policy": "rogue_pool_policy.json",
    "tier_table": "data/tier_table.json",
    "soul_catalog": "data/rules_v3_metadata.json",
    "mod_weight": "content-v3j/mod-weight-v1.json",
    "difficulty_v6": "content-v3j/rogue-difficulty-v6.json",
    "difficulty_v7": "content-v3j/difficulty-v7-v4b.json",
    "scaling": "content-v3j/uncapped-scaling-v1.json",
    "r9": "rogue-r9-config-v1.json",
    "locales": "data/locales_v3.json",
    "content_manifest": "content_manifest.json",
}

SR005 = ("corridor_pools_sr005_v1", "catalog_delta_v1")
THEMES = (*SR005, "corridor_themes_sr005_v1")
SCALING = (*SR005, "uncapped_scaling_v1", "native_numeric_f64_v1", "native_battle_boon_v2", "team_cost_v1")
ENDLESS = (*SCALING, "corridor_themes_sr005_v1", "corridor_endless_v1", "numeric:max-damage-endless-uncapped-v1")


@dataclass(frozen=True)
class Field:
    domain: str
    id: str
    role: str
    pointers: tuple[str, ...]
    precedence: str
    module: str | None
    function: str | None
    client: str | None
    related_roles: tuple[str, ...]
    flags: dict
    capabilities: tuple[str, ...]
    profile: str | None
    engines: tuple[str, ...]
    modes: tuple[str, ...]
    entry_kind: str | None


def _field(domain, name, role, pointers, precedence, module=None, function=None, *, client=None,
           related=(), flags=None, caps=(), profile=None, engines=RULE_ENGINES, modes=("solo", "coop"), entry_kind=None):
    return Field(domain, f"{domain}.{name}", role, tuple(pointers.split()), precedence,
                 "out/lib/" + module + ".js" if module else None, function, client, related, flags or {},
                 caps, profile, engines if module else (), modes, entry_kind)


def _paths(prefix, keys):
    return " ".join(f"{prefix}/{key}" for key in keys.split())


FIELDS = (
    _field("relics", "legacy", "legacy_relics", "/",
           "旧目录供未冻结 SR-006 的路径使用，冻结后由 SR-006 目录决定。",
           "rogue-corridor", "loadDataInputs / normalizeRelicEffect"),
    _field("relics", "definitions", "relics_v6",
           _paths("/relics/*", "relic_id name desc rarity modes enabled endless_only fields native repeatable required_hook"),
           "SR-006 冻结目录优先于旧目录。已绑定战斗保留原票据。",
           "rogue-relic-rules-v6", "freeze / allowed / grant", client="ContentCatalog / CorridorPlayableBattle",
           related=("effects_v6",)),
    _field("relics", "effect_rows", "effects_v6", "/entries/*/effects /entries/*/extra_copy",
           "读取冻结 SR-006 效果行。补给行另按 kind 匹配。",
           "rogue-effect-table-v6", "rows", client="CorridorPlayableBattle", entry_kind="relic"),
    _field("supplies", "catalog_text_and_rarity", "effects_v6", "/entries/*/name /entries/*/rarity",
           "补给目录从效果表读取名称和稀有度，ID、模式与时机仍由 JS 登记。",
           "rogue-supply-catalog-v6", "catalog", client="ContentCatalog",
           caps=("corridor_supplies_v1",), entry_kind="supply"),
    _field("supplies", "effect_rows", "effects_v6", "/entries/*/effects /entries/*/source_limits /entries/*/shop_buyable",
           "补给目录由 SP 行和 JS 中的 ID、时机、模式表合成，再随局冻结。",
           "rogue-supply-catalog-v6", "catalog → rogue-supply-battle-v6", client="BattleSupplyTicket",
           caps=("corridor_supplies_v1",), entry_kind="supply"),
    _field("supplies", "capacity_and_drops", "relics_v6", "/supplies",
           "容量、掉落和间隔来自冻结的 SR-006 配置。",
           "rogue-supplies-v6", "freeze / decorate"),
    _field("events", "legacy", "legacy_events", "/",
           "旧事件底表，现代事件目录和池策略分别处理。",
           "rogue-corridor", "loadDataInputs / event pool"),
    _field("events", "catalog", "event_catalog",
           _paths("/events/*", "event_id enabled acts weight max_per_run conditions options story_key title title_en synopsis synopsis_en")
           + " " + _paths("/legacy_event_updates/*", "enabled acts weight max_per_run conditions options story_key title title_en synopsis synopsis_en"),
           "v3h 事件注册表启用后执行其选项；同局同时受主题事件及事件池过滤影响。",
           "rogue-events-v3h", "pick / choose / execute", flags={"events_v2": True}),
    _field("events", "extension", "event_extension", "/events",
           "trial_preview 才叠加 v3m，冲突 ID 拒绝；逐事件仍受有效开关限制。",
           "rogue-content-v3m", "load / freeze", flags={"v5_events_expansion_v1": True}, profile="trial_preview"),
    _field("events", "weight", "pool_policy", _paths("/policy/events/*", "enabled min_act weight_multiplier"),
           "策略在合法 ID 和当前幕的候选中生效；同权保留原抽取顺序。",
           "rogue-pool-policy-v3g", "apply / offerEnv / selectEvent"),
    _field("events", "legacy_option_ids", "pool_policy", "/policy/event_option_ids",
           "旧事件在规则载入时按索引读取稳定选项 ID。",
           "rogue-pool-policy-v3g", "apply / offerEnv"),
    _field("encounters", "legacy", "legacy_encounters", "/encounters",
           "无 SR-005 时使用旧排名段、排除轮及首领绑定。",
           "rogue-corridor", "loadDataInputs / generateMap"),
    _field("encounters", "act_policy", "pool_policy",
           _paths("/policy/acts/*", "exclude_quest_ids exclude_rounds boss_quest_ids") + " "
           + _paths("/policy/encounters/*", "enabled min_act allowed_acts kind_override"),
           "旧排名段内再按幕过滤，SR-005 有独立的原生敌池。",
           "rogue-pool-policy-v3g", "actEncounters / bossCandidates"),
    _field("encounters", "source_and_pool", "sr005", "/sources /pools /theme_definitions",
           "SR-005 冻结池和绑定覆盖旧排名段；联机以精确来源及升证子集为准。",
           "rogue-sr005-v1", "freeze / bind / generate", client="MapCatalog / CorridorPlayableBattle",
           flags={"ROGUE_SR005_POOLS": "on"}, caps=SR005),
    _field("encounters", "theme", "themes",
           _paths("/themes/*", "enabled act_slots map_bg landmark_prefix landmark_atlas map_layout hosts events relic_bias"),
           "主题能力启用时按幕、属性和敌种角色位筛选；联机额外要求可升证。",
           "rogue-theme-rules-v1", "eligible / draw / freeze", client="MapCatalog",
           related=("sr005",), flags={"ROGUE_SR005_POOLS": "on"}, caps=THEMES),
    _field("pools", "tier_baseline", "tier_table", "/characters /weapons",
           "完整主数据为分档前像；先套 v3f，再套 v3g 入池与用途限制。",
           "rogue-corridor", "loadDataInputs"),
    _field("pools", "soul_baseline", "soul_catalog", "/souls",
           "魂珠目录为前像，再受 v3g 策略和目标用途过滤。",
           "rogue-corridor", "loadDataInputs"),
    _field("pools", "tier_overlay", "pool_overlay", "/tier_overrides/characters /boss_playable",
           "v3f 叠加分档与首领角色，再由 v3g 策略过滤。",
           "rogue-rules-v3f", "applyPool", related=("tier_table",)),
    _field("pools", "character_policy", "pool_policy", _paths("/policy/characters/*", "enabled starter_eligible min_act"),
           "基底及分档叠加之后，再过滤开局与最早幕。",
           "rogue-pool-policy-v3g", "apply / starterEligible / offerEnv"),
    _field("pools", "weapon_policy", "pool_policy",
           _paths("/policy/weapons/*", "enabled starter_eligible min_act tier_override soul_extractable"),
           "以主数据和 v3f 为前像，v3g 白名单允许上述覆盖。",
           "rogue-pool-policy-v3g", "apply / offerEnv"),
    _field("pools", "soul_policy", "pool_policy", _paths("/policy/souls/*", "enabled min_act"),
           "以目录为前像，v3g 对可用性和最早幕过滤。",
           "rogue-pool-policy-v3g", "apply / offerEnv"),
    _field("pools", "mod_weight", "mod_weight", "/",
           "先过滤名单与用途，再按审核锁定的 MOD 权重修正实际抽取。",
           "rogue-mod-weight-v1", "rogue-reward-pack-v4d / rogue-reward-pack-all-element-v12 / rogue-character-pack-v6"),
    _field("shop", "defaults", "rules", "/shop /map/branching_v5/map/layer_weights",
           "规则默认与分支货架为基底，按单品策略和冻结定价逐层解析。",
           "rogue-shop-v3h", "itemPrice / servicePrice / reprice"),
    _field("shop", "overrides", "pool_policy", _paths("/policy/shop/item_overrides/*/*", "enabled price_override half_price_eligible")
           + " " + _paths("/policy/shop/service_overrides/*", "enabled price_override"),
           "单品、服务覆盖先决定基价和禁售，后续仍走折扣、难度和冻结加价。",
           "rogue-shop-v3h", "itemPrice / servicePrice"),
    _field("shop", "sr006", "relics_v6", "/economy",
           "SR-006 使用冻结经济和重复加价；R9 可替换 duplicate_markup_bps。",
           "rogue-relic-growth-v6", "quote"),
    _field("shop", "r9_markup", "r9", "/duplicate_markup_bps",
           "R9 冻结时覆盖 SR-006 的重复遗物商店加价。",
           "rogue-r9-rules-v1", "freeze", related=("relics_v6",)),
    _field("difficulty", "profile", "rules", "/difficulty",
           "目标 profile 与环境覆写先选有效路径，开局后固定。",
           "rogue-difficulty-v3n", "load / freeze", client="CorridorPlayableBattle"),
    _field("difficulty", "v6", "difficulty_v6", "/ascensions /profiles /a10_composite",
           "manifest 同包配置受 V6 内容校验；显式 profile 选择后才启用。",
           "rogue-difficulty-v3n", "load / freeze", flags={"difficulty_v6": True}),
    _field("difficulty", "v7", "difficulty_v7", "/runtime_rows /ascensions /a10_composite",
           "V7 原生绑定叠加 V6；SR-005/R9 再覆盖相应 host 和终局结构。",
           "rogue-difficulty-v4b", "eligible / freeze", client="CorridorPlayableBattle",
           related=("difficulty_v6",), flags={"difficulty.v7.enabled": True}, profile="trial_preview"),
    _field("difficulty", "scaling", "scaling", "/profiles /twoBoss /laws",
           "SR-009 冻结后计算宽数值，R9 再替换压力与无尽倍率。",
           "rogue-scaling-rules-v1", "freeze / bridge", client="CorridorPlayableBattle",
           caps=SCALING, engines=RULE_ENGINES[:2], modes=("solo",)),
    _field("difficulty", "r9_pressure", "r9", "/pressure /cost_bands /undying",
           "R9 以进阶和席位冻结生存、金币与费用，覆盖旧难度值。",
           "rogue-r9-rules-v1", "freeze", client="CorridorPlayableBattle", related=("relics_v6", "sr005")),
    _field("difficulty", "endless", "r9", "/endless /theme_pool /laws",
           "从 A10 独立入口进入，沿已冻结 R9 曲线换图；联机路径需另行证实。",
           "rogue-r9-endless-v1", "entryError / freezePreview / continueRun", client="CorridorPlayableBattle",
           related=("themes", "scaling"), flags={"ROGUE_ENDLESS_V1": "on"}, caps=ENDLESS,
           engines=RULE_ENGINES[:2], modes=("solo",)),
    _field("locales", "native_keys", "locales", "/zh /en",
           "旧本地化表投影至客户端编译输入；运行时按语言、键和占位符读取。",
           client="AbyssI18nContentV3 / AbyssI18n"),
    _field("locales", "stories", "stories", "/",
           "v3h 双语故事随目录读入，先于 v3m 同键覆盖。",
           "rogue-content-v3h", "loadCatalog → rogue-events-v3h.storyView", client="event story payload"),
    _field("locales", "story_extension", "story_extension", "/",
           "trial_preview 以 v3m 同键覆盖，缺正文走该事件的兜底文案。",
           "rogue-content-v3m", "load → rogue-events-v3h.storyView", client="event story payload",
           related=("event_extension",), profile="trial_preview"),
)
