"""Offline stage candidate, native shop catalogs and integrated purchase readback."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import quote

import pytest
import wf_quest_lib as codec

from test_studio_stage_activity import EVENT, SELECTOR, SPEC, activity, assembled_state, legacy_stage, operation, stage_inputs
from test_studio_stage_draft import app, files, send
from test_studio_stage_encounter import INITIAL, base
from wf.boss import schema as s
from wf.boss.scene_server_projection import product
from wf.boss.scene_types import SHOP
from wf.boss.shop_model import ITEM, SERVER_MAP, SERVER_SHOP
from wf.boss.shop_edit import item_reference
from wf.boss.stage_activity import RULE as ACTIVITY_RULE
from wf.boss.stage_activity_economy import SHOP_MAP, SHOP_MIRROR, shop_binding
from wf.boss.stage_draft import StageInputs, StageState, allocation, merge_delta
from wf.boss.stage_rewards import MIRRORS, QUESTS
from wf.boss.stage_shop import compile_stage
from wf.rules.catalog import result
from wf.studio.boss import compile_boss
from wf.studio.boss_dispatch import apply_stage_operation
from wf.studio.server import StudioApp
from wf.tools.weapon.weapon_awaken import encode_atlas
from wf.view.base149 import join

PIDS = ("9000010", "9000011")
ICON = "item/fixture"
SHEET = "item_icon/sprite_sheet"
MAP = SHEET + ".atlas.amf3.deflate"
THUMB = "item_icon/fixture"
START = "2026-01-05 12:00:00"
END = "2026-02-14 12:00:00"
WEAPON = "51001"
OTHER = "901"


def product_row(pid, *, event=EVENT, weapon=False, stock=5, boss=False):
    offset = int(not boss)
    row = ["(None)"] * (50 + offset)
    if boss:
        row[0] = event
    else:
        row[:3] = ["0", event, "0"]
        row[50] = "false"
    for column, value in {6: "fixture", 7: pid, 8: "1", 9: "2", 10: "fixture",
                          12: ICON, 13: "5", 17: "101", 18: "4", 25: START, 26: END,
                          27: "0", 28: str(stock)}.items():
        row[column + offset] = value
    row[32:35] = ["4", WEAPON, "1"] if weapon else ["0", "102", "2"]
    return row


def changes(*entries, kind="advent", **context):
    return {"kind": kind, "products": list(entries), **context}


def write_product(pid, row, action="add"):
    return {"productId": pid, "action": action, "row": join(row)}


def removal(pid):
    return {"productId": pid, "action": "delete"}


@pytest.fixture
def commerce(activity):
    base = activity.source.stage_base
    existing_pid = "7001"
    existing = product_row(existing_pid, event=OTHER)
    base.files[SHOP] = codec.build_node({existing_pid: join(existing)})
    base.files[ITEM] = codec.build_node({
        key: f"fixture,{key},name,item/fixture,{THUMB}" for key in ("101", "102")
    })
    weapon = [""] * 7
    weapon[6] = ICON
    base.files[s.EQUIPMENT] = codec.build_node({WEAPON: join(weapon)})
    base.files.update({ICON + ".png": b"png", SHEET + ".png": b"atlas png",
                       MAP: encode_atlas([{"n": THUMB}])})
    docs = {
        SHOP_MIRROR: {"0": {OTHER: {existing_pid: product(existing, OTHER)}},
                      "11": {"13": {"2": {"unrelated": [1, 2]}}}},
        SHOP_MAP: {existing_pid: {"eventType": 0, "eventId": int(OTHER)}, "2": {"eventType": 11, "eventId": 13}},
        "assets/equipment_ids.json": [int(WEAPON)],
    }
    for target, content in docs.items():
        (activity.server_dir / target).write_text(json.dumps(content, indent=2), encoding="utf-8")
    return activity


def candidate(app):
    state, ids, checks = assembled_state(app)
    apply_stage_operation(state, ids, operation("stage_activity", SPEC), checks)
    return state, ids, checks


def additions():
    return [write_product(pid, product_row(pid, weapon=bool(i), stock=5 + i))
            for i, pid in enumerate(PIDS)]


def test_activity_http_roundtrip_catalog_purchase_identity_and_delete(commerce):
    base_bytes, originals = commerce.source.stage_base.files.copy(), files(commerce.server_dir)
    url = legacy_stage(commerce)
    send(commerce, "POST", url, operation("stage_encounter", {**INITIAL, "cooperative": False}, 1))
    send(commerce, "POST", url, operation("stage_activity", SPEC))
    edit = operation("stage_shop", changes(*additions()), 3)
    preview = send(commerce, "POST", url, edit, query={"preview": ["true"]})
    assert preview["ok"]
    saved = send(commerce, "POST", url, edit)["changeset"]
    send(commerce, "POST", url + "/save", {"expectedRevision": 4})
    reopened = StudioApp(commerce.source, drafts=commerce.ops.store, server_dir=commerce.server_dir)
    read_url = "/" + quote(SELECTOR, safe="")
    expected = {"eventType": 0, "eventId": int(EVENT), "productIds": list(PIDS)}
    assert send(reopened, "GET", read_url + "/activity")["data"]["shop"] == expected
    assert send(reopened, "GET", read_url + "/shops")["data"] == expected
    store = reopened.boss.store
    compiled = compile_boss(commerce.source, store, saved, server_dir=commerce.server_dir)
    assert compiled == compile_boss(commerce.source, store, store.load(SELECTOR), server_dir=commerce.server_dir)
    table = codec.parse_node(compiled["client"][SHOP])
    catalog, index = (json.loads(compiled["servers"][target]) for target in (SHOP_MIRROR, SHOP_MAP))
    assert set(catalog["0"][EVENT]) == set(PIDS)
    for pid in PIDS:
        assert catalog["0"][EVENT][pid] == product(s.parse_rows(table[pid])[0], EVENT)
        assert index[pid] == {"eventType": 0, "eventId": int(EVENT)}
    assert catalog["0"][OTHER] == json.loads(originals[Path(SHOP_MIRROR)])["0"][OTHER]
    assert table["7001"] == codec.parse_node(base_bytes[SHOP])["7001"]
    assert json.loads(compiled["servers"][SHOP_MIRROR])["11"] == {"13": {"2": {"unrelated": [1, 2]}}}

    changed = write_product(PIDS[1], product_row(PIDS[1], weapon=True, stock=9), "edit")
    saved = send(reopened, "POST", url, operation("stage_shop", changes(removal(PIDS[0]), changed), 4))["changeset"]
    compiled = compile_boss(commerce.source, store, saved, server_dir=commerce.server_dir)
    assert PIDS[0] not in codec.parse_node(compiled["client"][SHOP])
    assert PIDS[0] not in json.loads(compiled["servers"][SHOP_MAP])
    assert set(json.loads(compiled["servers"][SHOP_MIRROR])["0"][EVENT]) == {PIDS[1]}
    assert json.loads(compiled["servers"][SHOP_MIRROR])["0"][EVENT][PIDS[1]]["stock"] == 9
    assert send(reopened, "GET", read_url + "/shops")["data"]["productIds"] == [PIDS[1]]
    assert commerce.source.stage_base.files == base_bytes
    assert files(commerce.server_dir) == originals


@pytest.mark.parametrize(("column", "value", "message"), [
    (1, OTHER, "分类不一致"), (2, "11", "分类不一致"), (9, "2", "单阶段"),
    (13, "item/not_loaded", "missing icon"), (18, "404", "type=0, id=404"),
    (19, "0", "单价"), (19, "1_000", "单价"), (27, START, "开放区间"), (29, "2147483648", "越界"),
    (29, "0", "库存限购"), (30, "4", "低于总库存"),
    (33, "9999", "type=1, id=9999"), (34, "0", "商品奖励数量"),
    (50, "true", "仅持有一件"),
])
def test_invalid_product_rejects_entire_batch(commerce, column, value, message):
    state, ids, checks = candidate(commerce)
    row = product_row(PIDS[1], weapon=True)
    row[column] = value
    spec = changes(additions()[0], write_product(PIDS[1], row))
    before, mirrors = deepcopy(state.client), deepcopy(state.servers)
    delta = compile_stage(stage_inputs(state, checks), ids, spec)
    assert delta.checks[0]["blocking"] and message in delta.checks[0]["message"]
    assert not (delta.tables or delta.servers)
    merge_delta(state, ids, delta)
    assert state.client == before and state.servers == mirrors


@pytest.mark.parametrize(("thumb", "atlas", "png", "code"), [
    ("(None)", THUMB, True, "C4208"),
    (THUMB, "item_icon/other", True, "C8004"),
    (THUMB, THUMB, False, "C8004"),
])
def test_c8004_requires_actual_loaded_atlas_member(commerce, thumb, atlas, png, code):
    base = commerce.source.stage_base
    items = codec.parse_node(base.files[ITEM])
    items["102"] = f"fixture,102,name,item/fixture,{thumb}"
    base.files[ITEM] = codec.build_node(items)
    base.files[MAP] = encode_atlas([{"n": atlas}])
    base.files[THUMB + ".png"] = b"loose png"
    if not png:
        del base.files[SHEET + ".png"]
    state, ids, checks = candidate(commerce)
    delta = compile_stage(stage_inputs(state, checks), ids, changes(additions()[0]))
    assert delta.checks[0]["blocking"] and code in delta.checks[0]["message"]


@pytest.mark.parametrize("source", ["base", "batch", "extension", "other-shop", "reserved", "bundled", "deleted"])
def test_product_collision_accounts_for_each_owner(commerce, source):
    state, ids, checks = candidate(commerce)
    entries, pid = additions(), PIDS[0]
    if source in ("extension", "other-shop"):
        target = ("event_item_shop_id_map_rank_p5b" if source == "extension" else "treasure_shop")
        (commerce.server_dir / f"assets/{target}.json").write_text(json.dumps({pid: {}}), encoding="utf-8")
    elif source == "base":
        entries = [write_product("7001", product_row("7001"))]
    elif source == "batch":
        entries = [entries[0], entries[0]]
    elif source == "deleted":
        for rev, values in [(3, entries), (4, [removal(pid)])]:
            apply_stage_operation(state, ids, operation("stage_shop", changes(*values), rev), checks)
    inputs = StageInputs(state.raw, state.readonly_table, state.server, tuple(checks),
                         occupied=lambda logical, key: source == "bundled" and (logical, key) == (SHOP, pid),
                         reserved_products=frozenset({pid}) if source == "reserved" else frozenset())
    delta = compile_stage(inputs, ids, changes(*entries))
    assert delta.checks[0]["blocking"] and "商品 ID" in delta.checks[0]["message"]
    assert not (delta.tables or delta.servers)


def test_new_boss_coin_category_links_native_node_and_purchase_map(commerce):
    stage_base = commerce.source.stage_base
    state, ids, checks = assembled_state(commerce)
    path, category = ("1", "12", "5"), "8022"
    native = ["(None)"] * 110
    native[0], native[109] = ids["quest"], ids["fieldData"]
    key = QUESTS["boss_battle"]
    stage_base.files[key] = codec.build_node({"1": {"12": {"5": join(native)}}})
    stage_base.files[s.NODE] = codec.build_node({"1": {"12": join(["(None)"] * 11)}})
    for target, content in ((MIRRORS["boss_battle"], {ids["quest"]: {}}), (SERVER_MAP, {}), (SERVER_SHOP, {})):
        (commerce.server_dir / target).write_text(json.dumps(content), encoding="utf-8")
    category_row = join(["test", "1", "(None)", "2", *path, ids["quest"], "(None)",
                         ICON, ICON, "", "false"])
    entries = [write_product(pid, product_row(pid, event=category, boss=True)) for pid in PIDS]
    context = {"kind": "boss_battle", "categoryId": category, "questPath": list(path)}
    apply_stage_operation(state, ids, operation("stage_shop", changes(*entries, categoryRow=category_row, **context)), checks)
    assert state.readonly_table(s.SHOP_CATEGORY)[category] == category_row
    assert s.parse_rows(state.readonly_table(s.NODE)["1"]["12"])[0][6] == category
    assert set(state.server(SERVER_SHOP)[category]) == set(PIDS)
    assert state.server(SERVER_MAP) == dict.fromkeys(PIDS, int(category))
    apply_stage_operation(state, ids, operation("stage_shop", changes(removal(PIDS[0]), **context)), checks)
    assert set(state.server(SERVER_SHOP)[category]) == {PIDS[1]}
    assert state.server(SERVER_MAP) == {PIDS[1]: int(category)}


def test_deletion_refuses_cross_catalog_duplicate(commerce):
    target = commerce.server_dir / SHOP_MIRROR
    docs = json.loads(target.read_bytes())
    row = product_row(PIDS[0])
    docs["0"][EVENT] = {PIDS[0]: product(row, EVENT)}
    docs["0"][OTHER][PIDS[0]] = product(row, EVENT)
    target.write_text(json.dumps(docs), encoding="utf-8")
    index = commerce.server_dir / SHOP_MAP
    owners = json.loads(index.read_bytes())
    owners[PIDS[0]] = {"eventType": 0, "eventId": int(EVENT)}
    index.write_text(json.dumps(owners), encoding="utf-8")
    base = commerce.source.stage_base
    base.files[SHOP] = codec.build_node({**codec.parse_node(base.files[SHOP]), PIDS[0]: join(row)})
    state, ids, checks = candidate(commerce)
    delta = compile_stage(stage_inputs(state, checks), ids, changes(removal(PIDS[0])))
    assert delta.checks[0]["blocking"] and "多个服务端分类" in delta.checks[0]["message"]
    assert not (delta.tables or delta.servers)


def test_offline_server_shop_resolves_catalog_and_checks_purchase_limits(commerce):
    root = os.environ.get("WF_STAGE_SHOP_SERVER")
    if not root:
        pytest.skip("set WF_STAGE_SHOP_SERVER to the read-only integrated server tree")
    state, ids, checks = candidate(commerce)
    apply_stage_operation(state, ids, operation("stage_shop", changes(*additions())), checks)
    original = {target: state.server(target) for target in (SHOP_MIRROR, SHOP_MAP)}
    apply_stage_operation(state, ids, operation("stage_shop", changes(removal(PIDS[0]))), checks)
    deleted = {target: state.server(target) for target in (SHOP_MIRROR, SHOP_MAP)}
    script = Path(__file__).with_name("stage_shop_resolver.cjs")
    run = subprocess.run(["node", str(script), root], input=json.dumps({
        "event": EVENT, "ids": PIDS, "start": START, "end": END, "original": original, "deleted": deleted,
    }), encoding="utf-8", capture_output=True, timeout=20)
    assert run.returncode == 0, run.stdout + run.stderr


def test_effective_unity_shop_real_atlas_and_readonly_catalog():
    root = os.environ.get("WF_STAGE_SHOP_SERVER")
    repo = os.environ.get("WF_STAGE_SHOP_UNITY_REPO")
    if not root or not repo:
        pytest.skip("set WF_STAGE_SHOP_SERVER and WF_STAGE_SHOP_UNITY_REPO for real shop readback")
    from wf.studio.devrun import DevRunConfig
    from wf.studio.devrun_base import open_unity_base

    event = "200021"
    ids = allocation("200021010")
    with open_unity_base(DevRunConfig(repo=Path(repo)), version="shop-probe") as unity:
        state = StageState(unity, server_dir=root)
        binding = shop_binding(stage_inputs(state, []), event)
        donor_ids = ("10001477", "10001478")
        assert set(donor_ids).issubset(binding["productIds"])
        checks = [result(ACTIVITY_RULE, "满足", "existing Advent shop", questId=ids["quest"],
                         shop=binding, eventId=event)]
        before = state.raw(SHOP)
        initial_catalog = state.server(SHOP_MIRROR)
        rows = codec.parse_node(before)
        entries = []
        for pid, donor in zip(("910000001", "910000002"), donor_ids):
            row = s.parse_rows(rows[donor])[0]
            row[8] = pid
            assert item_reference(state, row[18], require_thumbnail=True) == "item_icon/sprite_sheet"
            assert item_reference(state, row[33], require_thumbnail=True) == "item/sprite_sheet"
            entries.append(write_product(pid, row))
        delta = compile_stage(stage_inputs(state, checks), ids, changes(*entries))
        assert not delta.checks[0]["blocking"], delta.checks
        merge_delta(state, ids, delta)
        result_binding = shop_binding(stage_inputs(state, checks), event)
        assert set(result_binding["productIds"]) == set(binding["productIds"]) | {"910000001", "910000002"}
        catalog = state.server(SHOP_MIRROR)["0"][event]
        for entry in entries:
            assert catalog[entry["productId"]] == product(s.parse_rows(entry["row"])[0], event)
        assert unity.read(SHOP) == before
        assert json.loads((Path(root) / SHOP_MIRROR).read_bytes()) == initial_catalog
