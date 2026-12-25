"""Native encounter projection through the real S01 draft and S04 terrain contracts."""
import json
from urllib.parse import quote

import pytest
import wf_mod_tool
import wf_quest_lib as codec

from test_boss_behavior_stage import FixtureBase, packed
from test_boss_model import row
from test_studio_stage_draft import CREATE, EffectiveBase, app, files, send
from test_studio_stage_objects import FIELD, add_scene_assets, native_wave, rect
from wf.boss import schema as s
from wf.boss.behavior_identity import GENERAL_FUNNEL, STANDARD_FUNNEL, STATES, VARIABLES, WATCH
from wf.boss.esdl import transform
from wf.boss.stage_draft import StageInputs, StageState, allocation, merge_delta
from wf.boss.stage_encounter import (compile_stage, encounter_quest_values, latest_encounter,
                                     latest_phase_positions, read_encounter)
from wf.boss.stage_phases import compile_stage as compile_phases
from wf.boss.terrain_objects import encode, objects
from wf.studio.deliver_bridge import compile_draft
from wf.studio.drafts import DraftStore

IDS = allocation("810001")
INITIAL = {"sourceFieldData": "one", "level": 20, "recommendedElement": 2, "cooperative": True}
APPEND = {"append": [{"sourceFieldData": "two", "wave": "0"}, {"sourceFieldData": "two", "wave": "1"}]}


def zone(clears, label, *, single="original", multi="coop"):
    return row(41, {0: clears, 1: 1, 2: "minion", 3: 240, 22: 0,
                    23: 1, 24: single, 25: 1, 26: multi, 40: label})


def boss(position, *, element=1):
    return row(162, {0: element, **{i: f"asset_{i}" for i in range(1, 15)},
                     25: "battle/marker/boss", 41: position, 42: "routine", 43: "idle"})


def zako(position):
    return row(41, {0: 0, **{i: f"asset_{i}" for i in range(2, 8)},
                    10: "battle/marker/zako", 16: position, 17: "zako", 18: "idle"})


def terrain(names, *, bad_exit=False, outside=False):
    waves = []
    for index, label in enumerate(names):
        start, oid = 200 * index, 100 + 50 * index
        wave = native_wave(str(index), start, oid, exit=index < len(names) - 1 or bad_exit)
        wave["label"] = label
        for i, (name, x) in enumerate((("alt", 180 if outside else 90), ("z", 125), ("motion", 150))):
            wave["objects"].append(rect("CUSTOM_POSITION", oid + 20 + i, start + x, 120, name=name))
        waves.append(wave)
    return encode({"tilesets": [], "layers": waves, "nextobjectid": 500})


@pytest.fixture
def base():
    tables = {
        s.FIELD: {"field1": ",".join([*FIELD[:7], "(None)", "(None)", FIELD[9]]), "field2": ",".join(FIELD)},
        s.FIELD_DATA: {"one": "field1,battle/terrain/one,z1,keep",
                       "two": "field2,battle/terrain/two,z2,keep"},
        s.ZONE: {"z1": {"0": zone(1, "first")},
                 "z2": {"0": zone(0, "second"), "1": zone(1, "third")}},
        s.GENERAL_BOSS: {code: {"30": boss(position, element=element), "90": boss(position, element=element)}
                         for code, position, element in (("original", "boss", 1), ("replacement", "alt", 2),
                                                         ("inherit", "boss", 0), ("coop", "boss", 1))},
        s.BOSS_LEVEL: {code: "native,level" for code in ("original", "replacement", "inherit", "coop")},
        s.GENERAL_ZAKO: {"minion": {"30": zako("z"), "90": zako("z")},
                         "replacement_zako": {"90": zako("z")}},
        s.ZAKO_LEVEL: {"minion": "native,level", "replacement_zako": "native,level"},
        s.ZAKO_STATES: {"zako": {"1": {"idle": row(53, {49: 0, 50: "motion"})}}},
        s.ZAKO_VARIABLES: {"replacement_zako": {"90": {"speed": "7"}}},
        STATES: {"routine": {"1": {"idle": row(53, {49: 0, 50: "motion"})}}},
        VARIABLES: {}, WATCH: {"1": {"inherit": {"routine": {"0": {"self": {"0": "0,(None)"}}}}}},
        GENERAL_FUNNEL: {}, STANDARD_FUNNEL: {},
    }
    raw = {logical: codec.build_node(node) for logical, node in tables.items()}
    raw.update({"battle/terrain/one.amf3.deflate": terrain(["first"]),
                "battle/terrain/two.amf3.deflate": terrain(["second", "third"]),
                "battle/marker/boss.timeline.amf3.deflate": packed({"points": [], "sequences": []}),
                "battle/marker/zako.timeline.amf3.deflate": packed({"points": []})})
    add_scene_assets(raw)
    return FixtureBase(raw)


def apply(state, checks, spec):
    inputs = StageInputs(state.raw, state.readonly_table, state.server, tuple(checks))
    delta = compile_stage(inputs, IDS, spec)
    assert not any(check["blocking"] for check in delta.checks), delta.checks
    merge_delta(state, IDS, delta)
    checks.extend(delta.checks)
    return delta


def encounter(state, checks):
    return read_encounter(StageInputs(state.raw, state.readonly_table, state.server),
                          IDS, latest_encounter(checks))


def verify_layout(state, checks, order, objectives):
    detail = encounter(state, checks)
    zone_rows = detail["zoneRows"]
    waves = detail["terrain"]["waves"]
    keys = [str(i) for i in range(len(order))]
    assert [wave["name"] for wave in waves] == [entry["path"][-1] for entry in zone_rows] == keys
    assert [wave["label"] for wave in waves] == order
    assert [entry["row"][0] for entry in zone_rows] == objectives
    assert [entry["row"][40] for entry in zone_rows] == order
    for i, wave in enumerate(waves):
        for token in ("GATE", "TRANSIT"):
            assert len(objects(wave, token)) == int(i != len(waves) - 1)
        assert wave["coffin_count"] == 9
    positions = {w["name"]: set(w["position_names"]) for w in waves}
    assert all(ref["name"] in positions[ref["wave"]] for ref in latest_encounter(checks)["references"])
    return detail


def test_three_waves_reorder_delete_and_isolate_slots(base):
    state, checks = StageState(base), []
    original = base.files.copy()
    apply(state, checks, INITIAL)
    verify_layout(state, checks, ["first"], ["1"])
    assert state.raw(IDS["terrain"]) == original["battle/terrain/one.amf3.deflate"]
    base_roster = s.parse_rows(state.table(s.ZONE)["z1"]["0"])[0]
    detail = apply(state, checks, {**APPEND, "slots": [
        {"wave": "0", "mode": "single", "slot": 1, "code": "replacement"},
        {"wave": "0", "mode": "both", "slot": 1, "code": "replacement_zako",
         "element": 4, "position": "alt", "spawnInterval": 120},
    ]})
    assert detail.resources[0].before_sha256 is not None
    view = verify_layout(state, checks, ["first", "second", "third"], ["1", "0", "1"])
    selected = {(enemy["mode"], enemy["slot"]): enemy for enemy in view["enemies"] if enemy["wave"] == "0"}
    assert selected["single", 1]["code"] == "replacement"
    assert selected["multi", 1]["code"] == "coop"
    assert selected["single", 1]["origin"] == selected["multi", 1]["origin"] == "native"
    minion = selected["both", 1]
    assert minion["origin"] == "custom"
    assert (minion["element"], minion["position_name"], minion["spawn_interval"], minion["path"][1]) == (
        "4", "alt", "120", "90")
    assert state.table(s.ZAKO_VARIABLES)[minion["code"]]["90"] == {"speed": "7"}
    zone0 = view["zoneRows"][0]["row"]
    assert all(zone0[i] == cell for i, cell in enumerate(base_roster) if i not in {2, 3, 24})
    assert state.table(s.FIELD)[IDS["field"]].split(",")[7:9] == FIELD[7:9]
    apply(state, checks, {"waveOrder": ["2", "0", "1"]})
    assert latest_encounter(checks)["waveMap"] == {"2": "0", "0": "1", "1": "2"}
    verify_layout(state, checks, ["third", "first", "second"], ["1", "1", "0"])
    apply(state, checks, {"waveOrder": ["0", "2"]})
    verify_layout(state, checks, ["third", "second"], ["1", "0"])
    assert state.table(s.ZONE)[IDS["zone"]].keys() == {"0", "1"}
    assert base.files == original
    for logical in (s.FIELD, s.FIELD_DATA, s.ZONE, s.GENERAL_ZAKO, s.ZAKO_LEVEL, s.ZAKO_VARIABLES):
        def packed_rows(raw):
            node = wf_mod_tool.read_orderedmap_raw_rows_from_bytes(raw, logical)
            return dict(zip(node.keys, node.rows))

        assert packed_rows(state.raw(logical)) | packed_rows(original[logical]) == packed_rows(state.raw(logical))


@pytest.mark.parametrize(("edit", "expected"), [
    ({"slots": [{"wave": "0", "mode": "single", "slot": 1, "code": "missing"}]}, "native enemy band"),
    ({"level": 91}, "native enemy band"),
    ({"slots": [{"wave": "0", "mode": "single", "slot": 2, "code": "original", "kind": 1}]}, "duplicate simultaneous"),
    ({"slots": [{"wave": "0", "mode": "single", "slot": 1, "position": "missing"}]}, "missing CUSTOM_POSITION"),
    ({"slots": [{"wave": "0", "mode": "single", "slot": 4, "code": "original", "kind": 1}]}, "invalid zone slot"),
    ({"slots": [{"wave": "0", "mode": "single", "slot": 1, "code": None}]}, "BossClear"),
    ({"waveOrder": ["0", "0"]}, "distinct existing wave"),
    ({"waveOrder": []}, "at least one wave"),
    ({"append": [{"sourceFieldData": "one", "wave": "0"}]}, "transition donor"),
])
def test_rejected_deltas_are_empty(base, edit, expected):
    state, checks = StageState(base), []
    apply(state, checks, INITIAL)
    before = dict(state.client)
    delta = compile_stage(StageInputs(state.raw, state.readonly_table, state.server, tuple(checks)), IDS, edit)
    assert delta.checks[0]["blocking"], delta.checks
    assert expected in delta.checks[0]["message"]
    assert delta.checks[0]["path"] and not (delta.tables or delta.resources or delta.servers)
    merge_delta(state, IDS, delta)
    assert state.client == before


@pytest.mark.parametrize(("terrain_options", "edit", "expected"), [
    ({"bad_exit": True}, {}, "final wave cannot contain GATE or TRANSIT"),
    ({"outside": True}, {"slots": [{"wave": "0", "mode": "single", "slot": 1, "position": "alt"}]},
     "outside BOUNDS"),
])
def test_reject_invalid_terminal_exit_and_out_of_bounds(base, terrain_options, edit, expected):
    base.files["battle/terrain/one.amf3.deflate"] = terrain(["first"], **terrain_options)
    state = StageState(base)
    delta = compile_stage(StageInputs(state.raw, state.readonly_table, state.server), IDS, {**INITIAL, **edit})
    assert delta.checks[0]["blocking"] and expected in delta.checks[0]["message"]
    assert not delta.tables and not delta.resources and not state.client


def test_native_level_and_element_changes_are_read_back(base):
    state, checks = StageState(base), []
    apply(state, checks, INITIAL)
    apply(state, checks, {"level": 55, "recommendedElement": 5, "slots": [
        {"wave": "0", "mode": "single", "slot": 1, "code": "inherit", "element": 2, "position": "alt"},
    ]})
    result = encounter(state, checks)
    assert (result["level"], result["recommendedElement"]) == (55, 5)
    enemy = result["enemies"][0]
    assert (enemy["row"][:3], enemy["path"][1], enemy["position_name"]) == (["2", "asset_5", "asset_6"], "90", "alt")
    assert enemy["code"] != "inherit" and state.table(s.GENERAL_BOSS)["inherit"]["90"] == boss("boss", element=0)
    assert state.table(WATCH)["1"][enemy["code"]] == state.table(WATCH)["1"]["inherit"]
    assert encounter_quest_values(StageInputs(state.raw, state.readonly_table, state.server, tuple(checks)), IDS) == {
        "fieldData": IDS["fieldData"], "level": 55, "recommendedElement": 5}


def test_builtin_zako_routine_and_runtime_spawn_point(base):
    raw = base.files.pop(s.ZAKO_STATES)
    base.files[s.ZAKO_STATES.replace(".orderedmap", "_iosbundled.orderedmap")] = raw
    table = codec.parse_node(base.files[s.GENERAL_ZAKO])
    table["minion"]["30"] = zako("*spawn-point*")
    base.files[s.GENERAL_ZAKO] = codec.build_node(table)
    state, checks = StageState(base), []
    apply(state, checks, INITIAL)
    view = encounter(state, checks)
    assert next(enemy for enemy in view["enemies"] if enemy["kind"] == "zako")["position_name"] == "*spawn-point*"
    assert {ref["name"] for ref in latest_encounter(checks)["references"]} == {"boss", "motion"}


def test_s03_kit_can_be_prepared_after_encounter_and_follows_wave_mapping(base):
    source = "battle/enemy/boss/native"
    base.files[s.STANDARD_BOSS] = codec.build_node({"standard": {"30": f"Boss,{source}"}})
    levels = codec.parse_node(base.files[s.BOSS_LEVEL])
    base.files[s.BOSS_LEVEL] = codec.build_node({**levels, "standard": "native,level"})
    native = {"initialPosition": ["Absolute", "alt"], "animations": ["idle"],
              "forms": [{"states": [{"canonicalPath": 0, "animation": 0}]}]}
    base.files[source + ".esdl.amf3.deflate"] = packed(transform(native, encode=True))
    state, checks = StageState(base), []
    apply(state, checks, {**INITIAL, **APPEND})
    phase = compile_phases(StageInputs(state.raw, state.readonly_table, state.server), IDS, {
        "kind": "standard", "sourceEnemyCode": "standard", "level": 20})
    assert all(not check["blocking"] for check in phase.checks), phase.checks
    assert latest_phase_positions(phase.checks)["status"] == "待验证"
    merge_delta(state, IDS, phase)
    checks.extend(phase.checks)
    apply(state, checks, {"slots": [{"wave": "1", "mode": "single", "slot": 1, "kind": 0,
                                    "code": IDS["boss"]}]})
    assert latest_phase_positions(checks)["waves"] == ["1"]
    apply(state, checks, {"waveOrder": ["1", "2", "0"]})
    assert latest_phase_positions(checks)["waves"] == ["0"]
    delta = compile_stage(StageInputs(state.raw, state.readonly_table, state.server, tuple(checks)), IDS,
                          {"waveOrder": ["1", "2"]})
    assert delta.checks[0]["blocking"] and "no native zone slot" in delta.checks[0]["message"]
    assert not delta.resources and not delta.tables


def test_http_save_read_replay_and_failed_linked_position_delete(app, base):
    base.version = EffectiveBase.version
    app.source.stage_base = base
    created = send(app, "POST", "/drafts", CREATE)
    quest = quote(created["questId"], safe="")
    url = "/drafts/" + quest
    send(app, "POST", url, {"operation": "stage_encounter", "expectedRevision": 1, "spec": INITIAL})
    send(app, "POST", url, {"operation": "stage_encounter", "expectedRevision": 2, "spec": APPEND})
    saved = send(app, "POST", url + "/save", {"expectedRevision": 3})
    assert saved["status"]["state"] == "saved"
    reopened = type(app)(app.source, drafts=DraftStore(app.boss.store.root.parent), server_dir=app.server_dir)
    reopened.boss.store.delivery_roots = app.boss.store.delivery_roots
    data = send(reopened, "GET", f"/{quest}/encounter")["data"]
    assert data["terrain"]["wave_count"] == 3 and data["enemies"][0]["code"] == "original"
    assert send(reopened, "GET", f"/{quest}")["encounter"] == data
    before = files(app.boss.store.root)
    request = {"operation": "stage_objects", "expectedRevision": 3,
               "spec": {"positions": [{"layer": "1", "action": "delete", "name": "motion"}]}}
    rejected = send(app, "POST", url, request, {"preview": ["true"]}, status=400)
    assert "CUSTOM_POSITION" in rejected["checks"][-1]["message"]
    send(app, "POST", url, request, status=400)
    assert files(app.boss.store.root) == before
    draft = app.boss.store.load(created["questId"])
    result1 = compile_draft(app.source, app.boss.store, draft, server_dir=app.server_dir)
    result2 = compile_draft(app.source, app.boss.store, draft, server_dir=app.server_dir)
    assert result1 == result2 and len(result1[0]) == 4
