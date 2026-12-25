"""A new uploaded portrait defaults to a transparent icon backdrop (official convention).

贝瑞塔 1.4.299: the clone's square icon carried the parent's painted gradient, which the
recrop applied over the new art's transparent sky. The painted backdrop is now only offered.
"""
import io
import json
from pathlib import Path

import numpy as np
import pytest

from PIL import Image

import wf_atf
import wf_mod_tool as core
import wf_ui_derive_gate as gate
from wf.studio.deliver_media import encode_png, encode_tree, png, tree
from wf.studio.deliver_portrait import TABLES, geometry_key, leaf_value
from wf.studio.drafts import DraftError, sha256
from wf.studio.portrait import FULL_SHOT, SHEET, SHEET_ATLAS, PortraitService, default_template


class _Store:
    def __init__(self, files):
        self.files = files

    def read_file(self, cid, name):
        return self.files.get(name)

    def write_file(self, cid, name, raw):
        self.files[name] = raw


def _png(size=(64, 96)):
    stream = io.BytesIO()
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    image.paste((200, 120, 90, 255), (16, 24, 48, 90))  # a visible figure; the rest stays transparent
    image.save(stream, format="PNG")
    return stream.getvalue()


def _service(monkeypatch, backdrop):
    store = _Store({"sources/portrait_0.png": _png(), "sources/portrait_0.json": json.dumps({}).encode()})
    service = PortraitService(source=None, assets=None, store=store)
    monkeypatch.setattr(service, "current_geometry", lambda cid, form: {"face": None})
    monkeypatch.setattr(service, "current_backdrop", lambda code, form: (True, backdrop))
    monkeypatch.setattr(service, "view_full_shot", lambda code, form: None)
    return service


def test_upload_ignores_painted_backdrop_but_offers_it(monkeypatch):
    painted = {"inner": [200, 180, 40], "outer": [60, 20, 80]}
    info = _service(monkeypatch, painted).source_info("139988", "x", "0", "thunder")
    assert info["upload"]["template"]["backdrop"] is None
    assert info["upload"]["currentBackdrop"] == painted


def test_upload_with_transparent_existing_icon_offers_nothing(monkeypatch):
    info = _service(monkeypatch, None).source_info("139988", "x", "0", "thunder")
    assert info["upload"]["template"]["backdrop"] is None
    assert "currentBackdrop" not in info["upload"]


def test_recrop_of_current_art_keeps_and_offers_existing_backdrop(monkeypatch):
    painted = {"inner": [200, 180, 40], "outer": [60, 20, 80]}
    service = _service(monkeypatch, painted)
    monkeypatch.setattr(service, "view_full_shot", lambda code, form: (Image.open(io.BytesIO(_png())), _png()))
    info = service.source_info("139988", "x", "0", "thunder")
    assert info["current"]["template"]["backdrop"] == painted
    assert info["current"]["currentBackdrop"] == painted


class _Baseline(dict):
    def read_root(self, root, logical):
        return self.get((root, logical))


@pytest.fixture
def new_portrait():
    donor = "character/layout/ui"
    atlas = [
        {"n": f"{donor}/full_shot_illustration_setting_{form}", "x": form * 12,
         "y": 0, "w": 10, "h": 16, "fx": 0, "fy": 0, "fw": 10, "fh": 16}
        for form in (0, 1)
    ]
    baseline = _Baseline({
        ("common", "character/layout/" + SHEET_ATLAS): encode_tree(atlas),
        ("medium", "character/layout/" + SHEET): encode_png(Image.new("RGBA", (24, 16), "red")),
    })
    for table, logical in TABLES.items():
        key = geometry_key(table, "1", "layout", "0")[0]
        row = b"existing geometry"
        if table != "trimmed_image":
            row = core.build_orderedmap(core.OrderedMap("", ["0"], [row], Path(".")))
            raw = core.build_orderedmap_raw_rows(core.OrderedMap(logical, [key], [row], Path(".")))
        else:
            raw = core.build_orderedmap(core.OrderedMap(logical, [key], [row], Path(".")))
        baseline["common", logical] = raw
    service = PortraitService(baseline, None, _Store({}))
    for form, size in (("0", (64, 96)), ("1", (72, 120))):
        service.upload_source("2", form, _png(size) if form == "0" else _offset_png(size))
    templates = {"0": default_template(Image.new("RGBA", (32, 66)), [16, 12]),
                 "1": default_template(Image.new("RGBA", (24, 75)), [6, 20])}
    masks = {slot: np.full(gate.OFFICIAL_ICON_SIZES[slot][::-1], 255, dtype=np.uint8)
             for slot in gate.SHAPE_SLOTS}
    return service, baseline, templates, masks


def _offset_png(size):
    stream = io.BytesIO()
    image = Image.new("RGBA", size)
    image.paste((20, 140, 220, 255), (7, 29, 31, 104))
    image.save(stream, format="PNG")
    return stream.getvalue()


def _compile_new(fixture):
    from wf.studio.deliver_portrait import compile_new_portraits

    service, baseline, templates, masks = fixture
    return compile_new_portraits(service, cid="2", code="new_hero",
                                 templates=templates, masks=masks, layout_code="layout")


@pytest.mark.parametrize("sheet_root", ["medium", "common"])
def test_new_portraits_compile_owned_textures_and_geometry(new_portrait, sheet_root):
    service, baseline, _, _ = new_portrait
    donor_sheet = "character/layout/" + SHEET
    baseline[sheet_root, donor_sheet] = baseline.pop(("medium", donor_sheet))
    original = {key: sha256(raw) for key, raw in baseline.items()}
    result = _compile_new(new_portrait)
    prefix = "character/new_hero/"
    assert len(result.members) == 31
    assert len(result.assertions) == 8
    assert json.loads(service.store.read_file("2", "sources/portrait_0.json"))["trim"] == [16, 24, 48, 90]
    assert json.loads(service.store.read_file("2", "sources/portrait_1.json"))["trim"] == [7, 29, 31, 104]
    for form, size, x, y in (("0", (32, 66), 984, 497), ("1", (24, 75), 994, 489)):
        full = png(result.members["medium", prefix + FULL_SHOT.format(form=form)])
        assert full.size == size
        for slot, dimensions in gate.OFFICIAL_ICON_SIZES.items():
            texture = png(result.members["medium", f"{prefix}ui/{slot}_{form}.png"])
            assert texture.size == dimensions
            assert texture.getchannel("A").getbbox()
        assert png(result.members["medium", f"{prefix}ui/skill_cutin_{form}.png"]).getpixel((0, 0))[3] == 0
        atf = wf_atf.parse_atf(wf_atf.inflate(result.members["android", f"{prefix}ui/skill_cutin_{form}.atf.deflate"]))
        assert (atf["w"], atf["h"]) == gate.OFFICIAL_ICON_SIZES["skill_cutin"]
        rows = {"character_image": f"{x},{y},{size[0]},{size[1]}",
                "trimmed_image": f"{x},{y},2000,2000",
                "full_shot_image_attribute": "1000,1000,1,1000,509"}
        for table, value in rows.items():
            logical = TABLES[table]
            updated = result.members["common", logical]
            assert leaf_value(updated, geometry_key(table, "2", "new_hero", form)) == value
            before = core.read_orderedmap_raw_rows_from_bytes(baseline["common", logical])
            after = core.read_orderedmap_raw_rows_from_bytes(updated)
            assert after.keys[:1] == before.keys
            assert after.rows[:1] == before.rows
        trimmed = result.members["common", TABLES["trimmed_image"]]
        assert leaf_value(trimmed, (f"{prefix}ui/skill_cutin_{form}",)) == "0,0,1024,512"
    atlas = tree(result.members["common", prefix + SHEET_ATLAS])
    assert [entry["n"] for entry in atlas] == [
        f"{prefix}ui/full_shot_illustration_setting_{form}" for form in ("0", "1")]
    sheet = png(result.members["medium", prefix + SHEET])
    assert sheet.getpixel((10, 0))[3] == 0
    assert sheet.getpixel((5, 8)) == (200, 120, 90, 255)
    assert sheet.getpixel((17, 8)) == (20, 140, 220, 255)
    assert {key: sha256(raw) for key, raw in baseline.items()} == original


def test_new_portraits_report_missing_form(new_portrait):
    service, _, _, _ = new_portrait
    del service.store.files["sources/portrait_1.png"]
    with pytest.raises(DraftError, match="portrait_1.png"):
        _compile_new(new_portrait)


def test_new_portraits_reject_existing_geometry_key(new_portrait):
    _, baseline, _, _ = new_portrait
    logical = TABLES["character_image"]
    existing = core.read_orderedmap_raw_rows_from_bytes(baseline["common", logical])
    existing.keys.append("2")
    existing.rows.append(existing.rows[0])
    baseline["common", logical] = core.build_orderedmap_raw_rows(existing)
    with pytest.raises(DraftError, match=r"character_image\.orderedmap/2/0"):
        _compile_new(new_portrait)


def test_new_portraits_reject_existing_texture_in_fallback_root(new_portrait):
    _, baseline, _, _ = new_portrait
    baseline["common", "character/new_hero/ui/square_0.png"] = b"existing texture"
    with pytest.raises(DraftError, match=r"common/character/new_hero/ui/square_0\.png"):
        _compile_new(new_portrait)


def test_new_portraits_report_missing_atlas_entry(new_portrait):
    _, baseline, _, _ = new_portrait
    path = ("common", "character/layout/" + SHEET_ATLAS)
    baseline[path] = encode_tree(tree(baseline[path])[:1])
    with pytest.raises(DraftError, match="full_shot_illustration_setting_1"):
        _compile_new(new_portrait)


def test_unity_portrait_validation_locates_missing_texture():
    from wf.studio.clone_assets import portrait_texture_sizes
    from wf.studio.deliver_portrait import validate_unity_portrait_textures

    expected = portrait_texture_sizes("new_hero")
    missing = ("android", "character/new_hero/ui/skill_cutin_1.atf.deflate")
    textures = dict.fromkeys(expected, b"")
    del textures[missing]
    with pytest.raises(DraftError, match="skill_cutin_1.atf.deflate"):
        validate_unity_portrait_textures("new_hero", textures)


def test_unity_portrait_validation_rejects_unsupported_atf_header(new_portrait):
    from wf.studio.deliver_portrait import validate_unity_portrait_textures

    members = _compile_new(new_portrait).members
    key = ("android", "character/new_hero/ui/skill_cutin_0.atf.deflate")
    original = wf_atf.inflate(members[key])
    for offset, value in ((7, 2), (12, 0x85)):
        invalid = bytearray(original)
        invalid[offset] = value
        members[key] = wf_atf.deflate(invalid)
        with pytest.raises(DraftError, match=r"skill_cutin_0\.atf\.deflate.*v3"):
            validate_unity_portrait_textures("new_hero", members)


def test_unity_portrait_validation_rejects_oversized_png(new_portrait):
    from wf.studio.deliver_portrait import validate_unity_portrait_textures

    members = _compile_new(new_portrait).members
    members["medium", "character/new_hero/" + SHEET] = encode_png(
        Image.new("RGBA", (32769, 1), "red"))
    with pytest.raises(DraftError, match=r"illustration_setting_sprite_sheet\.png.*32769"):
        validate_unity_portrait_textures("new_hero", members)
