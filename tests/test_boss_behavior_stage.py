"""Offline fixtures for the independent Boss phase compiler and S01 delta contract."""
from collections import namedtuple
import hashlib
import importlib.util
import sys
from types import ModuleType

import pytest
import wf_mod_tool
import wf_quest_lib as codec

from wf.boss import schema as s
from wf.boss.behavior_identity import GENERAL_FUNNEL, STATES, VARIABLES, WATCH
from wf.boss.behavior_wire import compress, decode_wire, write_tree
from wf.boss.edit_state import BossEditState
from wf.boss.esdl import decode_esdl, transform
from wf.boss.stage_phases import RULE, check_stage_positions, compile_stage
from test_boss_behavior import behavior_editor
from test_boss_model import row
from test_studio_boss_checks import encoded

BOSS = "studio_stage_600001_boss"
IDS = {"boss": BOSS, "zone": "private_zone", "fieldData": "private_fd",
       "terrain": "battle/terrain/studio/stage_600001.amf3.deflate",
       "resourceNamespace": "studio/stage_600001/"}
ACTION = ".action.dsl.amf3.deflate"


class FixtureBase:
    version = tip = "fixture"

    def __init__(self, files):
        self.files = files.copy()

    def read_raw(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path], "fixture"


@pytest.fixture(autouse=True)
def stage_contract(monkeypatch):
    name = "wf.boss.stage_draft"
    if name in sys.modules or importlib.util.find_spec(name) is not None:
        from wf.boss import stage_draft
        return stage_draft
    stub = ModuleType(name)
    stub.TableEdit = namedtuple("TableEdit", "logical path before after")
    stub.ResourceEdit = namedtuple("ResourceEdit", "logical before_sha256 after")
    stub.StageInputs = namedtuple("StageInputs", "raw table server")
    stub.StageDelta = namedtuple("StageDelta", "tables resources servers checks", defaults=((),) * 4)
    monkeypatch.setitem(sys.modules, name, stub)
    return stub


def packed(tree):
    return compress(write_tree(tree))


def table(state, logical):
    raw = state.raw(logical)
    if raw is None:
        return {}
    keys = wf_mod_tool.read_orderedmap_raw_rows_from_bytes(raw, logical).keys
    return codec.parse_node(raw) if keys else {}


def raw_children(raw, logical):
    index = wf_mod_tool.read_orderedmap_raw_rows_from_bytes(raw, logical)
    return dict(zip(index.keys, index.rows))


def candidate(files, contract):
    state_type = getattr(contract, "StageState", BossEditState)
    state = state_type(FixtureBase(files))
    read_table = state.readonly_table if hasattr(contract, "StageState") else lambda path: table(state, path)
    return state, contract.StageInputs(state.raw, read_table, state.server)


def merge(state, contract, delta):
    if hasattr(contract, "merge_delta"):
        contract.merge_delta(state, IDS, delta)
    else:
        for edit in delta.tables:
            if edit.after is None:
                state.delete_leaf(edit.logical, edit.path)
            else:
                assert s.get_leaf(table(state, edit.logical), edit.path) == edit.before
                state.set_leaf(edit.logical, edit.path, edit.after, new=edit.before is None)
        for edit in delta.resources:
            old = state.raw(edit.logical)
            assert (hashlib.sha256(old).hexdigest() if old is not None else None) == edit.before_sha256
            state.set_raw(edit.logical, edit.after, new=old is None)


@pytest.fixture
def files(tmp_path):
    view = behavior_editor(tmp_path).source.view
    view.files["esdl/path.esdl.amf3.deflate"] = packed({})
    routines = codec.parse_node(view.files[STATES])
    routines["routine"]["1"]["idle"] = row(53, {
        0: "idle", 1: 1, 2: "idle", 3: "idle", 22: 0, 23: 10, 24: "true", 25: "false",
        26: "other", 29: 0, 31: "other", 46: 2, 47: 60,
    })
    routines["routine"]["1"]["other"] = row(53, {0: "other", 1: 1, 2: "idle", 3: "idle", 46: 0})
    view.files[STATES] = codec.build_node(routines)
    view.files[VARIABLES] = codec.build_node({"org": {"49": {"windup": "96"}, "100": {"windup": "60"}}})
    view.files[WATCH] = codec.build_node({"1": {"org": {"routine": {
        "0": {"self": {"0": row(26, {0: 0, 1: 1, 2: 1, 3: "idle", 7: 1, 8: 0.5,
                                     14: 5, 18: "battle/action/two"})}},
    }}}})
    view.files["battle/action/one" + ACTION] = packed(["ActionDsl", ["Block", [
        ["CustomPosition", "p0"], ["Run", "battle/action/sub"],
    ]]])
    view.files["battle/action/sub" + ACTION] = packed(["ActionDsl", ["Block", []]])
    zones = codec.parse_node(view.files[s.ZONE])
    zones[IDS["zone"]] = {key: row(35, {23: 1, 24: BOSS, 25: 1, 26: BOSS}) for key in ("0", "1")}
    view.files[s.ZONE] = codec.build_node(zones)
    fields = codec.parse_node(view.files[s.FIELD_DATA])
    fields[IDS["fieldData"]] = f"field,battle/terrain/stage-fixture,{IDS['zone']}"
    view.files[s.FIELD_DATA] = codec.build_node(fields)
    view.files["battle/terrain/stage-fixture.amf3.deflate"] = terrain("p0", "p0")
    return view.files


def terrain(*names):
    return encoded({"layers": [{"type": "objectgroup", "name": str(index),
                                "objects": [{"type": "CUSTOM_POSITION", "name": name}]}
                               for index, name in enumerate(names)]})


def general(**edits):
    return {"kind": "general", "sourceEnemyCode": "org", "level": 85, **edits}


def phases():
    return general(
        hpPhases=[{"entry": "2/enraged", "ratio": 0.5}],
        states=[
            {"id": "1/idle", "time": {"frames": 40, "to": "1/other"},
             "trial": {"threshold": 12, "to": "1/other"}, "hpNext": "2/enraged"},
            {"id": "2/enraged", "template": "1/other", "time": {"frames": 30, "to": "2/recover"}},
            {"id": "2/recover", "template": "1/other", "time": {"frames": 20, "to": "2/enraged"}},
        ],
        actions=[{"slot": 2, "sourceEnemyCode": "donor", "sourceSlot": 1}],
    )


def test_private_native_phase_kit_roundtrips_without_donor_changes(files, stage_contract):
    state, inputs = candidate(files, stage_contract)
    donor_hashes = {path: hashlib.sha256(raw).hexdigest() for path, raw in files.items()}
    delta = compile_stage(inputs, IDS, phases())
    assert not any(check["blocking"] for check in delta.checks), delta.checks
    assert delta == compile_stage(inputs, IDS, phases())
    assert state.client == {} and not state.changes
    assert not delta.servers
    preview, bindings, loading = delta.checks
    assert preview["states"] == ["1/idle", "1/other", "2/enraged", "2/recover"]
    assert {(t["from"], t["to"], t["kind"], t["location"]) for t in preview["transitions"]} >= {
        ("1/idle", "1/other", "time", "1/idle/c31"),
        ("1/idle", "1/other", "hitCountTrial", "1/idle/c26"),
        ("1/idle", "2/enraged", "hp", "1/idle/c14"),
        ("2/enraged", "2/recover", "time", "2/enraged/c31"),
    }
    assert {(m["state"], m["trigger_frame"]) for m in preview["markers"]} >= {("1/idle", 3), ("2/enraged", 7)}
    assert all({tuple(mark["dsl"]) for mark in preview["markers"] if mark["slot"] == slot}
               == {(preview["markers"][0]["dsl"][0],)} for slot in (1, 2))
    assert bindings["waves"] == ["0", "1"] and bindings["requiredPositions"] == ["p0"]
    assert loading["runtime_verified"] is False

    merge(state, stage_contract, delta)
    values = s.parse_rows(table(state, s.GENERAL_BOSS)[BOSS]["100"])[0]
    assert values[42:50] == [BOSS, "idle", "(None)", "enraged", "(None)", "0.5", "0", "(None)"]
    private = table(state, STATES)[BOSS]
    idle = s.parse_rows(private["1"]["idle"])[0]
    assert (idle[14], idle[23], idle[26], idle[31], idle[46], idle[47]) == ("enraged", "12", "other", "other", "2", "40")
    assert s.parse_rows(private["2"]["enraged"])[0][31] == "recover"
    assert table(state, VARIABLES)[BOSS] == {"100": {"windup": "60"}}
    assert table(state, s.BOSS_LEVEL)[BOSS] == table(state, s.BOSS_LEVEL)["org"]

    private_program = values[111]
    assert values[112] == private_program  # Both slots selected the same existing action.
    watch = table(state, WATCH)["1"][BOSS][BOSS]["0"]["self"]["0"]
    watch_program = s.parse_rows(watch)[0][18]
    assert watch_program != private_program and f"/{IDS['resourceNamespace']}" in watch_program
    nested = decode_wire(state.raw(private_program + ACTION))["tree"][1][1][1][1]
    assert nested != "battle/action/sub" and f"/{IDS['resourceNamespace']}" in nested
    assert state.raw(nested + ACTION) == files["battle/action/sub" + ACTION]

    for logical in (s.GENERAL_BOSS, s.BOSS_LEVEL, STATES, WATCH, VARIABLES):
        old, new = files[logical], state.raw(logical)
        if logical == WATCH:
            # The top-level native Watch kind is shared. Its donor subtree is unchanged.
            old, new = (raw_children(data, logical)["1"] for data in (old, new))
        before, after = (raw_children(data, logical) for data in (old, new))
        assert all(after[key] == raw for key, raw in before.items()), logical
    assert donor_hashes == {path: hashlib.sha256(raw).hexdigest() for path, raw in files.items()}
    assert all(state.raw(path) == raw for path, raw in files.items() if path.startswith("battle/"))

    modification = {"kind": "general", "level": 85, "states": [
        {"id": "2/enraged", "time": {"frames": 42, "to": "2/recover"}},
    ]}
    edit = compile_stage(inputs, IDS, modification)
    assert not edit.resources and len(edit.tables) == 1 and edit.tables[0].before is not None
    merge(state, stage_contract, edit)
    assert s.parse_rows(table(state, STATES)[BOSS]["2"]["enraged"])[0][47] == "42"


@pytest.mark.parametrize(("edit", "diagnostic"), [
    ({"removeStates": ["1/other"]}, "1/idle/c26: missing state 1/other"),
    ({"removeStates": ["2/enraged"]}, "GeneralBoss c45: missing state 2/enraged"),
    ({"states": [{"id": "1/idle", "markerSequence": "absent"}]}, "1/idle/c3: dangling marker sequence"),
    ({"states": [{"id": "1/idle", "time": {"frames": 0, "to": "1/other"}}]}, "1/idle/time/frames"),
    ({"states": [{"id": "1/idle", "trial": {"threshold": 9.5, "to": "1/other"}}]}, "1/idle/trial/threshold"),
    ({"states": [{"id": "1/idle", "time": {"frames": 30, "to": "2/recover"}}]}, "invalid native state target"),
    ({"states": []}, "unreachable phase states from 1/idle"),
])
def test_located_invalid_state_edits(files, stage_contract, edit, diagnostic):
    _, inputs = candidate(files, stage_contract)
    if edit.get("removeStates") == ["2/enraged"]:
        # Check the referenced removal on a replay with the state already created.
        state, inputs = candidate(files, stage_contract)
        merge(state, stage_contract, compile_stage(inputs, IDS, phases()))
        spec = {"kind": "general", "level": 85, **edit}
    elif edit == {"states": []}:
        spec = general(hpPhases=[{"entry": "2/enraged", "ratio": 0.5}], states=[
            {"id": "1/idle", "hpNext": "2/enraged"},
            {"id": "2/enraged", "template": "1/other"},
            {"id": "2/recover", "template": "1/other"},
        ])
    else:
        spec = general(**edit)
    delta = compile_stage(inputs, IDS, spec)
    assert not delta.tables and not delta.resources and delta.checks[0]["blocking"]
    assert diagnostic in delta.checks[0]["message"]


@pytest.mark.parametrize(("failure", "diagnostic"), [
    ("missing_slot", "enemy_action2: dangling marker slot"),
    ("state_cycle", "unbounded state cycle"),
    ("dsl_cycle", "recursive DSL cycle"),
    ("infinite_repeat", "infinite/unbounded Repeat"),
    ("missing_child", "preload missing: battle/action/sub"),
    ("missing_effect", "effect preload resource missing: battle/effect/missing/missing"),
    ("missing_summon", "summon missing " + GENERAL_FUNNEL + "/missing"),
    ("missing_funnel_dsl", "Funnel/minion action preload missing: battle/action/funnel_missing"),
    ("missing_shim", "missing fixed-element 2 preload in a non-triggered slot"),
    ("identity_watch", f"enemy_watch partner {WATCH}/1/peer/r/1/org/0 -> org"),
    ("identity_damage", f"GeneralBoss damage_share c40 {s.GENERAL_BOSS}/peer/100/0 -> org"),
    ("esdl_identity", f"StandardBoss GeneralBossAlive {s.STANDARD_BOSS}/peer/100/0 -> org"),
    ("wave_position", "stage-fixture.amf3.deflate/1: missing boss positions p0"),
])
def test_phase_closure_rejects_before_emitting_any_diff(files, stage_contract, failure, diagnostic):
    spec = general()
    if failure in {"missing_slot", "identity_damage"}:
        bosses = codec.parse_node(files[s.GENERAL_BOSS])
        cells = s.parse_rows(bosses["org"]["100"])[0]
        if failure == "missing_slot":
            cells[112] = "(None)"
            bosses["org"]["100"] = ",".join(cells)
        else:
            cells[40] = "org"
            bosses["peer"] = {"100": ",".join(cells)}
        files[s.GENERAL_BOSS] = codec.build_node(bosses)
    elif failure == "state_cycle":
        states = codec.parse_node(files[STATES])
        states["routine"]["1"]["idle"] = row(53, {0: "idle", 2: "idle", 3: "idle", 29: 0, 31: "other", 46: 1})
        states["routine"]["1"]["other"] = row(53, {0: "other", 2: "idle", 3: "idle", 29: 0, 31: "idle", 46: 1})
        files[STATES] = codec.build_node(states)
    elif failure == "dsl_cycle":
        files["battle/action/sub" + ACTION] = packed(["Run", "battle/action/one"])
    elif failure == "infinite_repeat":
        files["battle/action/sub" + ACTION] = packed(["Repeat", 1, 9999, "loop", ["Block", []]])
    elif failure == "missing_child":
        del files["battle/action/sub" + ACTION]
    elif failure == "missing_effect":
        files["battle/action/sub" + ACTION] = packed(["ShowEffect", ["Path", "battle/effect/missing/missing"]])
    elif failure in {"missing_summon", "missing_funnel_dsl", "missing_shim"}:
        code = "missing" if failure == "missing_summon" else "minion"
        files["battle/action/sub" + ACTION] = packed(["SpawnFunnel", ["Funnel", code]])
        if failure != "missing_summon":
            files[GENERAL_FUNNEL] = codec.build_node({"minion": {"100": "2,battle/action/funnel_missing"}})
        if failure == "missing_shim":
            files["battle/action/funnel_missing" + ACTION] = packed(["CreateNormalAttack", 0, 255])
    elif failure == "identity_watch":
        files[WATCH] = codec.build_node({"1": {"peer": {"r": {"1": {"org": {"0": "0"}}}}}})
    elif failure == "esdl_identity":
        files[s.STANDARD_BOSS] = codec.build_node({"peer": {"100": "Boss,battle/enemy/boss/peer"}})
        files["battle/enemy/boss/peer.esdl.amf3.deflate"] = packed({
            "au": [{"al": [{"a": 0, "b": ["TG", [0], [0], ["T1"], "org"]}]}],
        })
    elif failure == "wave_position":
        files["battle/terrain/stage-fixture.amf3.deflate"] = terrain("p0", "elsewhere")

    state, inputs = candidate(files, stage_contract)
    delta = compile_stage(inputs, IDS, spec)
    assert not delta.tables and not delta.resources and not state.client
    assert delta.checks[0]["rule"] == RULE and delta.checks[0]["blocking"]
    assert diagnostic in delta.checks[0]["message"]


def test_hp_watch_cannot_make_a_reentering_state_cycle_bounded(files, stage_contract):
    # The HP predicate still holds when either state is entered again.
    files[WATCH] = codec.build_node({"1": {"org": {"routine": {"0": {"self": {
        "0": row(26, {0: 0, 1: 1, 2: 1, 3: "idle", 7: 1, 8: 0.5, 14: 0, 15: "other"}),
        "1": row(26, {0: 0, 1: 1, 2: 1, 3: "other", 7: 1, 8: 0.5, 14: 0, 15: "idle"}),
    }}}}}})
    _, inputs = candidate(files, stage_contract)
    delta = compile_stage(inputs, IDS, general())
    assert delta.checks[0]["blocking"] and "/c15: unbounded state cycle" in delta.checks[0]["message"]


def test_remove_state_after_retargeting_all_incoming_edges(files, stage_contract):
    state, inputs = candidate(files, stage_contract)
    merge(state, stage_contract, compile_stage(inputs, IDS, phases()))
    delta = compile_stage(inputs, IDS, {"kind": "general", "level": 85,
        "states": [{"id": "2/enraged", "time": {"frames": 25, "to": "2/enraged"}}],
        "removeStates": ["2/recover"],
    })
    assert not any(check["blocking"] for check in delta.checks), delta.checks
    assert any(e.path == (BOSS, "2", "recover") and e.before and e.after is None for e in delta.tables)
    merge(state, stage_contract, delta)
    assert table(state, STATES)[BOSS]["2"].keys() == {"enraged"}


@pytest.mark.parametrize("kind,diagnostic", [
    ("5", "ReferTo requires an encounter special variable"),
    ("6", None),
    ("7", None),
    ("8", None),
])
def test_native_variable_termination_keeps_distinct_lookup(files, stage_contract, kind, diagnostic):
    states = codec.parse_node(files[STATES])
    cells = s.parse_rows(states["routine"]["1"]["idle"])[0]
    cells[46:48] = [kind, "windup"]
    states["routine"]["1"]["idle"] = ",".join(cells)
    files[STATES] = codec.build_node(states)
    _, inputs = candidate(files, stage_contract)
    delta = compile_stage(inputs, IDS, general())
    if diagnostic:
        assert diagnostic in delta.checks[0]["message"] and delta.checks[0]["blocking"]
    else:
        assert not any(check["blocking"] for check in delta.checks), delta.checks
        if kind == "6":
            assert any(edge.get("frames") == 60 for edge in delta.checks[0]["transitions"])


def test_copies_the_effective_variable_band_and_rejects_missing_variables(files, stage_contract):
    states = codec.parse_node(files[STATES])
    cells = s.parse_rows(states["routine"]["1"]["idle"])[0]
    cells[46:48] = ["6", "windup"]
    states["routine"]["1"]["idle"] = ",".join(cells)
    files[STATES] = codec.build_node(states)
    state, inputs = candidate(files, stage_contract)
    delta = compile_stage(inputs, IDS, general(level=25))
    assert not any(c["blocking"] for c in delta.checks), delta.checks
    assert any(edge.get("frames") == 96 for edge in delta.checks[0]["transitions"])
    merge(state, stage_contract, delta)
    assert table(state, VARIABLES)[BOSS] == {"49": {"windup": "96"}}

    files[VARIABLES] = codec.build_node({"org": {"49": {"other": "96"}}})
    _, inputs = candidate(files, stage_contract)
    rejected = compile_stage(inputs, IDS, general(level=25))
    assert rejected.checks[0]["blocking"] and "1/idle/c47: missing termination variable" in rejected.checks[0]["message"]


def test_copies_valid_fixed_element_preload_without_editing_funnel(files, stage_contract):
    files["battle/action/sub" + ACTION] = packed(["SpawnFunnel", ["Funnel", "minion"]])
    files["battle/action/minion" + ACTION] = packed(["CreateNormalAttack", 0, 255])
    files["battle/action/shim" + ACTION] = packed(["CreateNormalAttack", 0, 2])
    files[GENERAL_FUNNEL] = codec.build_node({"minion": {"100": "2,battle/action/minion"}})
    bosses = codec.parse_node(files[s.GENERAL_BOSS])
    cells = s.parse_rows(bosses["org"]["100"])[0]
    cells[160] = "battle/action/shim"
    bosses["org"]["100"] = ",".join(cells)
    files[s.GENERAL_BOSS] = codec.build_node(bosses)
    state, inputs = candidate(files, stage_contract)
    delta = compile_stage(inputs, IDS, general())
    assert not any(c["blocking"] for c in delta.checks), delta.checks
    merge(state, stage_contract, delta)
    private = s.parse_rows(table(state, s.GENERAL_BOSS)[BOSS]["100"])[0]
    assert state.raw(private[160] + ACTION) == files["battle/action/shim" + ACTION]
    assert state.raw(GENERAL_FUNNEL) == files[GENERAL_FUNNEL]
    assert state.raw("battle/action/minion" + ACTION) == files["battle/action/minion" + ACTION]


def test_stage_positions_can_be_rechecked_after_encounter_compiles(files, stage_contract):
    without_zone = codec.parse_node(files[s.ZONE])
    del without_zone[IDS["zone"]]
    _, inputs = candidate({**files, s.ZONE: codec.build_node(without_zone)}, stage_contract)
    delta = compile_stage(inputs, IDS, general())
    check = delta.checks[1]
    assert check["status"] == "待验证" and check["requiredPositions"] == ["p0"]
    _, bindings = candidate(files, stage_contract)
    assert check_stage_positions(bindings, IDS, check, level=85)["waves"] == ["0", "1"]
    with pytest.raises(ValueError, match="effective encounter level"):
        check_stage_positions(bindings, IDS, check, level=100)


def test_standard_retains_enemy_dsl_and_existing_parameter_ranges(files, stage_contract):
    source = "battle/enemy/boss/native-fixture"
    files[s.STANDARD_BOSS] = codec.build_node({"org": {"100": f"Boss,{source}"}})
    tree = {
        "initialPosition": ["Absolute", "p0"], "animations": ["idle"], "marker": "battle/marker/test",
        "action_base_path": "battle/action/",
        "forms": [{"states": [
            {"canonicalPath": 0, "animation": 0, "terminationCondition": ["TimeElapsed", ["Frame", 60]],
             "trial": ["DamageCheck", {"percentage": 10.0}],
             "actions": [{"filePath": "two", "event": ["OnStateEnter"]}]},
        ]}],
    }
    files[source + ".esdl.amf3.deflate"] = packed(transform(tree, encode=True))
    zones = codec.parse_node(files[s.ZONE])
    zones[IDS["zone"]] = {"0": row(35, {23: 0, 24: BOSS})}
    files[s.ZONE] = codec.build_node(zones)
    state, inputs = candidate(files, stage_contract)
    spec = {"kind": "standard", "level": 85, "sourceEnemyCode": "org", "parameters": [
        {"state": "0", "intervalFrames": 61, "trialThreshold": 5.25},
    ]}
    delta = compile_stage(inputs, IDS, spec)
    assert not any(check["blocking"] for check in delta.checks), delta.checks
    assert delta.checks[0]["supportedEdits"] == (
        "TimeElapsed.Frame", "HitCountCheck.constant", "DamageCheck.percentage")
    merge(state, stage_contract, delta)
    row_text = table(state, s.STANDARD_BOSS)[BOSS]["100"]
    private = s.parse_rows(row_text)[0][1] + ".esdl.amf3.deflate"
    assert f"/{IDS['resourceNamespace']}" in private
    updated = decode_esdl(state.raw(private))["tree"]
    phase = updated["forms"][0]["states"][0]
    assert phase["terminationCondition"] == ["TimeElapsed", ["Frame", 61]]
    assert phase["trial"] == ["DamageCheck", {"percentage": 5.25}]
    action = updated["action_base_path"] + phase["actions"][0]["filePath"]
    assert state.raw(action + ACTION) == files["battle/action/two" + ACTION]
    assert state.raw(source + ".esdl.amf3.deflate") == files[source + ".esdl.amf3.deflate"]
    blocked = compile_stage(inputs, IDS, {"kind": "standard", "level": 85, "states": []})
    assert blocked.checks[0]["blocking"] and "unexpected fields" in blocked.checks[0]["message"]
