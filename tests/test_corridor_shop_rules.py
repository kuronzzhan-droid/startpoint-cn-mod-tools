"""C08 draft handoff and real C02 economy witnesses."""
from dataclasses import replace
import gzip
import json
import os
import struct
from pathlib import Path

import pytest

from tests import corridor_fixtures
from tests.test_corridor_pool_rules import pack
from tests.test_corridor_source_map import _write_lock
from wf.studio.corridor import jsonio, pool_rules
from wf.studio.corridor.layout import CorridorConfig, RuleTarget
from wf.studio.corridor.oracle import compare_case
from wf.studio.corridor.routes import CorridorService
from wf.studio.corridor.runner.inputs import LockedBundle, read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs
from wf.studio.corridor.source_fields import CONSUMERS
from wf.studio.corridor.source_map import field_matrix, project_effective_inputs
from wf.studio.corridor.store import ConflictError, StoreError

REQUEST = {"seed": 2654435761, "element_mode": "fixed", "seats": 1}
RULES = "assets/rogue_corridor_v1.json"
POLICY = "assets/rogue_pool_policy.json"
RELICS = "out/lib/rogue-relic-config-v6.json"
R9 = "out/lib/rogue-r9-config-v1.json"
WITNESS = Path(__file__).parent / "corridor_cases/shop/witness.cjs"


def target_for(tmp, cfg, *, unverified=None):
    paths = {"rules": RULES, "pool_policy": POLICY, "relics_v6": RELICS, "r9": R9,
             "tier_table": "data/tier_table.json", "soul_catalog": "data/rules_v3_metadata.json"}
    raw = {
        "rules": (cfg.proto_server / "src" / "rogue_corridor_v1.json").read_bytes(),
        "pool_policy": b'{"schema_version":1,"policy":{"shop":{"service_overrides":{"refresh":{"notes":"keep"}}}}}',
        "tier_table": (cfg.data_dir / "tier_table.json").read_bytes(),
        "soul_catalog": (cfg.data_dir / "rules_v3_metadata.json").read_bytes(),
        "relics_v6": b'{"economy":{"relic_prices":{"common":150},"supply_prices":{"rare":90},"duplicate_markup_bps":2200,"refresh_base":"30","slot_base":"100"},"relics":[{"relic_id":"C01","rarity":"common"},{"relic_id":"S01","rarity":"shop"}]}',
        "r9": b'{"duplicate_markup_bps":2500}',
    }
    fields = [row for row in field_matrix() if row["domain"] == "shop"]
    all_bytes = {paths[key]: value for key, value in raw.items()}
    for row in fields:
        name = row["consumers"]["node"]["reader"].split("::")[0]
        all_bytes[name] = b"'use strict';\n"
    root = tmp / "reviewed"
    for name, content in all_bytes.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    source = RuleTarget(tmp / "lock.json", tmp / "target.json", lambda key: root / key)
    _write_lock(source, files={key: jsonio.sha256(data) for key, data in all_bytes.items()}, metadata={
        "schema_version": 1, "profile": "trial_preview", "content_version": "sha256:" + "a" * 64,
        "compiler_version": "fixture", "data_files": paths,
        "consumers": {name: {"package_id": name, "package_sha256": "b" * 64, "flags": {}, "capabilities": [],
                             "verified_fields": [row["id"] for row in fields if row["id"] != unverified]}
                      for name in CONSUMERS},
    })
    return source


class Collector:
    def __init__(self, modify):
        self.modify = modify
        self.calls = []

    def bundle(self, *, lane, revision, rule_target, inputs):
        price = json.loads(inputs[RULES].decode("utf-8-sig"))["shop"]["refresh_price"]
        self.calls.append((lane, revision, price))
        return LockedBundle(lane, "1" * 64, rule_target["rules_id"],
                            {key: rule_target[key] for key in ("profile", "content_version")} | {"flags": {}},
                            str(price).encode(), pack(self.modify(inputs)))

    def run(self, bundle, case):
        step = case["steps"][0]
        visits = [{"seat": seat, "node": 5, "before": {"quote": int(bundle.source_gzip)}}
                  for seat in range(step["body"]["seats"])]
        return {"identity": bundle.identity, "steps": [{"op": step["op"], "value": {"coverage": {"shops": visits}}}]}


def service(tmp_path, *, unverified=None, modify=lambda x: x):
    paths = corridor_fixtures.build(tmp_path / "legacy")
    cfg = CorridorConfig(paths["data"], paths["proto"], tmp_path / "drafts")
    target = target_for(tmp_path, cfg, unverified=unverified)
    collector = Collector(modify)
    engines = pool_rules.PreviewEngines(collector, collector.bundle, node_runner=collector.run)
    svc = CorridorService(None, cfg, rule_target=target, pool_engines=engines)
    svc.import_source({}, {"revision": None})
    return svc, target, collector


def apply(svc, *commands):
    return svc.commands({}, {"revision": svc.workspace()["revision"], "commands": list(commands)})


def setting(role, path, value):
    return {"op": "shop.set", "role": role, "path": path, "value": value}


def test_atomic_revision_roundtrip_and_effective_inputs(tmp_path):
    svc, target, _ = service(tmp_path)
    start = svc.workspace()
    apply(svc, {"op": "rules.set", "path": "/shop/refresh_price", "value": 51},
          setting("relics_v6", "/economy/supply_prices/rare", 123),
          setting("relics_v6", "/economy/slot_base", "110"),
          setting("r9", "/duplicate_markup_bps", 2750),
          {"op": "shop.override", "kind": "service", "id": "refresh", "price_override": 41, "enabled": False})
    current = svc.workspace()
    assert current["revision"] == start["revision"] + 1
    assert current["data"]["rules"] == start["data"]["rules"] and current["policy"] == start["policy"]
    projected = project_effective_inputs(current, target)
    assert json.loads(projected[RULES].decode("utf-8-sig"))["shop"]["refresh_price"] == 51
    assert json.loads(projected[RELICS])["economy"]["supply_prices"]["rare"] == 123
    assert json.loads(projected[RELICS])["economy"]["slot_base"] == "110"
    assert json.loads(projected[R9])["duplicate_markup_bps"] == 2750
    assert json.loads(projected[POLICY])["policy"]["shop"]["service_overrides"]["refresh"] == {
        "notes": "keep", "price_override": 41, "enabled": False}
    with pytest.raises(ConflictError):
        svc.commands({}, {"revision": start["revision"], "commands": [setting("rules", "/shop/refresh_price", 3)]})
    context = svc.shop_context({})
    assert context["revision"] == current["revision"] and context["preview_available"]
    apply(svc, {"op": "shop.override", "kind": "service", "id": "refresh", "price_override": None})
    assert json.loads(project_effective_inputs(svc.workspace(), target)[POLICY])["policy"]["shop"]["service_overrides"]["refresh"] == {
        "notes": "keep", "enabled": False}


@pytest.mark.parametrize("invalid,code", [
    (setting("rules", "/shop/characters", -1), "INVALID_SHOP_VALUE"),
    (setting("rules", "/shop/relic_prices/common", 50), "SHOP_FIELD_UNVERIFIED"),
    (setting("relics_v6", "/economy/slot_base", "01"), "INVALID_SHOP_VALUE"),
    (setting("relics_v6", "/economy/duplicate_markup_bps", 100), "SHOP_FIELD_UNVERIFIED"),
    (setting("relics_v6", "/economy/refresh_base", "40"), "INVALID_SHOP_FIELD"),
    ({"op": "shop.override", "kind": "relic", "id": "C01", "price_override": 30}, "SHOP_FIELD_UNVERIFIED"),
    ({"op": "shop.override", "kind": "relic", "id": "S01", "enabled": False}, "SHOP_FIELD_UNVERIFIED"),
    ({"op": "shop.override", "kind": "service", "id": "sell_character", "enabled": True}, "SHOP_ITEM_UNAVAILABLE"),
    ({"op": "shop.override", "kind": "weapon", "id": "999999", "enabled": False}, "SHOP_ITEM_UNAVAILABLE"),
])
def test_invalid_batch_leaves_previous_revision_unchanged(tmp_path, invalid, code):
    svc, _, _ = service(tmp_path)
    base = svc.workspace()
    with pytest.raises(StoreError, match=code):
        apply(svc, setting("rules", "/shop/refresh_price", 51), invalid)
    assert svc.workspace() == base


def test_target_unverified_override_cannot_write(tmp_path):
    svc, _, _ = service(tmp_path, unverified="shop.overrides#/policy/shop/service_overrides/*/enabled")
    with pytest.raises(StoreError, match="SHOP_FIELD_UNVERIFIED"):
        apply(svc, {"op": "shop.override", "kind": "service", "id": "refresh", "enabled": False})


@pytest.mark.parametrize("seats", [1, 2, 3])
def test_preview_uses_same_revision_exact_projected_vfs_and_is_read_only(tmp_path, seats):
    svc, _, collector = service(tmp_path)
    revision = svc.workspace()["revision"]
    body = {**REQUEST, "seats": seats, "revision": revision}
    before = svc.shop_preview({}, body)
    assert before["baseline"] == before["draft"] and before["first_difference"] is None
    assert len(collector.calls) == 1
    apply(svc, setting("rules", "/shop/refresh_price", 51))
    draft = svc.workspace()
    with pytest.raises(ConflictError):
        svc.shop_preview({}, body)
    result = svc.shop_preview({}, {**body, "revision": draft["revision"]})
    assert result["first_difference"]["path"] == "/shops/0/before/quote"
    assert {row["seat"] for row in result["draft"]["shops"]} == set(range(seats))
    assert all(row[:2] == ("solo" if seats == 1 else "room", draft["revision"]) for row in collector.calls[1:])
    assert svc.workspace() == draft


@pytest.mark.parametrize("change,code", [
    (lambda inputs: {**inputs, RELICS: b"{}"}, "SHA256_MISMATCH"),
    (lambda inputs: {key: value for key, value in inputs.items() if key != POLICY}, "MISSING_SHOP_INPUT"),
])
def test_preview_rejects_stale_or_missing_vfs(tmp_path, change, code):
    svc, _, _ = service(tmp_path, modify=change)
    report = svc.shop_preview({}, {**REQUEST, "revision": svc.workspace()["revision"]})
    assert report["issue"]["code"] == code


def test_preview_rejects_a_bundle_for_another_content_version(tmp_path):
    svc, _, collector = service(tmp_path)
    supplied = collector.bundle
    collector.bundle = lambda **kw: replace(supplied(**kw), identity={"content_version": "other"})
    svc._pool_engines = replace(svc._pool_engines, bundle_for_inputs=collector.bundle)
    report = svc.shop_preview({}, {**REQUEST, "revision": svc.workspace()["revision"]})
    assert report["issue"]["path"] == "/identity/content_version"


@pytest.fixture(scope="module")
def engines():
    path = os.getenv("WF_CORRIDOR_ORACLE_LOCK")
    if not path:
        pytest.skip("WF_CORRIDOR_ORACLE_LOCK must pin the candidate manifests and PC QuickJS DLL")
    lock = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return {lane: read_bundle(lane=lane, **lock[lane]) for lane in ("solo", "room")}, QuickJs(**lock["quickjs"])


@pytest.mark.parametrize(("seats", "mode"), [(1, "fixed"), (2, "fixed"), (3, "all")])
def test_locked_candidate_shop_stock_prices_and_refresh_against_same_seed(engines, seats, mode):
    bundles, quickjs = engines
    lane = "solo" if seats == 1 else "room"
    bundle = bundles[lane]
    request = {**REQUEST, "element_mode": mode, "seats": seats}
    step = {"op": "shop_walk" if seats == 1 else "room_shop_walk", "body": request}
    case = {"id": "shop-repeat", "seed": request["seed"], "now_ms": 1764650000000, "shop_trace": True,
            "steps": [step, step]}
    report = compare_case(bundle, case, quickjs)
    assert report["matched"], {key: value for key, value in report.items() if key != "steps"}
    first, second = report["steps"]
    visits = first["value"]["coverage"]["shops"]
    assert visits == second["value"]["coverage"]["shops"]
    assert [row["seat"] for row in visits] == list(range(seats))
    assert len({row["node"] for row in visits}) == 1
    for row in visits:
        shelf, refresh = row["before"], row["refresh"][0]
        assert shelf["stock"] and all(item["price"] >= 0 for item in shelf["stock"] if item["price"] is not None)
        for item in shelf["stock"]:
            if item["modes"]:
                assert ("solo" if seats == 1 else "coop") in item["modes"]
        assert "sell_character" not in shelf["services"]
        assert refresh["error"] is None and refresh["charged"] == shelf["gold"] - refresh["shelf"]["gold"]
        assert refresh["shelf"]["refresh_count"] == shelf["refresh_count"] + 1
    if seats > 1:
        assert first["c1"] == second["c1"] and len(first["c1"]) > 1


@pytest.mark.parametrize("lane", ["solo", "room"])
def test_candidate_economy_witness_in_both_engines(engines, lane):
    bundles, quickjs = engines
    product = bundles[lane]
    adapter = b"""
const shopPrior = globalThis.__wf_dispatch;
globalThis.__wf_dispatch = (op, raw) => {
  if (op !== 'c08_witness' && op !== 'room_c08_witness') return shopPrior(op, raw);
  const load = globalThis.__wf_internal.makeRequire('/wf/out/lib');
  return JSON.stringify({shop: shopWitness(load), ...(op.startsWith('room_') ?
    {rooms: [roomReveal(load, 2), roomReveal(load, 3)]} : {})});
};
"""
    bundle = replace(product, source_gzip=gzip.compress(gzip.decompress(product.source_gzip) + b"\n" +
                                                        WITNESS.read_bytes() + adapter, mtime=0))
    case = {"id": "shop-witness", "seed": 606, "now_ms": 1764650000000,
            "steps": [{"op": "room_c08_witness" if lane == "room" else "c08_witness"}]}
    result = compare_case(bundle, case, quickjs)
    assert result["matched"], {key: value for key, value in result.items() if key != "steps"}
    value = result["steps"][0]["value"]
    economy = value["shop"]
    assert economy["duplicates"] == [150, 188, 225]
    assert economy["discounts"]["halfAndCoupon"] == 79
    assert economy["result"]["stale"] == "STALE_REVISION"
    assert economy["result"]["repeated"] == "SOLD_OUT"
    assert economy["sale"] == "SALE_DISABLED"
    assert economy["camp"]["error"] == "SR006_CLEANSE_SHOP_ONLY"
    assert economy["cleanse"]["removed"]
    assert economy["reveal"]["acts"] == [2]
    if lane == "room":
        for seats, room in enumerate(value["rooms"], 2):
            assert room["used"] and not room["repeated"]
            assert room["rows"] == [{"acts": [2], "owned": 0, "revision": rev}
                                    for rev in (5, *([6] * (seats - 1)))]


def test_candidate_same_seed_with_edited_sr006_config_reads_new_prices(engines):
    bundles, quickjs = engines
    bundle = bundles["solo"]
    vfs = memoryview(gzip.decompress(bundle.vfs_gzip))
    count, = struct.unpack_from("<I", vfs, 8)
    offset = 12

    def field():
        nonlocal offset
        size, = struct.unpack_from("<I", vfs, offset)
        offset += 4
        raw = vfs[offset:offset + size]
        offset += size
        return raw

    members = {}
    for _ in range(count):
        key = bytes(field()).decode("utf-8")
        members[key] = field()
    assert offset == len(vfs) and len(members) == count
    config = json.loads(bytes(members[RELICS]))
    config["economy"]["relic_prices"] = {key: value * 2 for key, value in config["economy"]["relic_prices"].items()}
    replacement = pack({**members, RELICS: jsonio.canonical(config).encode("utf-8")})
    case = {"id": "shop-edited-prices", "seed": REQUEST["seed"], "now_ms": 1764650000000,
            "shop_trace": True, "steps": [{"op": "shop_walk", "body": REQUEST}]}

    def stock(product):
        result = compare_case(product, case, quickjs)
        assert result["matched"], {key: value for key, value in result.items() if key != "steps"}
        return result["steps"][0]["value"]["coverage"]["shops"][0]["before"]["stock"]

    original = stock(bundle)
    updated = stock(replace(bundle, vfs_gzip=replacement))
    assert [(i["slot"], i["type"], i["id"], i["half_price"]) for i in original] == [
        (i["slot"], i["type"], i["id"], i["half_price"]) for i in updated]
    relics = [(a["price"], b["price"]) for a, b in zip(original, updated) if a["type"] == "relic"]
    assert relics and all(new > old for old, new in relics)
    assert [i["price"] for i in original if i["type"] != "relic"] == [
        i["price"] for i in updated if i["type"] != "relic"]
