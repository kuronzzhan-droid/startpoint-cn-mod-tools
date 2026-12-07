"""C01 pool inputs and C02's read-only, same-seed draw observations."""
from dataclasses import dataclass
import gzip
import math
import struct

from . import catalog, jsonio
from .oracle import compare_draft, first_difference
from .runner.inputs import InputError
from .runner import node
from .source_map import check_workspace_target, field_matrix, load_rule_target, project_loaded_inputs

MOD_CONFIG = "out/lib/content-v3j/mod-weight-v1.json"
MOD_MODULE = "out/lib/rogue-mod-weight-v1.js"
MOD_FIELDS = ("enabled", "tier4_factor", "natural_share_cap", "max_mod_per_offer")
POOL_ROLES = ("rules", "tier_table", "soul_catalog", "pool_overlay", "pool_policy", "mod_weight")
POLICY_FIELDS = {
    "characters": ("enabled", "starter_eligible", "min_act"),
    "weapons": ("enabled", "starter_eligible", "min_act", "tier_override", "soul_extractable"),
    "souls": ("enabled", "min_act"),
}
ENTRIES = ("start", "battle", "shop", "reroll")


@dataclass(frozen=True)
class PreviewEngines:
    quickjs: object
    bundle_for_inputs: object
    case_for_request: object = None
    node_runner: object = node.run


def require_mod(target):
    if MOD_MODULE not in target.files or target.pin["data_files"].get("mod_weight") != MOD_CONFIG:
        raise InputError("MOD_WEIGHT_UNAVAILABLE", "/data/effective_inputs/mod_weight")


def pool_context(workspace, target):
    values = check_workspace_target(workspace, target)
    require_mod(target)
    mod = values["mod_weight"]
    validate_mod(mod)
    return {
        "revision": workspace["revision"],
        "identity": target.pin["identity"],
        "fields": [row for row in field_matrix(target) if row["domain"] == "pools"],
        "mod_weight": {key: mod[key] for key in MOD_FIELDS},
        "mod_weight_sha256": target.pin["effective_data_sha256"]["mod_weight"],
    }


def validate_mod(value):
    def fraction(key):
        v = value.get(key)
        return type(v) in (int, float) and 0 <= v <= 1 and math.isfinite(v)

    if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise InputError("MOD_WEIGHT_CONFIG_INVALID", "/data/effective_inputs/mod_weight/schema_version")
    checks = {
        "enabled": type(value.get("enabled")) is bool,
        "tier4_factor": fraction("tier4_factor"),
        "natural_share_cap": fraction("natural_share_cap"),
        "max_mod_per_offer": type(value.get("max_mod_per_offer")) is int and 0 <= value["max_mod_per_offer"] <= 3,
    }
    for field, valid in checks.items():
        if not valid:
            raise InputError("MOD_WEIGHT_CONFIG_INVALID", f"/data/effective_inputs/mod_weight/{field}")


def locked_catalog(workspace, target, kind):
    """Catalog metadata from C01. Per-source offer weights come from preview()."""
    data = check_workspace_target(workspace, target)
    master = catalog.Master(None, None, data.get("tier_table"), data.get("soul_catalog"))
    policy = data.get("pool_policy", {}).get("policy", {})
    rules = data.get("rules", {})
    if kind == "character":
        items = catalog.character_pool(master, rules, data.get("pool_overlay", {}), policy)
        source = master.characters() + master.excluded_characters()
        traits = {str(row.get("id")): row.get("tag_profiles", []) for row in source}
        for item in items:
            item["tag_profiles"] = traits.get(item["id"], [])
    elif kind == "weapon":
        items = catalog.weapon_pool(master, rules, policy)
    else:
        items = catalog.soul_pool(master, policy)
    for item in items:
        row = item["policy"]
        if row.get("enabled") is False:
            item.update(in_pool=False, excluded_reason="规则草稿禁用")
        if kind != "character":
            item["min_act"] = row.get("min_act", 1) if item["in_pool"] else None
        if kind == "weapon":
            tier = row.get("tier_override", item["source_tier"])
            item["effective_tier"] = tier if item["in_pool"] else None
            item["tier_name"] = catalog.WEAPON_TIER_NAMES.get(tier)
            item["starter_eligible"] = (item["in_pool"] and tier in (1, 2) and item["min_act"] == 1
                                        and row.get("starter_eligible") is not False)
            prices = rules.get("shop", {}).get("weapon_prices", {})
            item["shop_price"] = prices.get(str(tier)) if item["in_pool"] else None
            if row.get("soul_extractable") is False:
                item["soul_excluded_reason"] = "规则草稿禁用提取"
        if kind == "character" and not (item["in_pool"] and item["min_act"] == 1):
            item["starter_eligible"] = False
    return items


def edit_mod(workspace, target, patch):
    """Update only the four target-recognized settings in the current batch."""
    require_mod(target)
    values = check_workspace_target(workspace, target)
    if not isinstance(patch, dict) or not patch or set(patch) - set(MOD_FIELDS):
        raise InputError("INVALID_MOD_WEIGHT_PATCH", "/data/effective_inputs/mod_weight")
    field = next(row for row in field_matrix(target) if row["group"] == "pools.mod_weight")
    if field["status"] != "verified":
        raise InputError("POOL_FIELD_UNVERIFIED", "/data/effective_inputs/mod_weight")
    validate_mod(values["mod_weight"])
    new = {**values["mod_weight"], **patch}
    validate_mod(new)
    values["mod_weight"] = new
    return {"fields": sorted(patch)}


def _vfs_pool_hashes(bundle, keys):
    """Verify exact VFS members, including the MOD config consumed by require()."""
    try:
        raw = gzip.decompress(bundle.vfs_gzip)
        if raw[:8] != b"WFVFS1\0\0":
            raise ValueError("header")
        count, = struct.unpack_from("<I", raw, 8)
        i = 12
        pending = {key.encode("utf-8"): key for key in keys}
        digests = {}
        for _ in range(count):
            size, = struct.unpack_from("<I", raw, i)
            i += 4
            key = pending.get(raw[i:i + size])
            i += size
            size, = struct.unpack_from("<I", raw, i)
            i += 4
            if i + size > len(raw):
                raise ValueError("entry size")
            if key is not None:
                if key in digests:
                    raise ValueError("duplicate pool input")
                digests[key] = jsonio.sha256(raw[i:i + size])
            i += size
        if i != len(raw):
            raise ValueError("trailing bytes")
    except (EOFError, OSError, ValueError, struct.error) as error:
        raise InputError("INVALID_POOL_VFS", "/bundle/vfs") from error
    if MOD_CONFIG not in digests:
        raise InputError("MOD_WEIGHT_UNAVAILABLE", f"/bundle/vfs/{MOD_CONFIG}")
    return digests


def preview_request(request):
    if not isinstance(request, dict) or set(request) != {"seed", "element_mode", "seats"}:
        raise InputError("INVALID_POOL_REQUEST", "/request")
    for key, lo, hi in (("seed", 0, 2**32 - 1), ("seats", 1, 3)):
        if type(request[key]) is not int or not lo <= request[key] <= hi:
            raise InputError("INVALID_POOL_REQUEST", f"/request/{key}")
    if request["element_mode"] not in ("fixed", "all"):
        raise InputError("INVALID_POOL_REQUEST", "/request/element_mode")
    return request


def preview_case(*, seed, element_mode, seats):
    op = "pool_walk" if seats == 1 else "room_pool_walk"
    return {"id": f"pool-{seats}-{element_mode}-{seed}", "seed": seed, "now_ms": 1764650000000,
            "pool_trace": True, "steps": [{"op": op, "body": {"seats": seats, "element_mode": element_mode}}]}


def preview(workspace, target, request, engines):
    """Compare baseline and draft with identical C02 seeds, steps and clock."""
    request = preview_request(request)
    loaded = load_rule_target(target)
    data = check_workspace_target(workspace, loaded)
    require_mod(loaded)
    validate_mod(data["mod_weight"])
    inputs = project_loaded_inputs(workspace, loaded)
    base_inputs = {loaded.pin["data_files"][role]: raw for role, raw in loaded.raw_data.items()}
    case = (engines.case_for_request or preview_case)(**request)
    if case.get("seed") != request["seed"]:
        raise InputError("POOL_CASE_SEED_MISMATCH", "/case/seed")
    case = {**case, "pool_trace": True}
    lane = "solo" if request["seats"] == 1 else "room"
    baseline = {**workspace, "data": {**workspace["data"], "effective_inputs": loaded.data}}

    def bundle_for_inputs(**kwargs):
        bundle = engines.bundle_for_inputs(lane=lane, **kwargs)
        if bundle.lane != lane:
            raise InputError("INVALID_LANE", "/bundle/lane", expected=lane, actual=bundle.lane)
        keys = [key for role, key in loaded.pin["data_files"].items() if role in POOL_ROLES]
        digests = _vfs_pool_hashes(bundle, keys)
        for key in keys:
            expected = jsonio.sha256(kwargs["inputs"][key])
            actual = digests.get(key)
            if actual != expected:
                code = "SHA256_MISMATCH" if actual is not None else "MISSING_POOL_INPUT"
                raise InputError(code, f"/bundle/vfs/{key}", expected=expected, actual=actual)
        return bundle

    def compare(document, projected):
        report = compare_draft(document, target, case, engines.quickjs,
                               bundle_for_inputs=bundle_for_inputs, node_runner=engines.node_runner,
                               project_inputs=lambda *_: projected)
        steps = report.pop("steps", [])
        trace = {entry: [] for entry in ENTRIES}
        for index, row in enumerate(steps):
            for item in row.get("pool_trace", []):
                trace[item["entry"]].append({"step": index, "operation": row["op"], **item})
        missing = [entry for entry, rows in trace.items() if not any(row["stage"] == "result" for row in rows)]
        if report["matched"] and missing:
            report["issues"] = [{"code": "POOL_ENTRY_UNOBSERVED", "path": f"/entries/{entry}"} for entry in missing]
            report["matched"] = False
        return {**report, "entries": trace}

    base = compare(baseline, base_inputs)
    draft = compare(workspace, inputs) if inputs != base_inputs else base
    difference = None
    if base["matched"] and draft["matched"] and draft is not base:
        for entry in ENTRIES:
            difference = first_difference(base["entries"][entry], draft["entries"][entry], f"/entries/{entry}")
            if difference is not None:
                break
    return {"request": request, "revision": workspace["revision"], "baseline": base, "draft": draft,
            "first_difference": vars(difference) if difference is not None else None}
