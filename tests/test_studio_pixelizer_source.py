"""Offline JSON CLI through draft save, game packing and frame restoration."""
import base64
import io
import json
from bisect import bisect_left

from PIL import Image
import pytest

from wf.studio import draft
from wf.studio.deliver_pixel import compile_pixels
from wf.studio.drafts import DraftStore
from wf.studio.operations import DraftOps
from wf.studio.pixel_workshop import decode_family, family_paths, UNIVERSAL_RANGES
from wf_pixelart_vfx import restore_frame
from test_studio_pixel_workshop import BASE_CODE, CID, Source, complete_family


def inputs(tmp_path):
    args = ["--drafts", str(tmp_path / "drafts"), "pixel-from-json", CID]
    for name, color in (("front", "#123456"), ("back", "#654321")):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps({"palette": {"x": color}, "grid": [".xx.", "xxxx", "x.xx", ".xx."]}))
        args.extend(["--" + name, str(path)])
    return args


def test_pixelizer_roundtrip(tmp_path, monkeypatch):
    files = {("common", path): raw for family in UNIVERSAL_RANGES
             for path, raw in zip(family_paths(BASE_CODE, family), complete_family(family))}
    source = Source(files)
    store = DraftStore(tmp_path / "drafts")
    ops = DraftOps(source, store=store, assets=object())
    monkeypatch.setattr(ops, "character", lambda cid: {"code": BASE_CODE, "name": "test"})
    monkeypatch.setattr(draft, "_ops", lambda args: ops)
    args = inputs(tmp_path)

    def run(*extra):
        return draft.run(draft.build_parser().parse_args(args + list(extra)))

    preview = run()
    assert preview == run()
    assert preview["ground"] == 1  # fixture fy=-121, visible height=8
    assert len(preview["actions"]) == 8
    assert {p["action"] for p in preview["preserved"] if p["message"] == "沿用原有，未重画"} == {
        "skill_ready", "special_land", "special_pose"}
    out = tmp_path / "out"
    subset = run("--actions", "neutral,walk_back", "--out-dir", str(out))
    assert [a["action"] for a in subset["actions"]] == ["neutral", "walk_back"]
    assert json.loads((out / "manifest.json").read_text("utf8")) == subset
    assert not store.root.exists()
    assert run("--save")["saved"]
    changeset = store.load(CID)
    assert len(changeset["changes"]) == 8
    assert all(c["kind"] == "pixel_action" for c in changeset["changes"])
    members = compile_pixels(source, store, changeset).members
    assert set(members) == {("common", p) for p in family_paths(BASE_CODE, "pixelart")}
    previews = {a["action"]: a["frames"] for a in preview["actions"]}

    def pixels(data, t):
        key = data["keys"][bisect_left(data["keys"], t)]
        return restore_frame(data["sheet"], data["entries"][key]).tobytes()

    for family, slots in UNIVERSAL_RANGES.items():
        paths = family_paths(BASE_CODE, family)
        old = decode_family([files["common", p] for p in paths])
        new = decode_family([{**files, **members}["common", p] for p in paths])
        assert new["frame"] == old["frame"]
        assert new["timeline"]["sequences"] == old["timeline"]["sequences"]
        for name, (begin, end) in slots.items():
            if name in ("neutral", "walk_back", "walk_front"):
                t = begin
                for f in previews[name]:
                    image = Image.open(io.BytesIO(base64.b64decode(f["png"])))
                    assert image.size == (256, 256)
                    if t == begin:
                        rgb = (101, 67, 33) if name == "walk_back" else (18, 52, 86)
                        assert image.getpixel((127, 125)) == (*rgb, 255)
                    for pos in range(t, t + f["duration"]):
                        assert pixels(new, pos) == image.tobytes()
                    t += f["duration"]
                assert t == end + 1
            elif name not in previews:
                for pos in range(begin, end + 1):
                    assert pixels(new, pos) == pixels(old, pos)


@pytest.mark.parametrize("invalid", ["{", "[]", '{"palette":{"x":"#ffffff"},"grid":["xxxx?"]}'])
def test_pixelizer_invalid_input(tmp_path, capsys, invalid):
    args = inputs(tmp_path)
    (tmp_path / "back.json").write_text(invalid)
    out = tmp_path / "out"
    assert draft.main(args + ["--out-dir", str(out), "--save"]) == 1
    assert "back" in json.loads(capsys.readouterr().out)["error"]
    assert not out.exists() and not (tmp_path / "drafts").exists()
