"""Locked shop inputs and same-seed economy previews via the C02 oracle."""
from . import jsonio, rulesfields
from .catalog import Master
from .oracle import compare_draft, first_difference
from .pool_rules import preview_request
from .runner.inputs import InputError, vfs_member_hashes
from .source_map import check_workspace_target, field_matrix, load_rule_target, project_loaded_inputs

ITEMS = ("character", "weapon", "soul", "relic")
SERVICES = ("heal", "refresh", "upgrade_character", "upgrade_weapon", "extract_soul")
ITEM_FIELDS = ("enabled", "price_override", "half_price_eligible")
ECONOMY = {
    **{f"/economy/relic_prices/{key}": int for key in ("common", "uncommon", "rare", "shop")},
    **{f"/economy/supply_prices/{key}": int for key in ("common", "uncommon", "rare")},
    **{f"/economy/{key}": str for key in ("cleanse_base", "cleanse_step", "slot_base", "slot_step")},
    "/economy/duplicate_markup_bps": int,
}
ROLES = ("rules", "pool_policy", "tier_table", "soul_catalog", "pool_overlay", "mod_weight",
         "legacy_relics", "relics_v6", "effects_v6", "difficulty_v6", "difficulty_v7", "scaling", "r9")
MAX_PRICE = 10_000_000


def _fields(target):
    return {row["id"]: row for row in field_matrix(target) if row["domain"] == "shop"}


def _reason(fields, field):
    row = fields[field]
    if row["status"] != "verified":
        return "；".join(dict.fromkeys(x["reason"] for x in row["consumers"].values()
                                      if x["reader"] and x["reason"]))
    return None


def _identities(values):
    master = Master(None, None, values.get("tier_table"), values.get("soul_catalog"))
    modern = values.get("relics_v6", {}).get("relics")
    relics = modern if modern is not None else values.get("legacy_relics", [])
    bosses = values.get("pool_overlay", {}).get("boss_playable", {}).get("characters", [])
    return {
        "character": {str(row["id"]) for row in master.characters() + bosses},
        "weapon": {str(row["id"]) for row in master.weapons()},
        "soul": {str(row["ability_soul_id"]) for row in master.soul_list()},
        "relic": {str(row["relic_id"]) for row in relics if "relic_id" in row},
        "service": set(SERVICES),
    }


def _override_reason(values, fields, kind, item, key):
    branch = "service_overrides/*" if kind == "service" else "item_overrides/*/*"
    reason = _reason(fields, f"shop.overrides#/policy/shop/{branch}/{key}")
    if reason:
        return reason
    relics = values.get("relics_v6", {}).get("relics", [])
    if kind == "relic" and relics:
        if key == "price_override":
            return "SR-006 最终报价由冻结稀有度价格决定"
        if any(row.get("relic_id") == item and row.get("rarity") == "shop" for row in relics):
            return "SR-006 商店专属补位可绕过这项覆盖"
    return None


def _global_reason(values, fields, role, path):
    if role == "rules":
        if values.get("relics_v6") and path.startswith("/shop/relic_prices/"):
            return "SR-006 遗物使用冻结经济中的稀有度价格"
        return _reason(fields, "shop.defaults#/shop")
    if role == "r9":
        return _reason(fields, "shop.r9_markup#/duplicate_markup_bps")
    if path == "/economy/duplicate_markup_bps" and rulesfields.get(
            values.get("r9", {}), "/duplicate_markup_bps") is not None:
        return "由冻结的 R9 加价覆盖"
    if path == "/economy/refresh_base":
        return "现有规则的货架展示刷新价使用固定基数"
    return _reason(fields, "shop.sr006#/economy")


def context(workspace, target):
    values = check_workspace_target(workspace, target)
    fields = _fields(target)
    rows = []
    for row in rulesfields.view(values.get("rules", {})):
        if row["group"] == "shop" and row["present"]:
            rows.append({**row, "role": "rules", "reason": _global_reason(values, fields, "rules", row["path"])})
    for role, paths in (("relics_v6", (*ECONOMY, "/economy/refresh_base")),
                        ("r9", ("/duplicate_markup_bps",))):
        for path in paths:
            value = rulesfields.get(values.get(role, {}), path)
            if value is not None:
                rows.append({"path": path, "role": role, "value": value,
                             "reason": _global_reason(values, fields, role, path)})
    identities = _identities(values)
    shop = values.get("pool_policy", {}).get("policy", {}).get("shop", {})
    entries = {}
    for kind, ids in identities.items():
        overrides = (shop.get("service_overrides", {}) if kind == "service" else
                     shop.get("item_overrides", {}).get(kind, {}))
        keys = ITEM_FIELDS[:2] if kind == "service" else ITEM_FIELDS
        entries[kind] = [{"id": item, "values": overrides.get(item, {}),
                          "reasons": {key: _override_reason(values, fields, kind, item, key) for key in keys}}
                         for item in sorted(ids | overrides.keys())]
    return {"revision": workspace["revision"], "identity": target.pin["identity"],
            "fields": rows, "entries": entries}


def applies(command):
    return (command.get("op") in ("shop.set", "shop.override") or
            command.get("op") == "rules.set" and
            isinstance(command.get("path"), str) and command["path"].startswith("/shop/"))


def edit_global(workspace, target, *, role, path, value):
    values = check_workspace_target(workspace, target)
    if not isinstance(path, str):
        raise InputError("INVALID_SHOP_FIELD", "/path")
    field = rulesfields.BY_PATH.get(path)
    kind = ECONOMY.get(path) if role == "relics_v6" else int if role == "r9" and path == "/duplicate_markup_bps" else None
    if role == "rules" and field and field["group"] == "shop":
        problem = rulesfields.check_value(field, value)
        if not problem and field["type"] == "int" and not field["min"] <= value <= field["max"]:
            problem = "INVALID_RANGE"
    elif kind is not None:
        if kind is str:
            valid = (isinstance(value, str) and 0 < len(value) <= len(str(MAX_PRICE))
                     and value.isascii() and value.isdecimal() and str(int(value)) == value
                     and int(value) <= MAX_PRICE)
        else:
            valid = type(value) is int and 0 <= value <= MAX_PRICE
        if path.startswith("/economy/relic_prices/"):
            valid = valid and value > 0
        problem = None if valid else "数值类型或范围无效"
    else:
        raise InputError("INVALID_SHOP_FIELD", path)
    old = rulesfields.get(values.get(role, {}), path)
    if old is None:
        raise InputError("SHOP_FIELD_UNAVAILABLE", path)
    reason = _global_reason(values, _fields(target), role, path)
    if reason or problem:
        raise InputError("SHOP_FIELD_UNVERIFIED" if reason else "INVALID_SHOP_VALUE", path,
                         actual=reason or problem)
    parts = path.strip("/").split("/")
    base = values[role]
    for part in parts[:-1]:
        base = base[part]
    base[parts[-1]] = jsonio.same_number_shape(old, value)
    return {"role": role, "path": path, "before": old, "after": base[parts[-1]]}


def edit_override(workspace, target, command, apply_override):
    values = check_workspace_target(workspace, target)
    kind, item = command.get("kind"), command.get("id")
    if not isinstance(kind, str) or kind not in (*ITEMS, "service") or not isinstance(item, str) or not item:
        raise InputError("INVALID_SHOP_ITEM", "/policy/shop")
    patch = command.keys() - {"op", "kind", "id"}
    keys = ITEM_FIELDS[:2] if kind == "service" else ITEM_FIELDS
    if not patch or patch - set(keys):
        raise InputError("INVALID_SHOP_OVERRIDE", "/policy/shop")
    if "pool_policy" not in values:
        raise InputError("SHOP_FIELD_UNAVAILABLE", "/policy/shop")
    policy = values["pool_policy"]["policy"]
    existing = policy.get("shop", {})
    known = (existing.get("service_overrides", {}) if kind == "service" else
             existing.get("item_overrides", {}).get(kind, {}))
    if item not in _identities(values)[kind] and not (item in known and all(command[key] is None for key in patch)):
        raise InputError("SHOP_ITEM_UNAVAILABLE", "/policy/shop")
    fields = _fields(target)
    for key in sorted(patch):
        reason = _override_reason(values, fields, kind, item, key)
        # Older drafts can remove a superseded override from a verified table.
        if reason and not (command[key] is None and key in known.get(item, {}) and
                           not _reason(fields, f"shop.overrides#/policy/shop/"
                                       f"{'service_overrides/*' if kind == 'service' else 'item_overrides/*/*'}/{key}")):
            raise InputError("SHOP_FIELD_UNVERIFIED", f"/policy/shop/{kind}/{item}/{key}", actual=reason)
    return apply_override(policy, command)


def preview(workspace, source, request, engines):
    request = preview_request(request)
    locked = load_rule_target(source)
    inputs = project_loaded_inputs(workspace, locked)
    paths = locked.pin["data_files"]
    for role in ("rules", "pool_policy", "tier_table", "soul_catalog"):
        if role not in paths:
            raise InputError("MISSING_SHOP_INPUT", f"/data/effective_inputs/{role}")
    keys = [key for role, key in paths.items() if role in ROLES]
    base_inputs = {locked.pin["data_files"][role]: raw for role, raw in locked.raw_data.items()}
    lane = "solo" if request["seats"] == 1 else "room"
    op = "shop_walk" if lane == "solo" else "room_shop_walk"
    case = {"id": "shop-preview", "seed": request["seed"], "now_ms": 1764650000000,
            "shop_trace": True, "steps": [{"op": op, "body": request}]}

    def bundle_for_inputs(**kwargs):
        if engines.project_bundle:
            bundle, generated = engines.project_bundle(lane=lane, **kwargs)
        else:
            bundle, generated = engines.bundle_for_inputs(lane=lane, **kwargs), {}
        if bundle.lane != lane:
            raise InputError("INVALID_LANE", "/bundle/lane", expected=lane, actual=bundle.lane)
        manifest = paths.get("content_manifest")
        expected_version = (jsonio.parse(generated[manifest])["content_version"]
                            if manifest in generated else locked.pin["content_version"])
        if bundle.identity.get("content_version") != expected_version:
            raise InputError("DRAFT_BUNDLE_MISMATCH", "/identity/content_version",
                             expected=expected_version, actual=bundle.identity.get("content_version"))
        expected_flags = locked.pin["consumers"].get(f"{lane}_vm", {}).get("flags", {})
        # C01 boolean flags describe resolved features, while C02 probes env strings.
        for name, flag in expected_flags.items():
            if isinstance(flag, str) and bundle.identity.get("flags", {}).get(name) != flag:
                raise InputError("DRAFT_BUNDLE_MISMATCH", f"/identity/flags/{name}",
                                 expected=flag, actual=bundle.identity.get("flags", {}).get(name))
        digests = vfs_member_hashes(bundle, keys)
        for key in keys:
            expected, actual = jsonio.sha256(kwargs["inputs"][key]), digests.get(key)
            if actual != expected:
                raise InputError("SHA256_MISMATCH" if actual else "MISSING_SHOP_INPUT",
                                 f"/bundle/vfs/{key}", expected=expected, actual=actual)
        return bundle

    def compare(projected):
        report = compare_draft(workspace, source, case, engines.quickjs,
                               bundle_for_inputs=bundle_for_inputs, node_runner=engines.node_runner,
                               project_inputs=lambda *_: projected)
        steps = report.pop("steps", [])
        visits = steps[0].get("value", {}).get("coverage", {}).get("shops", []) if steps else []
        if report["matched"] and (len(visits) != request["seats"] or
                                  {visit.get("seat") for visit in visits} != set(range(request["seats"])) or
                                  any(not visit.get("before") for visit in visits)):
            report.update(matched=False, issues=[{"code": "SHOP_SHELF_UNOBSERVED", "path": "/shops"}])
        for index, visit in enumerate(visits):
            shelves = [visit.get("before"), *(row.get("shelf") for row in visit.get("refresh", []))]
            if any(key.startswith("sell") for shelf in shelves if shelf for key in shelf.get("services", {})):
                report.setdefault("issues", []).append({"code": "SHOP_SALE_OFFERED", "path": f"/shops/{index}"})
                report["matched"] = False
        return {**report, "shops": visits, "c1": steps[0].get("c1", []) if steps else []}

    baseline = compare(base_inputs)
    draft = compare(inputs) if inputs != base_inputs else baseline
    diff = first_difference(baseline["shops"], draft["shops"], "/shops") if baseline["matched"] and draft["matched"] else None
    return {"request": request, "revision": workspace["revision"], "baseline": baseline, "draft": draft,
            "first_difference": vars(diff) if diff else None}
