"""Edit frozen SR-006 inputs within a C01 workspace revision."""
from copy import deepcopy
import re

from .sr006_checks import (
    CONFIG, EFFECTS, MODES, NUMERIC, TARGETS, check_capacity, check_catalog, check_damage_recipe, check_definition,
    check_entry, check_texts, finding, indexed, locale_key, records,
)

_ID = re.compile(r"[A-Z][A-Z0-9_]{0,63}", re.ASCII)
_ENTRY_FIELDS = frozenset(("name", "rarity", "source_limits", "shop_buyable", "effects"))
_DEFINITION_FIELDS = frozenset(("name", "desc", "rarity", "modes", "enabled", "endless_only",
                               "required_hook", "fields", "native"))
_CAPACITY_FIELDS = frozenset(("start_slots", "use_interval_frames", "gift_enabled", "normal_drop_bps",
                             "pity_step_bps", "chest_drop_bps", "weights"))
_TEXT_FIELDS = frozenset(("name", "desc"))


class EditError(ValueError):
    pass


def _patch(raw, allowed):
    if not isinstance(raw, dict) or raw.keys() - allowed:
        raise EditError("修改含有未登记的字段")
    return deepcopy(raw)


def _find(rows, key, entity):
    return next((row for row in rows if isinstance(row, dict) and row.get(key) == entity), None)


def _text_patch(command, locales, kind, entity):
    edits = _patch(command.get("texts", {}), _TEXT_FIELDS)
    if edits and (not isinstance(locales, dict) or any(not isinstance(locales.get(lang), dict) for lang in ("zh", "en"))):
        raise EditError("审定输入锁需登记双语文本表")
    for field, values in edits.items():
        if (not isinstance(values, dict) or values.keys() != {"zh", "en"}
                or any(not isinstance(text, str) for text in values.values())):
            raise EditError("文本须成对提交 zh/en")
    return {locale_key(kind, entity, field): values for field, values in edits.items()}


def apply(workspace, command):
    operation = command.get("op")
    if operation not in ("sr006.create", "sr006.update", "sr006.capacity"):
        raise EditError("未知的 SR-006 命令")
    inputs = workspace["data"].get("effective_inputs", {})
    data = records(inputs)
    if data is None or "rule_target" not in workspace["source"]:
        raise EditError("请先导入含 SR-006 配置及效果表的审定规则输入锁")
    config, definitions, entries = data
    if operation == "sr006.capacity":
        patch = _patch({k: v for k, v in command.items() if k != "op"}, _CAPACITY_FIELDS)
        if not isinstance(config.get("supplies"), dict):
            raise EditError("SR-006 配置缺少补给容量和掉落参数")
        config["supplies"].update(patch)
        return {}

    kind, entity = command.get("kind"), command.get("id")
    if kind not in ("relic", "supply") or not isinstance(entity, str) or not _ID.fullmatch(entity):
        raise EditError("ID 须大写字母开头，并使用大写字母、数字或下划线")
    if kind == "supply" and not re.fullmatch(r"SP[0-9]{2,}", entity, re.ASCII):
        raise EditError("补给 ID 须使用 SP 加至少两位数字")
    source = entity
    new = operation == "sr006.create"
    if new:
        legacy_ids = workspace["data"].get("relics", ())
        tombstones = workspace.get("lifecycle", {}).get("tombstones", ())
        if (_find(entries, "id", entity) or _find(definitions, "relic_id", entity)
                or _find(legacy_ids, "relic_id", entity)
                or any(row.get("id") == entity and row.get("kind") == kind for row in tombstones)):
            raise EditError(f"ID {entity} 已使用或已退休")
        source = command.get("template")
    entry = _find(entries, "id", source)
    definition = _find(definitions, "relic_id", source) if kind == "relic" else None
    if not entry or entry.get("kind") != kind or (kind == "relic" and definition is None):
        raise EditError("找不到同类型的 SR-006 条目")
    entry_patch = _patch(command.get("entry", {}), _ENTRY_FIELDS)
    definition_patch = _patch(command.get("definition", {}), _DEFINITION_FIELDS if definition is not None else frozenset())
    edits = _text_patch(command, inputs.get("locales"), kind, entity)
    for key, patch in (("effects", entry_patch), ("fields", definition_patch), ("native", definition_patch)):
        if key in patch and (not isinstance(patch[key], list) or any(not isinstance(row, dict) for row in patch[key])):
            raise EditError(f"{key} 须为效果行列表")
    if new:
        entry = deepcopy(entry)
        entry["id"] = entity
        entries.append(entry)
        if definition is not None:
            definition = deepcopy(definition)
            definition.update(relic_id=entity, required_hook=f"relic-v6:{entity}")
            definitions.append(definition)
    entry.update(entry_patch)
    if definition is not None:
        definition.update(definition_patch)
    for key, pair in edits.items():
        for lang, text in pair.items():
            inputs["locales"][lang][key] = text
    return {"id": entity, "kind": kind}


def findings(workspace, original):
    current = workspace["data"].get("effective_inputs", {})
    before, after = records(original), records(current)
    if before is None and not ({"relics_v6", "effects_v6"} <= original.keys()):
        return []
    if before is None or after is None:
        return [finding("invalid_catalog", CONFIG, "SR-006 配置与效果表缺少目录结构")]
    config, definitions, entries = after
    old_config, old_definitions, old_entries = before
    prior_entries = indexed(old_entries, "id")
    prior_defs = indexed(old_definitions, "relic_id")
    current_entries = indexed(entries, "id")
    results = list(check_catalog(definitions, entries))
    for i, row in enumerate(entries):
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row.get("kind") not in ("relic", "supply"):
            continue
        old = prior_entries.get(row["id"])
        if old is not None and old["kind"] != row["kind"]:
            results.append(finding("id_kind_changed", f"{EFFECTS}/entries/{i}/kind", "已有 ID 的条目类型不可变更",
                                   row["kind"], row["id"]))
        elif row != old:
            results.extend(check_entry(row, old, prior_entries, f"{EFFECTS}/entries/{i}"))
    for i, row in enumerate(definitions):
        if isinstance(row, dict) and isinstance(row.get("relic_id"), str):
            entity = row["relic_id"]
            old = prior_defs.get(entity)
            path = f"{CONFIG}/relics/{i}"
            if row != old:
                results.extend(check_definition(row, old, path))
            entry = current_entries.get(entity)
            if row != old or entry != prior_entries.get(entity):
                results.extend(check_damage_recipe(row, entry, path))
    for entity, entry in prior_entries.items():
        if _find(entries, "id", entity) is None:
            results.append(finding("catalog_id_removed", f"{EFFECTS}/entries", f"现行固定目录缺少 {entity}",
                                   entry["kind"], entity))
    capacity, old_capacity = config.get("supplies", {}), old_config.get("supplies", {})
    if not isinstance(capacity, dict):
        results.append(finding("capacity_range", f"{CONFIG}/supplies", "容量和掉落参数须为对象"))
    elif capacity != old_capacity:
        results.extend(check_capacity(capacity, old_capacity))
    locales, old_locales = current.get("locales", {}), original.get("locales", {})
    if not all(isinstance(value, dict) and all(isinstance(value.get(lang, {}), dict) for lang in ("zh", "en"))
               for value in (locales, old_locales)):
        results.append(finding("invalid_locales", "/data/effective_inputs/locales", "双语表须按 zh/en 存放"))
    else:
        by_id = {entity: row for entity, row in indexed(entries, "id").items() if row.get("kind") in ("relic", "supply")}
        results.extend(check_texts(locales, old_locales, by_id, prior_entries))
    return results


def _object(value):
    return value if isinstance(value, dict) else {}


def _array(value):
    return value if isinstance(value, list) else []


def catalog(workspace, original, *, fields=()):
    """Same-revision UI and downstream catalogue projection. Prices are base quotes."""
    current = workspace["data"].get("effective_inputs", {})
    data = records(current)
    if records(original) is None or data is None:
        raise EditError("审定输入锁须同时包含 SR-006 遗物配置及效果表")
    config, definitions, entries = data
    problems = findings(workspace, original)
    indexed_defs = indexed(definitions, "relic_id")
    def_positions = {row["relic_id"]: i for i, row in enumerate(definitions)
                     if isinstance(row, dict) and isinstance(row.get("relic_id"), str)}
    locales = current.get("locales")
    locales = {lang: _object(_object(locales).get(lang)) for lang in ("zh", "en")}
    economy = _object(config.get("economy"))
    source_tags = _object(current["effects_v6"].get("source_tags"))
    items = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or entry.get("kind") not in ("relic", "supply"):
            continue
        entity, kind = entry["id"], entry["kind"]
        definition = indexed_defs.get(entity)
        rarity = (definition or entry).get("rarity")
        prices = _object(economy.get("relic_prices" if kind == "relic" else "supply_prices"))
        modes = definition.get("modes") if definition else None
        items.append({"id": entity, "kind": kind, "entry": entry, "definition": definition,
                      "pointer": f"{EFFECTS}/entries/{i}",
                      "definition_pointer": f"{CONFIG}/relics/{def_positions[entity]}" if definition else None,
                      "texts": {field: {lang: locales.get(lang, {}).get(locale_key(kind, entity, field), "")
                                        for lang in ("zh", "en")} for field in ("name", "desc")},
                      "target": TARGETS.get(entity), "base_price": prices.get(rarity) if isinstance(rarity, str) else None,
                      "modes": modes,
                      "findings": [item for item in problems if item["entity_id"] == entity]})
    return {"revision": workspace["revision"], "identity": workspace["source"]["rule_target"]["identity"],
            "items": items, "findings": problems, "fields": list(fields), "capacity": _object(config.get("supplies")),
            "duplicate_markup_bps": economy.get("duplicate_markup_bps"),
            "source_options": sorted(set(source_tags) | {source for item in items
                                     for source in _array(item["entry"].get("source_limits")) if isinstance(source, str)}),
            "mode_options": list(MODES), "numeric_fields": list(NUMERIC),
            "counts": {"relics": sum(item["kind"] == "relic" and not (item["definition"] or {}).get("endless_only") for item in items),
                       "endless_only": sum(bool((item["definition"] or {}).get("endless_only")) for item in items),
                       "supplies": sum(item["kind"] == "supply" for item in items)}}
