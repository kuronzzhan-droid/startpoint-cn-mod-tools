"""Stage reward contracts and isolated readback through the integrated resolver."""
from collections import namedtuple
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from wf.boss import schema as s
from wf.boss.scene_server_projection import CLEAR, ITEM, RARE, SCORE
from wf.boss.scene_types import AE, AQ
from wf.boss.stage_rewards import compile_stage
from wf.boss.edit_state import merge_keys
from wf.view.base149 import join


QID = "900001"
IDS = {"quest": QID, "reward": "900002"}
SCORE_JSON = "assets/score_reward_cnmod.json"
RARE_JSON = "assets/rare_score_reward_cnmod.json"
ADVENT_JSON = "assets/advent_event_quest.json"
PRACTICE_JSON = "assets/practice_quest.json"
PATH = ("900", "1")
COMMON = "fixture,0,0,101,3,100,,"
RARE_LINK = "fixture,1,,,,,900002,1"
RARE_ITEM = "fixture,0,102,2,1,true"
PATCH = {"kind": "advent", "questPath": PATH, "score": {"1": COMMON, "2": RARE_LINK},
         "rare": {"1": RARE_ITEM}, "clearRewardId": "7", "sPlusRewardId": "8",
         "rankPointReward": 9, "characterExpReward": 19, "manaReward": 29, "poolExpReward": 39}


@pytest.fixture(autouse=True)
def stage_protocol(monkeypatch):
    # S05 starts on P5. In the assembled branch the same tests use S01's classes.
    try:
        from wf.boss import stage_draft  # noqa: F401
        return
    except ImportError as exc:
        if exc.name != "wf.boss":
            raise
    module = ModuleType("wf.boss.stage_draft")
    module.TableEdit = namedtuple("TableEdit", "logical path before after")
    module.ServerEdit = namedtuple("ServerEdit", "target key before_sha256 after delete", defaults=(False,))
    module.StageDelta = namedtuple("StageDelta", "tables resources servers checks", defaults=((),) * 4)

    def key_hash(document, key):
        if key in document:
            return hashlib.sha256(json.dumps(document[key], ensure_ascii=False, sort_keys=True,
                                             separators=(",", ":")).encode()).hexdigest()
        return None

    module.server_key_sha256 = key_hash
    monkeypatch.setitem(sys.modules, module.__name__, module)


def native_row(kind, *, start="2026-01-02 00:00:00", end="2026-02-12 00:00:00"):
    row = [""] * 132
    row[:7] = [QID if kind != "practice" else "92", "", "Fixture", "", "(None)", start, end]
    if kind == "advent":
        row[52:54] = ["1", "0"]
        row[76:79] = ["(None)", "(None)", "2"]
        row[90:94] = ["46", "34.5", "25", "15"]
        row[97:103] = ["3", "4", "11", "21", "31", "41"]
    else:
        row[50] = "1"
        row[70:74] = ["0", "(None)", "(None)", "2"]
        row[85:89] = ["46", "34.5", "25", "15"]
        row[94:98] = ["0"] * 4
    return row


@pytest.fixture
def candidate():
    row = native_row("advent")
    row[130] = "keep unmodeled cell"
    event = [""] * 26
    event[24:26] = ["2026-01-03 00:00:00", "2026-02-10 00:00:00"]
    tables = {AQ: {"900": {"1": join(row), "2": "  preserve,other,quest "}},
              AE: {"900": join(event)},
              s.QUEST_TABLES["practice"]: {QID: join(native_row("practice"))},
              s.PRACTICE_FOLDER: {"92": "fixture,thumbnail"},
              ITEM: {"101": "fixture", "102": "fixture"},
              CLEAR: {"7": "fixture,0,101,5", "8": "fixture,0,102,6"},
              SCORE: {"88": {"9": '  "unedited",0,0,1,100,1,,'}},
              RARE: {"88": {"1": "unrelated,0,4,55,1,false"}}}
    server = {ADVENT_JSON: {"88": {"format": ["keep", 2]}, QID: {"memo": {"keep": True}}},
              PRACTICE_JSON: {"1": {"clearRewardId": 1}},
              SCORE_JSON: {"88": [{"unknown": 100}]}, RARE_JSON: {"88": [{"memo": "stay"}]},
              "assets/score_reward.json": {}, "assets/rare_score_reward.json": {},
              "assets/item_ids.json": [101, 102],
              "assets/clear_reward.json": {"7": {"type": 0, "id": 101, "count": 5},
                                          "8": {"type": 0, "id": 102, "count": 6}}}
    return tables, server


def run(candidate, request=PATCH):
    tables, server = candidate
    def read_server(path, *, required=True):
        return server[path] if required else server.get(path, {})

    return compile_stage(SimpleNamespace(table=tables.__getitem__, server=read_server), IDS, request)


def apply(candidate, edits):
    tables, server = deepcopy(candidate)
    for edit in edits.tables:
        parent = s.get_leaf(tables[edit.logical], edit.path[:-1])
        if parent is None:
            parent = tables[edit.logical].setdefault(edit.path[0], {})
        assert parent.get(edit.path[-1]) == edit.before
        if edit.after is None:
            del parent[edit.path[-1]]
        else:
            parent[edit.path[-1]] = edit.after
    for edit in edits.servers:
        if edit.delete:
            del server[edit.target][edit.key]
        else:
            server[edit.target][edit.key] = edit.after
    return tables, server


def test_projection_and_roundtrip_preserve_unrelated_data(candidate):
    snapshot = deepcopy(candidate)
    delta = run(candidate)
    assert delta.checks[0]["blocking"] is False
    assert delta.checks[0]["window"] == {"start": "2026-01-03 00:00:00", "end": "2026-02-10 00:00:00"}
    assert delta.checks[0]["itemIds"] == [101, 102]
    assert delta == run(candidate)
    tables, server = apply(candidate, delta)
    assert candidate == snapshot
    assert tables[SCORE]["88"] == snapshot[0][SCORE]["88"]
    assert tables[RARE]["88"] == snapshot[0][RARE]["88"]
    assert tables[AQ]["900"]["2"] == snapshot[0][AQ]["900"]["2"]
    row = s.parse_rows(tables[AQ]["900"]["1"])[0]
    assert row[5:7] == ["2026-01-02 00:00:00", "2026-02-12 00:00:00"]
    assert row[76:79] == [IDS["reward"], "8", "2"]
    assert row[97:103] == ["3", "4", "9", "19", "29", "39"]
    assert row[130] == "keep unmodeled cell"
    quest = server[ADVENT_JSON][QID]
    assert {key: quest[key] for key in ("element", "aRankTime", "rankPointReward", "poolExpReward")} == {
        "element": 2, "aRankTime": 34500, "rankPointReward": 9, "poolExpReward": 39,
    }
    assert quest["memo"] == {"keep": True}
    for edit in delta.servers:
        base = ('{ "88" : ' + json.dumps(snapshot[1][edit.target]["88"]) +
                (f', "{QID}":' + json.dumps(snapshot[1][edit.target][QID]) if edit.target == ADVENT_JSON else '')
                + ' }\n').encode()
        new = merge_keys(base, {edit.key: edit.after})
        untouched = b'"88" : ' + json.dumps(snapshot[1][edit.target]["88"]).encode()
        assert untouched in new
        assert json.loads(new) == server[edit.target]
    assert not run((tables, server)).tables
    assert not run((tables, server)).servers


@pytest.mark.parametrize(("patch", "message"), [
    ({"score": {"1": COMMON.replace(",101,", ",999,"), "2": RARE_LINK}}, "缺少客户端或服务端登记"),
    ({"score": {"1": COMMON.replace(",3,", ",-3,")}}, "越界数值"),
    ({"rare": None}, "悬空"),
    ({"score": {"1": COMMON}, "rare": {"2": RARE_ITEM}}, "连续编号"),
    ({"clearRewardId": "9"}, "缺少通关奖励 ID"),
    ({"questPath": ["900", "2"]}, "单行原生 CSV"),
    ({"startTime": "2026-01-01"}, "未知字段"),
    ({"manaReward": True}, "非负整数"),
])
def test_rejected_edits_are_atomic(candidate, patch, message):
    snapshot = deepcopy(candidate)
    delta = run(candidate, {**PATCH, **patch})
    assert delta.tables == delta.servers == ()
    assert delta.checks[0]["blocking"] and message in delta.checks[0]["message"]
    assert candidate == snapshot


@pytest.mark.parametrize("edit", [{"score": {"1": COMMON}}, {"clearRewardId": "7"},
                                  {"rankPointReward": 1}, {}])
def test_practice_rejects_economy_and_inherited_server_reward(candidate, edit):
    if not edit:
        candidate[1][PRACTICE_JSON][QID] = {"clearRewardId": 1}
    delta = run(candidate, {"kind": "practice", **edit})
    assert delta.tables == delta.servers == ()
    assert delta.checks[0]["blocking"] and "练习" in delta.checks[0]["message"]


def test_practice_keeps_zero_settlement_and_requires_folder(candidate):
    result = run(candidate, {"kind": "practice"})
    assert not result.checks[0]["blocking"]
    _, server = apply(candidate, result)
    row = server[PRACTICE_JSON][QID]
    assert row["rankPointReward"] == row["characterExpReward"] == row["manaReward"] == row["poolExpReward"] == 0
    assert {"clearRewardId", "sPlusRewardId", "scoreRewardGroupId"}.isdisjoint(row)
    assert server[PRACTICE_JSON]["1"]["clearRewardId"] == 1
    candidate[0][s.PRACTICE_FOLDER].clear()
    assert run(candidate, {"kind": "practice"}).checks[0]["blocking"]


def test_requires_intersection_with_native_event_window(candidate):
    row = native_row("advent", start="2026-04-01 00:00:00", end="2026-04-13 00:00:00")
    candidate[0][AQ]["900"]["1"] = join(row)
    result = run(candidate)
    assert result.checks[0]["blocking"] and "没有交集" in result.checks[0]["message"]


def test_private_revisions_preserve_extra_fields_and_remove_group_atomically(candidate):
    tables, server = apply(candidate, run(candidate))
    server[SCORE_JSON][IDS["reward"]][0]["extra"] = "preserved"
    result = run((tables, server), {**PATCH, "score": {"1": COMMON.replace(",3,", ",10,"), "2": RARE_LINK}})
    _, projected = apply((tables, server), result)
    assert projected[SCORE_JSON][IDS["reward"]][0]["extra"] == "preserved"
    assert projected[SCORE_JSON][IDS["reward"]][0]["count"] == 10
    cleared = {**PATCH, "score": None, "rare": None, "clearRewardId": None, "sPlusRewardId": None}
    final = apply((tables, server), run((tables, server), cleared))
    assert IDS["reward"] not in final[1][SCORE_JSON]
    assert IDS["reward"] not in final[1][RARE_JSON]
    assert "scoreRewardGroupId" not in final[1][ADVENT_JSON][QID]
    assert not run(final, cleared).checks[0]["blocking"]


def test_rejects_score_id_present_in_base_table(candidate):
    candidate[1]["assets/score_reward.json"][IDS["reward"]] = []
    result = run(candidate)
    assert result.tables == result.servers == ()
    assert result.checks[0]["blocking"] and "基础表占用" in result.checks[0]["message"]


def test_rejects_item_missing_only_from_server(candidate):
    candidate[1]["assets/item_ids.json"].remove(102)
    result = run(candidate)
    assert result.tables == result.servers == ()
    assert result.checks[0]["blocking"] and "id=102" in result.checks[0]["message"]


@pytest.mark.parametrize(("kind", "path", "target"), [
    ("boss_battle", ("1", "2", "3"), "assets/boss_battle_quest_cnmod.json"),
    ("hard_multi", ("900", "1"), "assets/hard_multi_event_quest.json"),
])
def test_native_boss_quest_reward_columns(candidate, kind, path, target):
    from wf.boss.edit_state import put

    tables, server = candidate
    row = native_row(kind)
    if kind == "boss_battle":
        row[70:73] = ["(None)", "(None)", "2"]
        row[84:88] = ["46", "34.5", "25", "15"]
        row[93:97] = ["0"] * 4
        server["assets/boss_battle_quest.json"] = {}
    else:
        event = [""] * 25
        event[23:25] = ["2026-01-01 00:00:00", "(None)"]
        tables[s.EVENT] = {"900": join(event)}
    logical = s.QUEST_TABLES[kind]
    tables[logical] = {}
    put(tables[logical], path, join(row))
    server[target] = {}
    delta = run(candidate, {**PATCH, "kind": kind, "questPath": path})
    assert not delta.checks[0]["blocking"], delta.checks
    after_tables, after_server = apply(candidate, delta)
    result = after_server[target][QID]
    assert [result[k] for k in ("rankPointReward", "characterExpReward", "manaReward", "poolExpReward")] == [9, 19, 29, 39]
    expected_column = 70 if kind == "boss_battle" else 71
    edited = s.parse_rows(s.get_leaf(after_tables[logical], path))[0]
    assert edited[expected_column:expected_column + 3] == [IDS["reward"], "8", "2"]


def test_merged_server_item_registry_accepts_rank_item(candidate):
    candidate[1]["assets/item_ids.json"].remove(102)
    candidate[1]["assets/item_ids_rank_p5b.json"] = [102]
    delta = run(candidate)
    assert not delta.checks[0]["blocking"]
    assert delta.checks[0]["itemIds"] == [101, 102]


def test_advent_reward_requires_single_player_entrance(candidate):
    row = native_row("advent")
    row[53] = "1"
    candidate[0][AQ]["900"]["1"] = join(row)
    delta = run(candidate)
    assert delta.tables == delta.servers == ()
    assert delta.checks[0]["blocking"] and "单人入口" in delta.checks[0]["message"]


def test_merge_with_s01_stage_state(candidate, tmp_path):
    from wf.boss import stage_draft
    import wf_quest_lib as codec

    if not hasattr(stage_draft, "StageState"):
        pytest.skip("assemble S01 to exercise its actual merge_delta")
    tables, server = candidate
    raw = {key: codec.build_node(value) for key, value in tables.items()}
    base = SimpleNamespace(read_raw=lambda key: (raw[key], "fixture"))
    for name, values in server.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(values), encoding="utf8")
    state = stage_draft.StageState(base, server_dir=tmp_path)
    inputs = stage_draft.StageInputs(state.raw, state.readonly_table, state.server)

    delta = compile_stage(inputs, IDS, PATCH)
    assert not delta.checks[0]["blocking"], delta.checks
    stage_draft.merge_delta(state, IDS, delta)
    assert state.readonly_table(AQ)["900"]["2"] == tables[AQ]["900"]["2"]
    assert state.server(ADVENT_JSON)[QID]["scoreRewardGroupId"] == int(IDS["reward"])
    assert state.server(SCORE_JSON)[IDS["reward"]][0]["count"] == 3
    assert state.server(RARE_JSON)[IDS["reward"]][0]["count"] == 2
    assert (tmp_path / ADVENT_JSON).read_text(encoding="utf8") == json.dumps(server[ADVENT_JSON])

    updated = {**PATCH, "score": {"1": COMMON.replace(",3,", ",10,"), "2": RARE_LINK}}
    stage_draft.merge_delta(state, IDS, compile_stage(inputs, IDS, updated))
    assert state.server(SCORE_JSON)[IDS["reward"]][0]["count"] == 10
    with pytest.raises(ValueError, match="preimage mismatch"):
        stage_draft.merge_delta(state, IDS, delta)


def test_integrated_server_resolver(candidate):
    root = os.environ.get("WF_STAGE_REWARD_SERVER")
    if not root:
        pytest.skip("set WF_STAGE_REWARD_SERVER to the read-only integrated server mirror")
    _, server = apply(candidate, run(candidate))
    _, server = apply((candidate[0], server), run(candidate, {"kind": "practice"}))
    script = Path(__file__).with_name("stage_reward_resolver.cjs")
    process = subprocess.run(["node", str(script), root],
                             input=json.dumps({"quest": QID, "group": IDS["reward"], "assets": server}),
                             text=True, encoding="utf-8", capture_output=True, timeout=30)
    assert process.returncode == 0, process.stdout + process.stderr
