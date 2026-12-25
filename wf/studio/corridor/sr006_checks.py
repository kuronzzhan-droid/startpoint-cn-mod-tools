"""SR-006 checks that are narrower than C01's field-level consumption evidence."""
import re
from decimal import Decimal
from fractions import Fraction

from .locales_projection import project

ROOT = "/data/effective_inputs"
CONFIG = f"{ROOT}/relics_v6"
EFFECTS = f"{ROOT}/effects_v6"
SHAPE = ("channel", "target", "growth", "unit", "scope", "stack_op", "q_growth", "reset", "condition", "count_unit")
DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]{1,90})?", re.ASCII)
INTEGER = re.compile(r"(?:0|[1-9][0-9]*)", re.ASCII)
MODES = ("fixed", "all", "solo", "coop", "endless")

# Runtime branches keyed by ID, in addition to the declared effect rows.
TARGETS = {
    "C05": "全属性局选择 1–6 的属性。固定属性局使用开局属性。",
    "U19": "选择本局一名尚未被指定的角色。",
    "B10": "选择三名不同的本局角色，队伍不足三人时选全员。",
    "SP10": "单人使用。首领战不可撤退。",
    "SP13": "联机队友。须有联机执行与票据证据。",
    "SP16": "战前为每个补给实例选择 1–6 的属性。",
    "SP17": "按首领／非首领使用对应效果行。",
    "SP25": "选择可移除的诅咒实例。",
    "SP27": "选择自己的普通或稀有遗物实例。",
}
# These quantities are constants in BattleSupplyV6 or CorridorPrebattleEffects.
FIXED_FIRST_BASE = {"SP01": "10000", "SP02": "1", "SP06": "1", "SP09": "1800",
                    "SP10": "1", "SP11": "1", "SP19": "2"}
NUMERIC = ("base", "every", "duration_frames", "extra_per_copy")
# The first four native recipes and SR-011 ticket rows express the same
# damage increase as a ratio and as basis points, respectively.
DAMAGE_RECIPES = {"C01": "power_flip", "C02": "direct", "C03": "skill", "C04": "ability"}


def locale_key(kind, entity, field):
    return f"rogue.{kind}.{entity}.{field}"


def finding(reason, pointer, message, kind="sr006", entity=None):
    return {"code": "B-014", "severity": "block", "pointer": pointer, "message": message,
            "entity_type": "sr006" if kind == "sr006" else f"sr006_{kind}",
            "entity_id": entity, "related_ids": [reason], "suggested_fix": None}


def indexed(rows, key):
    return {row.get(key): row for row in rows if isinstance(row, dict) and isinstance(row.get(key), str)}


def records(inputs):
    config, table = inputs.get("relics_v6"), inputs.get("effects_v6")
    if not isinstance(config, dict) or not isinstance(table, dict):
        return None
    definitions, entries = config.get("relics"), table.get("entries")
    if not isinstance(definitions, list) or not isinstance(entries, list):
        return None
    return config, definitions, entries


def check_catalog(definitions, entries):
    seen = set()
    known_relics = indexed(definitions, "relic_id")
    for i, entry in enumerate(entries):
        path = f"{EFFECTS}/entries/{i}"
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or entry.get("kind") not in ("relic", "supply"):
            yield finding("invalid_entry", path, "效果表条目须有 ID 和遗物／补给类型")
            continue
        entity, kind = entry["id"], entry["kind"]
        if entity in seen:
            yield finding("duplicate_id", f"{path}/id", f"效果表 ID {entity} 重复", kind, entity)
        seen.add(entity)
        if kind == "relic" and entity not in known_relics:
            yield finding("missing_definition", path, "效果行缺少同 ID 的遗物定义", kind, entity)
    relic_entries = {k for k, v in indexed(entries, "id").items() if v.get("kind") == "relic"}
    seen.clear()
    for i, definition in enumerate(definitions):
        path = f"{CONFIG}/relics/{i}"
        entity = definition.get("relic_id") if isinstance(definition, dict) else None
        if not isinstance(entity, str) or entity in seen or entity not in relic_entries:
            yield finding("unpaired_definition", path, "遗物定义 ID 无效、重复或缺少对应效果行",
                          "relic", entity if isinstance(entity, str) else None)
            continue
        seen.add(entity)


def check_rows(rows, previous, templates, path, kind, entity):
    if not isinstance(rows, list) or not rows:
        yield finding("effects_required", path, "至少需要一条效果行", kind, entity)
        return
    signatures = [tuple(row.get(key) for key in SHAPE) for row in templates if isinstance(row, dict)]
    if isinstance(previous, list) and len(rows) != len(previous):
        yield finding("unknown_channel", path, "效果行数变更需要该 ID 的运行端读回证据", kind, entity)
    for i, row in enumerate(rows):
        at = f"{path}/{i}"
        old = previous[i] if isinstance(previous, list) and i < len(previous) else None
        if row == old:
            continue
        if not isinstance(row, dict):
            yield finding("invalid_effect", at, "效果行须为对象", kind, entity)
            continue
        expected = [tuple(old.get(key) for key in SHAPE)] if isinstance(old, dict) else signatures
        if tuple(row.get(key) for key in SHAPE) not in expected:
            yield finding("unknown_channel", f"{at}/channel", "运行端未验证该 ID 的效果通道、单位或目标组合", kind, entity)
        for key in NUMERIC:
            value = row.get(key)
            if key != "base" and value is None:
                continue
            grammar = DECIMAL if key == "base" else INTEGER
            if not isinstance(value, str) or grammar.fullmatch(value) is None or value == "-0":
                yield finding("invalid_decimal", f"{at}/{key}", "数值须保留为规则使用的十进制字符串", kind, entity)
        if isinstance(row.get("base"), str) and DECIMAL.fullmatch(row["base"]):
            value = Decimal(row["base"])
            upper = 10000 if str(row.get("unit")).startswith("bps") else 1
            if row.get("growth") in ("REM", "RET", "DISC", "COST", "MARK") and (
                    value < 0 or row["growth"] != "MARK" and value >= upper):
                yield finding("invalid_ratio", f"{at}/base", "该成长规则的比例超出有效范围", kind, entity)
        if kind == "supply" and i == 0 and entity in FIXED_FIRST_BASE and isinstance(old, dict) and old.get("base") == FIXED_FIRST_BASE[entity] and row.get("base") != old["base"]:
            yield finding("client_fixed_amount", f"{at}/base", "客户端票据要求该补给的固定数值", kind, entity)


def check_entry(entry, old, base_entries, path):
    kind, entity = entry["kind"], entry["id"]
    if old is None:
        yield finding("unknown_client_id", f"{path}/id", f"客户端未登记 {entity} 的运行钩子。仅可保存草稿", kind, entity)
    for key in ("source_limits", "shop_buyable", "unique", "use", "modes"):
        if old is not None and entry.get(key) != old.get(key):
            yield finding("source_not_consumed", f"{path}/{key}",
                          "当前规则以遗物定义及 JS 目录控制投放、模式和使用时机，该表字段改动未验证生效", kind, entity)
    rows = entry.get("effects")
    if old is None:
        templates = [row for item in base_entries.values() if item["kind"] == kind for row in item.get("effects", ())]
    else:
        templates = old.get("effects", ())
    if not isinstance(templates, (list, tuple)):
        templates = ()
    yield from check_rows(rows, None if old is None else templates, templates, f"{path}/effects", kind, entity)


def check_definition(definition, old, path):
    entity = definition["relic_id"]
    hook = definition.get("required_hook")
    if (old is None and hook != f"relic-v6:{entity}") or (old is not None and hook != old.get("required_hook")):
        yield finding("unknown_hook", f"{path}/required_hook", "客户端未登记此遗物钩子", "relic", entity)
    modes = definition.get("modes")
    if (old is None or modes != old.get("modes")) and (not isinstance(modes, list) or any(
            m not in MODES for m in modes) or not ({"fixed", "all"}.intersection(modes)
                                                  and {"solo", "coop"}.intersection(modes))):
        yield finding("invalid_modes", f"{path}/modes", "至少选择一种属性模式及一种队伍模式", "relic", entity)
    if old is None:
        return
    if definition.get("repeatable") != old.get("repeatable"):
        yield finding("source_not_consumed", f"{path}/repeatable", "规则不会按此字段限制重复获取", "relic", entity)
    if definition.get("enabled") is True and old.get("implementation") == "deferred":
        yield finding("unknown_hook", f"{path}/enabled", "该遗物的客户端实现待验证", "relic", entity)
    for key in ("fields", "native"):
        rows, previous = definition.get(key), old.get(key)
        if rows == previous:
            continue
        if not isinstance(rows, list) or not isinstance(previous, list) or len(rows) != len(previous):
            yield finding("unknown_channel", f"{path}/{key}", "运行端未验证该 ID 的定义通道数量", "relic", entity)
            continue
        for i, (row, old_row) in enumerate(zip(rows, previous)):
            at = f"{path}/{key}/{i}"
            if not isinstance(row, dict) or {k: v for k, v in row.items() if k not in ("base", "value")} != {
                    k: v for k, v in old_row.items() if k not in ("base", "value")}:
                yield finding("unknown_channel", at, "该 ID 只可沿用已登记的定义通道", "relic", entity)
                continue
            for number_key in ("base", "value"):
                if number_key not in row and number_key not in old_row:
                    continue
                number = row.get(number_key)
                if not isinstance(number, str) or DECIMAL.fullmatch(number) is None:
                    yield finding("invalid_decimal", f"{at}/{number_key}", "定义数值须为十进制字符串", "relic", entity)


def check_damage_recipe(definition, entry, path):
    entity = definition["relic_id"]
    target = DAMAGE_RECIPES.get(entity)
    if target is None or not isinstance(entry, dict):
        return
    native = definition.get("native", [])
    effects = entry.get("effects", [])
    if not isinstance(native, list) or not isinstance(effects, list):
        return
    recipes = [r for r in native if isinstance(r, dict) and r.get("effect") == target]
    matching = [r for r in effects if isinstance(r, dict) and
                (r.get("channel"), r.get("target"), r.get("unit")) == ("damage_type", target, "bps")]
    if len(recipes) != 1 or len(matching) != 1:
        return  # check_rows and check_definition locate unsupported shape changes.
    ratio = recipes[0].get("base", recipes[0].get("value"))
    bps = matching[0].get("base")
    if all(isinstance(value, str) and DECIMAL.fullmatch(value) for value in (ratio, bps)):
        if Fraction(Decimal(ratio)) * 10000 != Fraction(Decimal(bps)):
            yield finding("ticket_native_mismatch", f"{path}/native", "原生能力比例与票据的基点数值不一致", "relic", entity)


def check_capacity(capacity, original):
    for key in ("start_slots", "use_interval_frames"):
        value = capacity.get(key)
        if key not in capacity and key not in original:
            continue
        if type(value) is not int or not 1 <= value <= 2**31 - 1:
            yield finding("capacity_range", f"{CONFIG}/supplies/{key}", "须为正整数且可由客户端整数读取")
        elif key == "use_interval_frames" and value != 30:
            yield finding("client_interval", f"{CONFIG}/supplies/{key}", "客户端战斗补给票据要求最短间隔为 30 帧")
    if capacity.get("gift_enabled") != original.get("gift_enabled"):
        yield finding("gift_not_consumed", f"{CONFIG}/supplies/gift_enabled", "当前赠送动作仍由规则拒绝")
    for key in ("normal_drop_bps", "pity_step_bps", "chest_drop_bps"):
        if key in capacity and (type(capacity[key]) is not int or not 0 <= capacity[key] <= 10000):
            yield finding("drop_range", f"{CONFIG}/supplies/{key}", "掉落概率须为 0–10000 基点")
    if "weights" in capacity:
        weights = capacity["weights"]
        if (not isinstance(weights, dict) or not {"common", "uncommon", "rare"} <= weights.keys()
                or any(type(value) is not int or not 0 <= value <= 2**31 - 1 for value in weights.values())
                or not any(weights.values())):
            yield finding("weight_range", f"{CONFIG}/supplies/weights", "稀有度权重须为非负整数且至少一项大于零")


def check_texts(locales, original, entries, prior):
    selected = {"zh": {}, "en": {}}
    mandatory = set()
    owners = {}
    for entity, entry in entries.items():
        for field in ("name", "desc"):
            key = locale_key(entry["kind"], entity, field)
            owners[key] = (entry["kind"], entity)
            for lang in selected:
                value = locales.get(lang, {}).get(key)
                if value is not None:
                    selected[lang][key] = value
            if entity not in prior or any(locales.get(lang, {}).get(key) != original.get(lang, {}).get(key) for lang in selected):
                mandatory.add(key)
    projection = project(selected)
    for key in projection.unmapped:
        if key in mandatory:
            kind, entity = owners[key]
            yield finding("locale:client_binding", f"{ROOT}/locales/zh/{key}",
                          "客户端查表键需由目标输入锁和 C11 读回确认", kind, entity)
    for issue in projection.issues:
        if issue.key in mandatory:
            kind, entity = owners[issue.key]
            yield finding(f"locale:{issue.code}", f"{ROOT}/locales/zh/{issue.key}",
                          f"中英文本校验失败：{issue.code}", kind, entity)
    for key in sorted(mandatory - (selected["zh"].keys() | selected["en"].keys())):
        kind, entity = owners[key]
        yield finding("locale:missing", f"{ROOT}/locales/zh/{key}", "需要中英文名称或说明", kind, entity)
