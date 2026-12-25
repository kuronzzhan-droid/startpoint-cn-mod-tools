"""Advent directory, settlement and commerce with real S01/S02/S05 replay."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import quote

import pytest
import wf_quest_lib as codec

from test_studio_stage_draft import CREATE, EffectiveBase, app, files, send
from test_studio_stage_encounter import INITIAL, base
from test_studio_stage_rewards import (COMMON, RARE_ITEM, native_row)
from wf.boss import schema as s
from wf.boss.scene_server_projection import CLEAR, ITEM, product
from wf.boss.scene_types import AE, AQ, CAS, EVENT_LIST, SHOP
from wf.boss.stage_activity import MIRROR, compile_stage, eligible_difficulties
from wf.boss.stage_activity_economy import CONTINUE_MIRROR, SHOP_MAP, SHOP_MIRROR
from wf.boss.stage_draft import StageInputs, StageState, allocation, merge_delta
from wf.view.base149 import join
from wf.studio.boss import compile_boss
from wf.studio.boss_dispatch import apply_stage_operation, replay_stage
from wf.studio.drafts import new_change_id, now
from wf.studio.server import StudioApp

EVENT, SOURCE, QUEST = "900", "900001", "900006"
SELECTOR = f"stage:{QUEST}"
PATH = (EVENT, "6")
SPEC = {"eventId": EVENT, "sourceTier": "1", "name": "New solo difficulty",
        "availableFrom": "2026-01-04 00:00:00"}


def set_cells(values, updates):
    for column, value in updates.items():
        values[column] = value
    return values


def operation(name, spec, revision=2):
    return {"operation": name, "spec": spec, "expectedRevision": revision}


@pytest.fixture
def activity(app, base):
    base.version = EffectiveBase.version
    app.source.stage_base = base
    event = set_cells([""] * 27, {0: "existing_advent", 24: "2026-01-03 00:00:00",
                                   25: "2026-02-10 00:00:00", 26: "(None)"})
    source = set_cells(native_row("advent"), {0: SOURCE, 4: "7", 76: "349", 77: "8", 125: "2"})
    other = set_cells(source.copy(), {0: "900002", 53: "2"})
    products = {}
    for pid, stock in (("7001", "5"), ("7002", "8")):
        products[pid] = set_cells([""] * 51, {0: "0", 1: EVENT, 18: "101", 19: "4",
            26: "2026-01-01 00:00:00", 27: "2026-03-01 00:00:00", 29: stock,
            32: "0", 33: "102", 34: "2"})
    tables = {
        AE: {EVENT: join(event)}, AQ: {EVENT: {"1": join(source), "2": join(other)}},
        EVENT_LIST: {"19": f"0,{EVENT},17", "20": f"5,{EVENT},18"},
        CAS: {f"continue_cost_{SOURCE}": "101:2", "other": "untouched"},
        SHOP: {pid: join(row) for pid, row in products.items()},
        ITEM: {"101": "known currency", "102": "known item"},
        CLEAR: {"7": "fixture,0,101,5", "8": "fixture,0,102,6"},
    }
    docs = {
        MIRROR: {SOURCE: {"name": "original", "rankPointReward": 1}, "90": {"memo": [1, 2]}},
        SHOP_MIRROR: {"0": {EVENT: {pid: product(row, EVENT) for pid, row in products.items()}}},
        SHOP_MAP: {pid: {"eventType": 0, "eventId": int(EVENT)} for pid in products},
        CONTINUE_MIRROR: {SOURCE: {"item_id": 101, "amount": 2}},
        "assets/item_ids.json": [101, 102],
        "assets/clear_reward.json": {"7": {"type": 0, "id": 101, "count": 5},
                                     "8": {"type": 0, "id": 102, "count": 6}},
    }
    base.files.update({logical: codec.build_node(rows) for logical, rows in tables.items()})
    for target, doc in docs.items():
        (app.server_dir / target).write_text(json.dumps(doc), encoding="utf-8")
    return app


def legacy_stage(app):
    """Pre-segment S01 draft with a native-compatible quest ID."""
    editor = app.boss.editor
    requests = [{**CREATE, "questId": QUEST}]
    state, _, _, _ = replay_stage(app.source.stage_base, SELECTOR, requests,
                                   server_dir=app.server_dir, reserved=editor.store.stage_reservations(SELECTOR))
    editor.store.put_change(SELECTOR, f"boss_stage_{QUEST}", state.version, {
        "id": new_change_id(), "kind": "boss", "title": "stage fixture", "createdAt": now(),
        "target": {"quest": SELECTOR}, "params": {"requests": requests, "inputs": state.snapshot()},
        "files": [], "pending": [], "checks": [],
    })
    return "/drafts/" + quote(SELECTOR, safe="")


def stage_inputs(state, checks):
    return StageInputs(state.raw, state.readonly_table, state.server, tuple(checks))


def assembled_state(app):
    state, ids, checks = StageState(app.source.stage_base, server_dir=app.server_dir), allocation(QUEST), []
    apply_stage_operation(state, ids, operation("stage_encounter", {**INITIAL, "cooperative": False}, 1), checks)
    return state, ids, checks


def compose(app):
    url = legacy_stage(app)
    send(app, "POST", url, operation("stage_encounter", {**INITIAL, "cooperative": False}, 1))
    send(app, "POST", url, operation("stage_activity", SPEC))
    send(app, "POST", url, operation("stage_rewards", {
        "kind": "advent", "questPath": list(PATH), "clearRewardId": "7", "sPlusRewardId": "8",
        "score": {"1": COMMON, "2": f"fixture,1,,,,,{QUEST},1"}, "rare": {"1": RARE_ITEM},
        "rankPointReward": 9,
    }, 3))
    send(app, "POST", url, operation("stage_encounter", {"level": 21, "recommendedElement": 3}, 4))
    send(app, "POST", url + "/save", {"expectedRevision": 5})
    return url


def test_existing_activity_lists_same_id_and_replays_same_revision(activity):
    base_bytes = activity.source.stage_base.files.copy()
    originals = files(activity.server_dir)
    url = compose(activity)
    reopened = StudioApp(activity.source, drafts=activity.ops.store, server_dir=activity.server_dir)
    store = reopened.boss.store
    saved = send(reopened, "GET", url)["changeset"]
    assert saved["savedRevision"] == 5
    value = send(reopened, "GET", "/" + quote(SELECTOR, safe="") + "/activity")["data"]
    assert (value["selector"], value["eventCode"], value["eventListId"]) == (
        "advent_event:900/6", "existing_advent", "19")
    assert (value["questId"], value["category"], value["level"], value["recommendedElement"]) == (QUEST, 7, 21, 3)
    assert value["shop"] == {"eventType": 0, "eventId": 900, "productIds": ["7001", "7002"]}
    assert value["continueCost"] == {"item_id": 101, "amount": 2}
    first = compile_boss(activity.source, store, saved, server_dir=activity.server_dir)
    assert first == compile_boss(activity.source, store, store.load(SELECTOR), server_dir=activity.server_dir)
    draft = codec.parse_node(first["client"][AQ])
    assert codec.parse_node(base_bytes[AQ])[EVENT] == {k: v for k, v in draft[EVENT].items() if k != "6"}
    row = s.parse_rows(draft[EVENT]["6"])[0]
    assert row[0] == QUEST and row[112] == "21" and row[115] == value["fieldData"]
    assert row[4] == "7" and row[76:79] == [QUEST, "8", "3"]
    updated = json.loads(first["servers"][MIRROR])[QUEST]
    assert updated["name"] == SPEC["name"] and updated["rankPointReward"] == 9
    assert (updated["eventId"], updated["scoreRewardGroupId"], updated["element"]) == (900, int(QUEST), 3)
    assert updated["startTime"] == value["window"]["start"]
    assert updated["endTime"] == value["window"]["end"]
    assert SHOP_MIRROR not in first["servers"] and SHOP_MAP not in first["servers"]
    assert AE not in first["client"] and EVENT_LIST not in first["client"]
    assert activity.source.stage_base.files == base_bytes
    assert files(activity.server_dir) == originals


@pytest.mark.parametrize(("at", "expected"), [
    ("2026-01-03 23:59:59", [SOURCE]), ("2026-01-04 00:00:00", [SOURCE, QUEST]),
    ("2026-02-10 00:00:00", []),
])
def test_open_and_closed_event_difficulty_listing(activity, at, expected):
    state, ids, checks = assembled_state(activity)
    apply_stage_operation(state, ids, operation("stage_activity", SPEC), checks)
    assert eligible_difficulties(state.readonly_table, EVENT, at=at) == expected


@pytest.mark.parametrize(("invalid", "message"), [
    ("prefix", "前缀"), ("occupied-leaf", "已占用"), ("occupied-mirror", "已占用"),
    ("missing-mirror", "服务端映射"), ("missing-shop", "服务端映射"),
    ("missing-continue", "续战消耗缺少"), ("missing-list", "目录映射"),
    ("cooperative-donor", "单人战斗叶"), ("disjoint-window", "没有交集"),
])
def test_reject_invalid_activity_without_any_delta(activity, invalid, message):
    state, ids, checks = assembled_state(activity)
    spec = SPEC.copy()
    base = activity.source.stage_base
    if invalid == "prefix":
        spec["eventId"] = "901"
    elif invalid == "occupied-leaf":
        quests = codec.parse_node(base.files[AQ])
        quests[EVENT]["6"] = quests[EVENT]["2"]
        base.files[AQ] = codec.build_node(quests)
    elif invalid == "missing-list":
        base.files[EVENT_LIST] = codec.build_node({"20": f"5,{EVENT},18"})
    elif invalid in {"occupied-mirror", "missing-mirror", "missing-shop", "missing-continue"}:
        target = {"missing-shop": SHOP_MAP, "missing-continue": CONTINUE_MIRROR}.get(invalid, MIRROR)
        (activity.server_dir / target).write_text(json.dumps(
            {SOURCE: {"rankPointReward": 1}, QUEST: {}} if invalid == "occupied-mirror" else {}),
            encoding="utf-8")
    elif invalid == "cooperative-donor":
        spec["sourceTier"] = "2"
    else:
        spec.update(availableFrom="2026-02-11 00:00:00")
    before = deepcopy(state.client), files(activity.server_dir)
    delta = compile_stage(stage_inputs(state, checks), ids, spec)
    assert delta.checks[0]["blocking"] and message in delta.checks[0]["message"], delta.checks
    assert not (delta.tables or delta.servers or delta.resources)
    merge_delta(state, ids, delta)
    assert (state.client, files(activity.server_dir)) == before


def test_new_formal_stage_reports_native_prefix_conflict(activity):
    created = send(activity, "POST", "/drafts", CREATE)
    url = "/drafts/" + quote(created["questId"], safe="")
    send(activity, "POST", url, operation("stage_encounter", {**INITIAL, "cooperative": False}, 1))
    before = files(activity.boss.store.root)
    rejected = send(activity, "POST", url, operation("stage_activity", SPEC),
                    {"preview": ["true"]}, status=400)
    assert any(check["blocking"] and "前缀" in check["message"] for check in rejected["checks"])
    assert files(activity.boss.store.root) == before


def test_current_server_resolves_activity_shop_and_continue(activity):
    root = os.environ.get("WF_STAGE_REWARD_SERVER")
    if root is None:
        pytest.skip("set WF_STAGE_REWARD_SERVER to the read-only integrated server mirror")
    compose(activity)
    candidate = compile_boss(activity.source, activity.boss.store, activity.boss.store.load(SELECTOR),
                             server_dir=activity.server_dir)
    docs = {p.as_posix(): json.loads(raw) for p, raw in files(activity.server_dir).items()}
    docs.update({k: json.loads(raw) for k, raw in candidate["servers"].items()})
    fixture = {"assets": docs, "event": EVENT, "quest": QUEST, "source": SOURCE}
    completed = subprocess.run(["node", "--test-reporter=tap",
                                str(Path(__file__).with_name("stage_activity_resolver.cjs")), root],
                               input=json.dumps(fixture), encoding="utf-8", capture_output=True, timeout=30)
    assert completed.returncode == 0 and "# pass 3" in completed.stdout, completed.stdout + completed.stderr
