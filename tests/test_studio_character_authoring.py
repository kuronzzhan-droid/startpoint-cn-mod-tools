"""New character HTTP lifecycle, shared columns and same-source Unity replay."""
from base64 import b64encode
from copy import deepcopy
import json
from types import SimpleNamespace
import zlib

import numpy as np
import pytest

from test_studio_ability_text import attach, native_row
from test_studio_character_skill import skill_row
from test_studio_character_values import level_tables, ordered, template_row
from test_studio_devrun_export import put
from test_studio_pixel_workshop import complete_family
from test_studio_portrait_upload_backdrop import new_portrait, _offset_png, _png  # noqa: F401
from test_studio_skill_template_core import attack, root
from test_studio_unity_base import bundle_key, write_archive
from wf.balance.rows import split_leaf
from wf.deliver.changeset import member_name
from wf.studio.character_authoring import compile_character
from wf.studio.character_authoring_base import CandidateTables, open_character_base
from wf.studio.character_values import CHARACTER_LEVEL, LEVEL_CAP
from wf.studio.clone_server import SERVER_FILES
from wf.studio.clone_tables import T, leaf, rows
from wf.studio.deliver_bridge import build_draft, compile_draft
from wf.studio.devrun import DevRunConfig, compile_dev_draft
from wf.studio.devrun_base import open_unity_base
from wf.studio.drafts import DraftError, DraftStore, sha256
from wf.studio.server import StudioApp
from wf.studio.source import StudioSource
from wf.text.model import CUSTOM
from wf_quest_lib import parse_node

CID, CODE = "199053", "authoring_fixture"
DONOR, EXISTING = "123", "124"
CREATE = "/api/studio/characters/create"
SUBJECT = f"{CREATE}/{CID}"
IDENTITY = {"characterId": CID, "code": CODE}
RANK_MIRROR = "cdndata/character_text_rank_p5b.json"
SPEECH = {"rows": [["0", "0", "0", "Normal", "(None)"], ["0", "1", "1", "Evolved", "(None)"],
                   ["2", "", "0", "Join", "(None)"], ["1", "", "1", "Evolution", "(None)"]]}


def _response(app, method, path, body=None, *, status=200, query=None):
    response = app.dispatch(method, path, query or {}, body)
    assert response.status == status, response.body.decode()
    return json.loads(response.body)


def native_tier(number):
    row = skill_row()
    row[0:2] = [f"Skill {number}", f"Description {number}"]
    return {"row": row, "tree": root(attack(10 * number))}


@pytest.fixture
def formal_authoring(tmp_path, monkeypatch):
    cfg = DevRunConfig(unity_tree=tmp_path / "unity", store_dir=tmp_path / "store")
    version = "1.4.999"
    old_char = template_row(3, 0)
    old_char[0], old_char[17], old_char[19] = "cdn_actor", EXISTING, EXISTING + "1"
    old_text = leaf([["CDN actor", "", "", "", "", "", "", "", "", "", "", ""]])
    donor = template_row(3, 0)
    donor_text = leaf([["Donor", "", "", "", "", "", "", "", "", "", "", ""]])
    caps = level_tables()
    raw = {T.CHAR: ordered({EXISTING: leaf([old_char])}), T.TEXT: ordered({EXISTING: old_text}),
           T.STATUS: ordered({EXISTING: ordered({"1": leaf([["10", "10"]])})}),
           T.ABILITY: ordered({EXISTING + "1": leaf([native_row("ability", "existing_1")])}),
           T.LEADER: ordered({EXISTING: leaf([native_row("leader_ability", "existing")])}),
           T.ACTION: ordered({"cdn_actor": ordered({"1": leaf([skill_row()])})}),
           CUSTOM: ordered({"existing": leaf([["existing"]])}), T.SPEECH: ordered({EXISTING: leaf([["old"]])}),
           LEVEL_CAP: caps["level_cap"], CHARACTER_LEVEL: caps["character_level"]}
    for logical, data in raw.items():
        put(cfg.store_dir, member_name("common", logical), data)

    built_in = {bundle_key(T.CHAR.replace(".orderedmap", "_bundled.orderedmap")): ordered({DONOR: leaf([donor])}),
                bundle_key(T.TEXT.replace(".orderedmap", "_bundled.orderedmap")): ordered({DONOR: donor_text}),
                bundle_key(T.STATUS.replace(".orderedmap", "_bundled.orderedmap")): ordered({
                    DONOR: ordered({str(level): zlib.compress(f"{level * 10},{level * 3}".encode())
                                    for level in (1, 80, 100)})})}
    write_archive(cfg.unity_tree / "Assets/StreamingAssets/bundle.zip", built_in)
    monkeypatch.setattr("wf.studio.devrun.load_devrun_config", lambda: cfg)

    server = tmp_path / "assets"
    files = {name: b'{"124": []}\n' for name in (*SERVER_FILES, RANK_MIRROR)}
    files.update({name: b"{}" for name in ("mission_char_awake.json", "mission_char_awake_cnmod.json",
        "mission_char_awake_reward.json", "mission_char_awake_reward_cnmod.json", "character_awake_extension.json",
        "mana_node_awake.json")})
    files["item_ids.json"] = b"[3]"
    for name, data in files.items():
        path = server / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def new_app():
        source = StudioSource(SimpleNamespace(effective_version=version, tip=version, zips=[], index={},
                                             store=tmp_path / "empty", read_raw=lambda logical: (raw[logical], "legacy")))
        return StudioApp(source, drafts=DraftStore(tmp_path / "drafts"), server_dir=server, screenshot_dirs=[])

    data = {"base": {"templateId": DONOR, "identity": {"rarity": 3, "element": 0, "races": ["Human"],
             "type": 2, "gender": "Female", "stance": "Supporter"},
             "growth": {"samples": [[1, 100, 20], [80, 800, 210], [100, 1000, 300]]}},
            "text": {"name": "New actor", "title": "First title"}, "rankText": True,
            "skill": {"tiers": {str(i): native_tier(i) for i in (1, 2)}},
            "mana": {"boards": {"1": [{"slot": 13, "x": 5, "y": 10, "road": "ss",
                                      "pedestal": 2, "items": {"3": 1}, "mana_cost": 100}]}}}
    return SimpleNamespace(cfg=cfg, new_app=new_app, server=server, raw=raw, data=data, files=files)


def test_formal_new_save_reopen_and_replay_keeps_two_shared_table_edits(formal_authoring):
    case, app = formal_authoring, formal_authoring.new_app()
    checked = _response(app, "POST", CREATE, IDENTITY, query={"preview": ["true"]})
    assert checked["available"] and checked["serverChecked"] and not checked["reserved"]
    assert app.ops.store.load(CID) is None
    initial = _response(app, "POST", CREATE, {**IDENTITY, "inputs": case.data})["changeset"]
    edit = {"expectedRevision": initial["revision"],
            "operations": [attach("ability", CID + "1", 1, native_row("ability", CODE + "_1")),
                           attach("leader_ability", CID, 0, native_row("leader_ability", CODE))],
            "text": {"character_text": {"0": {"old": "New actor", "new": "Edited actor"},
                                        "10": {"old": "", "new": "Team leader"}},
                     "action_skill": {"1": {"c0": {"old": "Skill 1", "new": "Skill 1"}},
                                      "2": {"c0": {"old": "Skill 2", "new": "Edited skill 2"}}}}}
    _response(app, "POST", f"/api/drafts/{CID}/ability", edit)
    draft = _response(app, "POST", f"/api/drafts/{CID}/speech", SPEECH)["changeset"]
    # Change C02 growth and C07 title without erasing the already bound skill/ability text.
    base = deepcopy(case.data["base"])
    base["growth"]["overrides"] = [[42, 777, 123]]
    saved = _response(app, "POST", CREATE, {**IDENTITY, "expectedRevision": draft["revision"],
                     "inputs": {"base": base, "text": {"name": "New actor", "title": "Second title"}}})["changeset"]
    revision = saved["revision"]
    assert saved["savedRevision"] == revision
    first = _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": revision})

    reopened = case.new_app()
    assert _response(reopened, "GET", SUBJECT)["changeset"] == saved
    detail = _response(reopened, "GET", f"/api/characters/{CID}")
    assert (detail["draftRevision"], detail["name"], detail["title"]) == (revision, "Edited actor", "Second title")
    assert _response(reopened, "POST", SUBJECT + "/replay", {"expectedRevision": revision}) == first
    members, servers, _, _, _ = compile_draft(reopened.source, reopened.ops.store, saved, server_dir=case.server)
    text = split_leaf(parse_node(members["common", T.TEXT])[CID], T.TEXT)[0]
    assert (text[0], text[3], text[6], text[10]) == ("Edited actor", "Second title", "Edited skill 2", "Team leader")
    char = split_leaf(parse_node(members["common", T.CHAR])[CID], T.CHAR)[0]
    assert char[17:20] == [CID, "Team leader", CID + "1"]
    assert parse_node(members["common", T.STATUS])[CID]["42"] == "777,123"
    assert all(DONOR not in rows(members["common", table]) for table in (T.CHAR, T.TEXT, T.STATUS))
    assert rows(members["common", T.CHAR])[EXISTING] == rows(case.raw[T.CHAR])[EXISTING]
    assert json.loads(servers["character.json"])[CID]["name"] == "Edited actor"
    assert json.loads(servers[RANK_MIRROR])[CID] == json.loads(servers["cdndata/character_text.json"])[CID] == [text]
    for name, raw in case.files.items():
        assert (case.server / name).read_bytes() == raw

    conflict = _response(reopened, "POST", CREATE, {**IDENTITY, "expectedRevision": revision,
                         "inputs": {"text": {"name": "Concurrent actor", "title": "Second title"}}}, status=400)
    assert "character_text" in conflict["error"] and CID in conflict["error"] and "c0" in conflict["error"]
    assert reopened.ops.store.load(CID) == saved


def test_identity_only_draft_and_stale_requests(formal_authoring):
    app = formal_authoring.new_app()
    built_in = _response(app, "POST", CREATE, {**IDENTITY, "characterId": DONOR}, query={"preview": ["true"]})
    assert not built_in["available"]
    saved = _response(app, "POST", CREATE, IDENTITY)["changeset"]
    revision = saved["revision"]
    with pytest.raises(DraftError, match="Unity 开发数据导出"):
        build_draft(CID, from_version="1.4.999", to_version="1.4.1000", out=app.ops.store.root / "unused",
                    store=app.ops.store)
    incomplete = _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": revision}, status=400)
    assert "Missing character sections" in incomplete["error"]
    _response(app, "POST", SUBJECT + "/discard", {"expectedRevision": revision + 1}, status=400)
    _response(app, "POST", SUBJECT + "/discard", {"expectedRevision": revision})
    assert _response(app, "POST", CREATE, IDENTITY, query={"preview": ["true"]})["available"]


def test_stored_skill_and_media_survive_replay(formal_authoring):
    case, app = formal_authoring, formal_authoring.new_app()
    saved = _response(app, "POST", CREATE, {**IDENTITY, "inputs": {**case.data, "rankText": False}})["changeset"]
    pixels = [b64encode(raw).decode() for raw in complete_family("pixelart")]
    result = _response(app, "POST", SUBJECT + "/pixels",
        {"expectedRevision": saved["revision"], "families": {"pixelart": pixels}})
    _response(app, "POST", f"/api/drafts/{CID}/speech", SPEECH)
    draft = app.ops.store.load(CID)
    with open_unity_base(case.cfg) as unity:
        a = compile_character(app.source, app.ops.store, draft, server_dir=case.server, unity_base=unity)
        assert a == compile_character(app.source, app.ops.store, draft, server_dir=case.server, unity_base=unity)
    members, server, *_ = a
    assert T.SPEECH in {logical for _, logical in members}
    assert RANK_MIRROR not in server
    trial = compile_dev_draft(case.new_app(), "character", CID)
    assert trial.revision == draft["revision"] and trial.servers == server
    assert trial.members[T.SPEECH] == members["common", T.SPEECH]
    assert len([logical for _, logical in members if logical.startswith(f"character/{CODE}/pixelart/")]) == 4
    stale = _response(app, "POST", SUBJECT + "/pixels",
        {"expectedRevision": result["changeset"]["revision"] - 1, "families": {"pixelart": pixels}}, status=400)
    assert "修订已变化" in stale["error"]


def test_lv120_request_requires_service_eligibility_before_occupying_identity(formal_authoring):
    case, app = formal_authoring, formal_authoring.new_app()
    inputs = deepcopy(case.data)
    inputs["base"]["identity"]["rarity"] = 5
    inputs["base"]["growth"]["extendedOverLimit"] = True
    response = _response(app, "POST", CREATE, {**IDENTITY, "inputs": inputs}, status=400)
    assert "character_overlimit.json/" + CID in response["error"]
    assert app.ops.store.load(CID) is None


def test_committed_character_rejects_same_version_base_drift(formal_authoring):
    case, app = formal_authoring, formal_authoring.new_app()
    initial = _response(app, "POST", CREATE, {**IDENTITY, "inputs": case.data})["changeset"]
    _response(app, "POST", f"/api/drafts/{CID}/speech", SPEECH)
    revision = app.ops.store.load(CID)["revision"]
    _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": revision})
    put(case.cfg.store_dir, member_name("common", T.TEXT),
        ordered({EXISTING: leaf([["Changed", "", "", "", "", "", "", "", "", "", "", ""]])}))
    rejected = _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": revision}, status=400)
    assert T.TEXT in rejected["error"] and "base changed" in rejected["error"]
    assert app.ops.store.load(CID)["savedRevision"] == initial["revision"]


def test_portrait_form_hash_binds_replay_and_original_geometry(formal_authoring, new_portrait):
    case, app = formal_authoring, formal_authoring.new_app()
    _, assets, templates, masks = new_portrait
    for (asset_root, logical), raw in assets.items():
        put(case.cfg.store_dir, member_name(asset_root, logical), raw)
    initial = _response(app, "POST", CREATE, {**IDENTITY, "inputs": case.data})["changeset"]
    revision = initial["revision"]
    mask_path = app.ops.store.root / "_cache" / "official-shape-masks.npz"
    mask_path.parent.mkdir()
    np.savez(mask_path, **masks)
    mask_path.with_suffix(".json").write_text(json.dumps({"sha256": sha256(mask_path.read_bytes())}), "utf-8")

    def upload(form, raw, current):
        return _response(app, "POST", f"{SUBJECT}/portraits/{form}",
            {"expectedRevision": current, "png": b64encode(raw).decode()})["sha256"]

    form0, form1 = upload("0", _png((64, 96)), revision), upload("1", _offset_png((72, 120)), revision)
    after_speech = _response(app, "POST", f"/api/drafts/{CID}/speech", SPEECH)["changeset"]
    config = {"layoutCode": "layout", "templates": templates, "sources": {"0": form0, "1": form1}}
    saved = _response(app, "POST", CREATE, {**IDENTITY, "expectedRevision": after_speech["revision"],
                     "inputs": {"portraits": config}})["changeset"]
    revision = saved["revision"]
    first = _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": revision})
    assert len([change for change in first["changes"] if change["kind"] == "portrait_geometry"]) == 8
    assert len([item for item in first["members"] if item["root"] == "android"]) == 2
    assert upload("0", _offset_png((90, 110)), revision) != form0
    assert _response(case.new_app(), "POST", SUBJECT + "/replay", {"expectedRevision": revision}) == first


def test_unapproved_awakening_has_server_request_location(formal_authoring):
    case, app = formal_authoring, formal_authoring.new_app()
    data = deepcopy(case.data)
    data["skill"]["tiers"]["3"] = native_tier(3)
    data["awakening"] = {"awake": {"level": 1, "hpPerLargeNode": 23, "atkPerLargeNode": 7}}
    _response(app, "POST", CREATE, {**IDENTITY, "inputs": data})
    current = _response(app, "POST", f"/api/drafts/{CID}/speech", SPEECH)["changeset"]
    result = _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": current["revision"]}, status=400)
    assert result["serverRequest"]["location"] == f"character_awake_event/{CID}"
    assert "mission_char_awake_cnmod.json" in result["serverRequest"]["targets"]


def test_target_leaves_and_three_way_table_merge(formal_authoring):
    case = formal_authoring
    source = case.new_app().source
    with open_character_base(source) as base:
        table = CandidateTables(base)
        before = ordered({CID: leaf([["old 0", "old 1"]])})
        table.tables[T.TEXT] = ordered({CID: leaf([["new 0", "old 1"]])})
        table.merge(T.TEXT, before, ordered({CID: leaf([["old 0", "new 1"]])}))
        assert split_leaf(parse_node(table.raw(T.TEXT))[CID], T.TEXT) == [["new 0", "new 1"]]
        with pytest.raises(DraftError, match=rf"{T.TEXT}/{CID}/row 1/c0"):
            table.merge(T.TEXT, before, ordered({CID: leaf([["collision", "old 1"]])}))
