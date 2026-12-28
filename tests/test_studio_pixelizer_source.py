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


@pytest.fixture
def studio(tmp_path, monkeypatch):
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

    return run, source, store, files


def test_pixelizer_roundtrip(tmp_path, studio):
    run, source, store, files = studio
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

def test_pixelizer_manual(tmp_path, studio):
    from wf.studio.drafts import DraftError
    run, source, store, _ = studio
    path = tmp_path / "frames.json"
    art = {"meta": {"center_x": 2}, "grid": ["..x....", ".xxxxx.", ".xxxxx.", "..xx..."],
           "palette": {"x": "#ab3421"}}
    (tmp_path / "step.json").write_text(json.dumps(art))
    manifest = {name: [{"path": "step.json", "duration": end - begin + 1, "dy": -2}]
                for slots in UNIVERSAL_RANGES.values() for name, (begin, end) in slots.items()}
    manifest["walk_front"] = [{"path": "back.json", "duration": 6, "dy": 0},
                              {"path": "step.json", "duration": 18, "dy": -2}]
    args = ["--frames", str(path)]
    path.write_text(json.dumps({**manifest, "walk_back": manifest["neutral"]}))
    with pytest.raises(DraftError, match="总时长"):
        run(*args, "--save")
    assert not store.root.exists()
    path.write_text(json.dumps(manifest))
    subset = run(*args, "--actions", "special_pose")
    assert {p["action"] for p in subset["preserved"]} == {"skill_ready", "special_land"}
    result = run(*args, "--save")
    assert not result["preserved"] and len(result["actions"]) == 11
    members = compile_pixels(source, store, store.load(CID)).members
    for family, slots in UNIVERSAL_RANGES.items():
        data = decode_family([members["common", p] for p in family_paths(BASE_CODE, family)])
        for name, (begin, end) in slots.items():
            for t in [begin, end]:
                key = data["keys"][bisect_left(data["keys"], t)]
                frame = restore_frame(data["sheet"], data["entries"][key])
                if name == "walk_front" and t == begin:
                    assert frame.getpixel((128, 124)) == (101, 67, 33, 255)
                else:
                    assert frame.getpixel((128, 122)) == (171, 52, 33, 255)
                    assert frame.getbbox() == (127, 122, 132, 126)


def test_pixelizer_center_recipes(tmp_path, studio):
    run, *_ = studio
    original = run()
    for name in ("front", "back"):
        path = tmp_path / (name + ".json")
        obj = json.loads(path.read_text())
        obj["meta"] = {"center_x": 1}
        path.write_text(json.dumps(obj))
    def boxes(preview):
        return {a["action"]: [Image.open(io.BytesIO(base64.b64decode(f["png"]))).getbbox()
                              for f in a["frames"]] for a in preview["actions"]}
    before, after = boxes(original), boxes(run())
    for name in ("neutral", "walk_front", "walk_back", "kachidoki", "into_coffin", "revive"):
        assert after[name][0 if name != "revive" else -1][0] == 127
    assert after["kachidoki"][1:] == before["kachidoki"][1:]
    assert after["into_coffin"][-1] == before["into_coffin"][-1]
    assert after["ghost_neutral"][0][0] == 127
    assert after["ghost_raise"][-1][1] == before["ghost_raise"][-1][1]


@pytest.mark.parametrize("override", [{"path": "../back.json"}, {"path": "absolute"},
                                      {"dy": True}, {"duration": 0}, {"duration": 1.5}])
def test_pixelizer_manifest_errors(tmp_path, capsys, override):
    args = inputs(tmp_path)
    folder = tmp_path / "sub"
    folder.mkdir()
    path = folder / "frames.json"
    if override.get("path") == "absolute":
        override = {"path": str(tmp_path / "back.json")}
    frame = {"path": "step.json", "duration": 2, "dy": 0, **override}
    path.write_text(json.dumps({"neutral": [frame]}))
    assert draft.main(args + ["--frames", str(path), "--save"]) == 1
    assert "neutral[0]" in json.loads(capsys.readouterr().out)["error"]
    assert not (tmp_path / "drafts").exists()


@pytest.mark.parametrize("land,pose", [(3, None), (8, None), (None, 2), (None, 7), (9, 1), (2, 8), (8, 6)])
def test_special_retime(tmp_path, studio, land, pose):
    from wf.studio.deliver_media import encode_tree, tree
    from wf.studio.drafts import DraftError

    run, source, store, files = studio
    paths = family_paths(BASE_CODE, "special")
    atlas = tree(files["common", paths[1]])
    prefix = tree(files["common", paths[2]])["name"]
    # Different poses on either side of a sparse endpoint, plus an unrelated tail.
    files["common", paths[1]] = encode_tree([
        dict(atlas[0], n=f"{prefix}{k:04d}", x=x) for k, x in [(5, 0), (7, 8), (10, 16), (14, 24)]])
    seq = [dict(name="special_land", kind="pass", begin=1, end=5),
           dict(name="special_pose", kind="once", begin=6, end=10)]
    files["common", paths[3]] = encode_tree({"sequences": seq})
    old = decode_family([files["common", p] for p in paths])
    manual = {name: [dict(path=path, duration=duration, dy=0)]
              for name, path, duration in [("special_land", "front.json", land), ("special_pose", "back.json", pose)]
              if duration}
    manifest = tmp_path / "manual.json"
    manifest.write_text(json.dumps(manual))
    args = ("--frames", str(manifest), "--actions", ",".join(manual))
    split, end = land or 5, (land or 5) + (pose or 5)
    if end >= 14:
        for opts in [(), ("--save",)]:
            with pytest.raises(DraftError, match="序列外"):
                run(*args, *opts)
        assert not store.root.exists()
        return
    preview = run(*args)
    assert run(*args, "--save")["saved"]
    changeset = store.load(CID)
    changeset["changes"].reverse()
    members = compile_pixels(source, store, changeset).members
    new = decode_family([members["common", p] for p in paths])
    assert new["timeline"]["sequences"] == [dict(seq[0], end=split), dict(seq[1], begin=split + 1, end=end)]
    assert new["keys"] == ([split, end, 14] if pose else [split, split + 2, end, 14])
    assert new["entries"][14] == old["entries"][14]
    painted = {a["action"]: Image.open(io.BytesIO(base64.b64decode(a["frames"][0]["png"]))).tobytes()
               for a in preview["actions"]}

    def pixels(data, pos):
        key = data["keys"][bisect_left(data["keys"], pos)]
        return restore_frame(data["sheet"], data["entries"][key]).tobytes()

    for t in range(1, end + 1):
        name, original = ("special_land", t) if t <= split else ("special_pose", t - split + 5)
        assert pixels(new, t) == (painted[name] if name in painted else pixels(old, original))
