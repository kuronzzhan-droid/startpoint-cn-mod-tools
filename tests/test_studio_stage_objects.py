"""S04 fixtures exercise the native AMF and S01's read-only delta contract."""
from __future__ import annotations

import hashlib
from importlib.util import find_spec
import sys
from types import SimpleNamespace
from typing import NamedTuple
import zlib

import pytest
import wf_dsl

from wf.boss import schema as s
from wf.boss.stage_objects import compile_stage
from wf.boss.terrain import read_terrain
from wf.boss.terrain_objects import decode, encode, layer, objects
from wf.boss.terrain_waves import project_waves, validate_layout

DONOR = "battle/terrain/fixture.amf3.deflate"
IDS = {"terrain": "battle/terrain/studio/stage_123.amf3.deflate",
       "fieldData": "studio_stage_123_field_data", "field": "studio_stage_123_field",
       "zone": "studio_stage_123_zone"}
FIELD = ["battle/field/sample/background", *(["(None)"] * 6),
         "battle/field/sample/gate", "battle/field/sample/transit", "battle/common/layer1/gauge"]
BUMPER = "battle/field_object/common/yakumono/bumper/bumper_"
INITIAL = {"sourceTerrain": DONOR, "sourceField": "fixture", "cooperative": True}
UNKNOWN = {"id": 27, "type": "MOD_UNRECOGNIZED", "x": 12, "y": 14,
           "properties": {"graph": [[1, None], {"flag": True}]}, "future": [3.25, "keep"]}
REFERENCES = [{"wave": "1", "name": "boss", "source": "phase:marker"},
              {"wave": "0", "name": "boss", "source": "zone:single:1"}]


class ResourceEdit(NamedTuple):
    logical: str
    before_sha256: str | None
    after: bytes


class StageDelta(NamedTuple):
    tables: tuple = ()
    resources: tuple = ()
    servers: tuple = ()
    checks: tuple = ()


@pytest.fixture(autouse=True)
def stage_contract(monkeypatch):
    if find_spec("wf.boss.stage_draft") is None:
        monkeypatch.setitem(sys.modules, "wf.boss.stage_draft",
                            SimpleNamespace(ResourceEdit=ResourceEdit, StageDelta=StageDelta))


def rect(kind, identity, x, y, width=8, height=8, **fields):
    return dict(type=kind, id=identity, x=x, y=y, width=width, height=height, **fields)


def native_wave(name, start, n, *, exit=False):
    objs = [rect("BOUNDS", n, start, 0, 180, 320),
            rect("WALL2", n + 1, start, 0, 0, 300),
            rect("RETURN_LANE_GUIDE", n + 2, start + 10, 270),
            rect("CUSTOM_POSITION", n + 3, start + 60, 120, name="boss")]
    objs.extend(rect("COFFIN", n + 4 + i, start + 10 * (i + 1), 280) for i in range(9))
    if exit:
        objs.extend([rect("GATE", n + 13, start + 80, 10),
                     rect("TRANSIT", n + 14, start + 80, 20)])
    return {"id": n, "name": name, "type": "objectgroup", "objects": objs}


def add_scene_assets(files):
    transits = ["battle/common/layer0/transit_pod_open", "battle/common/layer0/transit_pod_absorb"]
    bumpers = [f"{BUMPER}{size}/bumper_{size}" for size in ("big", "small")]
    for animation in [FIELD[0], *FIELD[7:], *transits, *bumpers]:
        parent = animation.rsplit("/", 1)[0]
        sheet = parent if parent.startswith("battle/common/") else parent + "/" + parent.rsplit("/", 1)[-1]
        for stem, extension in [(animation, ".parts.amf3.deflate"), (animation, ".timeline.amf3.deflate"),
                                (sheet, ".atlas.amf3.deflate"), (sheet, ".png")]:
            files[stem + extension] = b"fixture bytes"
    files["sound_effect/yakumono/se_bumper.mp3"] = b"fixture sound"


@pytest.fixture
def candidate():
    first, second = native_wave("0", 0, 1, exit=True), native_wave("1", 200, 50)
    first["objects"].append(UNKNOWN)
    second["objects"].append(rect("BUMPER#SMALL_ALWAYS", 90, 280, 100, properties={"keep": 1}))
    tree = {"layers": [first, {"type": "tilelayer", "id": 40, "data": [0, 1]}, second],
            "tilesets": [{"firstgid": 1, "name": "Unchanged"}], "nextobjectid": 100}
    raw = zlib.compress(wf_dsl.encode_amf3(tree), wbits=-15)
    files = {DONOR: raw}
    add_scene_assets(files)
    tables = {s.FIELD: {"fixture": ",".join(FIELD)}}
    view = SimpleNamespace(raw=files.get, table=lambda name: tables.get(name, {}), citation=lambda name: name)
    return view, files, tables


def linked(candidate):
    view, files, tables = candidate
    tables[s.FIELD_DATA] = {IDS["fieldData"]: ",".join(
        [IDS["field"], IDS["terrain"].removesuffix(".amf3.deflate"), IDS["zone"]])}
    tables[s.FIELD][IDS["field"]] = ",".join(FIELD)
    tables[s.ZONE] = {IDS["zone"]: {"0": "1,fixture-tail-first", "1": "8,fixture-tail-second"}}
    return view, files, tables


def assert_rejected(delta, text, path=None):
    assert not delta.tables and not delta.resources and not delta.servers
    check, = delta.checks
    assert check["blocking"] and check["logical"] == IDS["terrain"]
    assert text in check["message"]
    if path is not None:
        assert check["path"] == path


def test_derive_edit_and_replay_independently(candidate):
    view, files, _ = candidate
    before = {path: hashlib.sha256(raw).hexdigest() for path, raw in files.items()}
    add = {"layer": "0", "action": "add", "kind": "BUMPER", "size": "small",
           "availableTime": "usual", "x": 92, "y": 90}
    spec = INITIAL | {"references": REFERENCES, "mechanisms": [
        add,
        {"layer": "1", "action": "update", "objectId": 90,
         "size": "big", "availableTime": "fever", "x": 300, "width": 10},
    ], "positions": [{"layer": "1", "action": "update", "name": "boss", "x": 275}]}
    delta = compile_stage(view, IDS, spec)
    assert delta == compile_stage(view, IDS, spec)
    assert not delta.servers and not delta.tables and not any(c["blocking"] for c in delta.checks)
    added, = delta.resources
    assert (added.logical, added.before_sha256) == (IDS["terrain"], None)
    tree = decode(added.after)
    donor = decode(files[DONOR])
    assert tree["tilesets"] == donor["tilesets"] and tree["layers"][1] == donor["layers"][1]
    assert layer(tree, "0")["objects"][-2] == UNKNOWN
    assert tree["nextobjectid"] == 101
    assert {path: hashlib.sha256(raw).hexdigest() for path, raw in files.items()} == before
    dependencies = delta.checks[0]["dependencies"]
    assert f"{BUMPER}big/bumper_big.atlas.amf3.deflate" in dependencies
    assert FIELD[0] + ".parts.amf3.deflate" in dependencies
    assert FIELD[7] + ".timeline.amf3.deflate" in dependencies
    assert "sound_effect/yakumono/se_bumper.mp3" in dependencies

    files[added.logical] = added.after
    decoded = read_terrain(view, added.logical)
    first, second = decoded["waves"]
    assert first["objects"][-1]["id"] == 100
    assert first["objects"][-1]["type"] == "BUMPER#SMALL_USUAL"
    assert second["objects"][-1]["type"] == "BUMPER#BIG_FEVER"
    assert second["objects"][-1]["properties"] == {"keep": 1}
    assert second["mechanisms"] == [{
        "object_id": 90, "kind": "BUMPER", "size": "big", "availableTime": "fever",
        "rect": {"x": 300, "y": 100, "width": 10, "height": 8},
        "runtime_point": {"x": 1830, "y": 624},
    }]
    assert second["custom_positions"][0]["runtime_point"] == {"x": 1674, "y": 744}
    assert first["bounds"] == [{"x": 0, "y": 0, "width": 180, "height": 320}]
    assert [(coffin["party"], coffin["member"]) for coffin in second["coffins"]] == [
        (party, member) for party in range(3) for member in range(3)]
    assert first["coffin_count"] == 9
    assert [obj["type"] for obj in first["objects"] if obj["type"] in {"GATE", "TRANSIT"}] == ["GATE", "TRANSIT"]
    assert not set(obj["type"] for obj in second["objects"]) & {"GATE", "TRANSIT"}

    linked(candidate)
    edited = compile_stage(view, IDS, {"references": REFERENCES, "cooperative": True, "mechanisms": [
        {"layer": "0", "action": "delete", "objectId": 100}
    ], "positions": [
        {"layer": "0", "action": "add", "name": "extra", "x": 112, "y": 80},
        {"layer": "0", "action": "delete", "name": "extra"},
    ]})
    replacement, = edited.resources
    assert replacement.before_sha256 == hashlib.sha256(added.after).hexdigest()
    assert layer(decode(replacement.after), "0")["objects"] == layer(donor, "0")["objects"]
    assert not any(c["blocking"] for c in edited.checks)


def test_unchanged_derivation_copies_exact_preimage_and_reedit_is_noop(candidate):
    view, files, _ = candidate
    delta = compile_stage(view, IDS, INITIAL)
    assert delta.resources[0].after == files[DONOR]
    files[IDS["terrain"]] = delta.resources[0].after
    assert not compile_stage(view, IDS, {"sourceField": "fixture"}).resources
    assert_rejected(compile_stage(view, IDS, INITIAL), "already has private terrain")


def test_reorder_and_delete_preserve_zone_kind_and_move_native_exits(candidate):
    _, files, tables = linked(candidate)
    original = decode(files[DONOR])
    order = ["1", "0"]
    tree, mapping = project_waves(original, order)
    assert mapping == {"1": "0", "0": "1"}
    original_rows = tables[s.ZONE][IDS["zone"]]
    rows = {mapping[name]: original_rows[name] for name in order}
    refs = [{**ref, "wave": mapping[ref["wave"]]} for ref in REFERENCES]
    validate_layout(tree, zone_waves=rows, references=refs, cooperative=True)
    assert rows["0"] == "8,fixture-tail-second" and rows["1"] == "1,fixture-tail-first"
    assert objects(layer(tree, "0"), "GATE")[0]["x"] == 280
    assert objects(layer(tree, "0"), "TRANSIT")[0]["y"] == 20
    assert not objects(layer(tree, "1"), "GATE") and not objects(layer(tree, "1"), "TRANSIT")
    assert UNKNOWN in layer(tree, "1")["objects"]
    final, mapping = project_waves(tree, ["0"])
    assert mapping == {"0": "0"}
    assert not objects(layer(final, "0"), "GATE") and not objects(layer(final, "0"), "TRANSIT")
    validate_layout(final, zone_waves={"0": rows["0"]}, cooperative=True)
    assert decode(files[DONOR]) == original


def test_append_waves_reuses_native_transition_and_fresh_ids():
    first = native_wave("0", 0, 1)
    donor = native_wave("0", 0, 1, exit=True)
    original = {"layers": [first]}
    with pytest.raises(ValueError, match="native transition donor"):
        project_waves(original, ["0"], append=[first, first])
    tree, mapping = project_waves(original, ["0"], append=[first, first], transition=donor)
    assert mapping == {"0": "0"}
    validate_layout(decode(encode(tree)), zone_waves=["0", "1", "2"], cooperative=True)
    object_ids = [obj["id"] for group in tree["layers"] for obj in group["objects"]]
    assert len(set(object_ids)) == len(object_ids)
    assert len({group["id"] for group in tree["layers"]}) == 3
    assert not objects(first, "GATE")


@pytest.mark.parametrize(("overrides", "message", "path"), [
    ({"mechanisms": [{"layer": "1", "action": "update", "objectId": 90, "x": 381}]},
     "outside BOUNDS", ["mechanisms", 0]),
    ({"positions": [{"layer": "0", "action": "update", "name": "boss", "width": -1}]},
     "nonnegative", ["positions", 0]),
    ({"mechanisms": [{"layer": "0", "action": "delete", "objectId": 27}]},
     "MOD_UNRECOGNIZED", ["mechanisms", 0]),
    ({"mechanisms": [{"layer": "0", "action": "add", "kind": "invented"}]},
     "unsupported mechanism kind", ["mechanisms", 0]),
    ({"mechanisms": [{"layer": "1", "action": "update", "objectId": 90, "availableTime": "never"}]},
     "invalid BUMPER", ["mechanisms", 0]),
    ({"references": [{"wave": "1", "name": "unused", "source": "routine:test"}]},
     "routine:test: wave 1 references missing CUSTOM_POSITION unused", ["references", 0]),
    ({"waveOrder": ["0", "0"]}, "distinct existing wave names", ["waveOrder"]),
])
def test_invalid_stage_edits_produce_no_delta(candidate, overrides, message, path):
    view, files, _ = candidate
    before = files.copy()
    assert_rejected(compile_stage(view, IDS, INITIAL | overrides), message, path)
    assert files == before


@pytest.mark.parametrize(("path", "message"), [
    (f"{BUMPER}small/bumper_small.atlas.amf3.deflate", "bumper_small.atlas"),
    (FIELD[0] + ".timeline.amf3.deflate", "background.timeline"),
    ("sound_effect/yakumono/se_bumper.mp3", "se_bumper.mp3"),
])
def test_missing_native_scene_assets_are_blocking(candidate, path, message):
    view, files, _ = candidate
    del files[path]
    assert_rejected(compile_stage(view, IDS, INITIAL), message, ["scene"])


def test_native_bumper_parameters_can_change_without_repositioning(candidate):
    view, files, _ = candidate
    tree = decode(files[DONOR])
    layer(tree, "1")["objects"][-1]["x"] = 377
    files[DONOR] = encode(tree)
    delta = compile_stage(view, IDS, INITIAL | {"mechanisms": [
        {"layer": "1", "action": "update", "objectId": 90, "availableTime": "fever"}]})
    edited = layer(decode(delta.resources[0].after), "1")["objects"][-1]
    assert edited["type"] == "BUMPER#SMALL_FEVER" and edited["x"] == 377


def test_linked_rows_do_not_accept_uncoordinated_topology_change(candidate):
    view, files, _ = linked(candidate)
    files[IDS["terrain"]] = files[DONOR]
    assert_rejected(compile_stage(view, IDS, {"waveOrder": ["1", "0"]}), "through S02")
    assert_rejected(compile_stage(view, IDS, {"positions": [
        {"layer": "1", "action": "delete", "name": "boss"}]}), "requires S02/S03")


def test_linked_zone_must_match_every_terrain_wave(candidate):
    view, files, tables = linked(candidate)
    files[IDS["terrain"]] = files[DONOR]
    del tables[s.ZONE][IDS["zone"]]["1"]
    assert_rejected(compile_stage(view, IDS, {}), "zone/terrain wave mismatch", ["terrain"])


def test_clone_rejects_reassigning_unknown_object_ids(candidate):
    _, files, _ = candidate
    original = decode(files[DONOR])
    with pytest.raises(ValueError, match="unsupported terrain kind MOD_UNRECOGNIZED"):
        project_waves(original, ["0", "1"], append=[layer(original, "0")])
    assert original == decode(files[DONOR])
