"""Offline acceptance for new Studio character drafts and their P5 release inputs."""
from base64 import b64encode
from copy import deepcopy
from dataclasses import replace
from functools import partial
import json
import os
from pathlib import Path
from shutil import which
from zipfile import ZipFile

import pytest

import wf_assets
from test_studio_ability_text import PRIVATE_STRING, attach, native_row
from test_studio_character_authoring import (CREATE, DONOR, RANK_MIRROR, SPEECH,
                                             _offset_png, _png, _response, formal_authoring)
from test_studio_character_values import template_row
from test_studio_devrun_export import put
from test_studio_m4a1_voice import PRIVATE_VOICE, _audio_frame
from test_studio_pixel_workshop import complete_family
from test_studio_portrait_upload_backdrop import new_portrait
from wf.balance.rows import split_leaf
from wf.boss.edit_state import merge_keys
from wf.deliver.changeset import member_name
from wf.studio import devrun_export
from wf.studio.character_authoring_base import CharacterBase
from wf.studio.character_values import CHARACTER_LEVEL, LEVEL_CAP, load_level_rules
from wf.studio.clone_server import SERVER_FILES, SERVER_OVERRIDES, server_files
from wf.studio.clone_tables import T, insert, leaf, rows, server_entries
from wf.studio.devrun import DevRunService, compile_dev_draft
from wf.studio.devrun_base import open_unity_base
from wf.studio.devrun_candidate import manifest_hash
from wf.studio.drafts import DraftError, DraftStore, sha256
from wf.studio.pixel_workshop import family_paths
from wf.studio.server import StudioApp
from wf.studio.speech import voice_logical
from wf.text.model import CUSTOM
from wf.view.layout import mode_col
from wf.view.safety import local_output

SEEDS = ["c13-seed-1", "c13-seed-2", "c13-seed-3"]
IDENTITIES = {3: ("199053", "c13_low"), 5: ("199055", "c13_high")}
SERVER_RANK = {name for group in SERVER_OVERRIDES.values() for name in group}


def _json(value):
    return json.loads(value.read_bytes())


def _post(app, endpoint, body, **kwargs):
    return _response(app, "POST", endpoint, body, **kwargs)


def _new_app(case, cfg, draft_root, output, monkeypatch):
    app = StudioApp(case.new_app().source, drafts=DraftStore(draft_root),
                    server_dir=case.server, screenshot_dirs=[])
    app.devrun.service = DevRunService(app, config_loader=lambda: cfg)
    monkeypatch.setattr("wf.studio.devrun.load_devrun_config", lambda: cfg)
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", output)
    monkeypatch.setattr(devrun_export, "local_output", partial(local_output, root=output.parent))
    return app


def _program(code, rarity, tier=1):
    return f"battle/action/skill/action/rare{rarity}/{code}${code}_{tier}"


def _ability_request(cid, code, rarity, runtime_rows=None):
    def row(table, key):
        if runtime_rows is None:
            return native_row(table, key)
        return [key, *runtime_rows[table][1:]]

    return {
        "operations": [
            attach("ability", cid + "1", 1,
                   native_row("ability", code + "_1", invoke=(PRIVATE_STRING, _program(code, rarity)))),
            attach("leader_ability", cid, 0, row("leader_ability", code)),
            *([attach("ability", cid + "4", 4, row("ability", code + "_4"))] if rarity == 5 else []),
        ],
        "text": {"character_text": {"10": {"old": "", "new": "Trial leader"}},
                 "custom_ability_string": {PRIVATE_STRING: {"old": None, "new": "Trial strike"}}},
    }


def _inputs(case, rarity, app, cfg, real):
    data = deepcopy(case.data)
    base = data["base"]
    base["identity"]["rarity"] = rarity
    if not real and rarity == 5:
        base["templateId"] = "125"
    data["text"] = {"name": f"C13 {rarity}-star sample", "title": "Offline fixture"}
    data["rankText"] = rarity == 5
    families = ("pixelart", "special") if rarity == 5 else ("pixelart",)
    runtime_rows = None
    with open_unity_base(cfg, version=app.source.version) as unity:
        effective = CharacterBase(unity, app.source).source
        if real:
            donor_id, donor = next(
                (cid, native[0]) for cid, native in effective.table("character").items()
                if len(native[0]) == 37 and native[0][2:4] == [str(rarity), "0"]
                and native[0][26] == "Supporter"
                and all(unity.read(path) is not None for f in families for path in family_paths(native[0][0], f))
            )
            base["templateId"] = donor_id
            media = {family: [unity.read(path) for path in family_paths(donor[0], family)]
                     for family in families}
            # Use native continuous-effects rows; the synthetic default rows
            # are only suitable for testing the shape of the editing requests.
            runtime_rows = {
                table: next(row for blob in unity.tables.read(path).rows.values()
                            for row in split_leaf(blob, path)
                            if row[awake_column] == "0" and row[mode_col(table)] == "1")
                for table, path, awake_column in (("ability", T.ABILITY, 3), ("leader_ability", T.LEADER, 1))
            }
        else:
            media = {family: complete_family(family) for family in families}
        cap = load_level_rules(rarity, level_cap=effective.raw(LEVEL_CAP),
                               character_level=effective.raw(CHARACTER_LEVEL)).max_level
    base["growth"] = {"levels": [[lv, 100 + lv * 20, 20 + lv * 9] for lv in range(1, cap + 1)]}
    if rarity == 5:
        data["mana"]["boards"]["2"] = [{**data["mana"]["boards"]["1"][0], "slot": 1}]
        data["mana"]["board2Window"] = ["2020-01-01 00:00:00", "2099-01-01 00:00:00"]
    return (data, {family: [b64encode(raw).decode() for raw in values] for family, values in media.items()},
            runtime_rows)


def _author(app, rarity, data, pixels, order, monkeypatch, portrait=None, runtime_rows=None):
    cid, code = IDENTITIES[rarity]
    identity = {"characterId": cid, "code": code}
    subject, media = f"{CREATE}/{cid}", f"/api/drafts/{cid}"
    assert _post(app, CREATE, identity, query={"preview": ["true"]})["available"]
    assert app.ops.store.load(cid) is None
    blank = _post(app, CREATE, identity)["changeset"]
    _post(app, CREATE, {**identity, "expectedRevision": blank["revision"],
                       "inputs": data, "allowIncomplete": True})
    speech = deepcopy(SPEECH)
    speech["rows"][0][4] = PRIVATE_VOICE
    audio = _audio_frame() * 3
    monkeypatch.setattr("wf.studio.voice.convert", lambda *_: (audio, {"sampleRate": 44100}))
    for step in order:
        rev = app.ops.store.load(cid)["revision"]
        if step == "ability":
            _post(app, media + "/ability", {**_ability_request(cid, code, rarity, runtime_rows), "expectedRevision": rev})
        elif step == "pixels":
            _post(app, subject + "/pixels", {"expectedRevision": rev, "families": pixels})
        else:
            _post(app, media + "/speech", speech)
            _post(app, media + "/voice", {"voice": PRIVATE_VOICE, "audio": b64encode(audio).decode(),
                                         "filename": "take.mp3"})
    rev = app.ops.store.load(cid)["revision"]
    inputs = {}
    if portrait is not None:
        layout, templates = portrait
        sources = {
            form: _post(app, f"{subject}/portraits/{form}", {
                "expectedRevision": rev, "png": b64encode(raw).decode()})["sha256"]
            for form, raw in (("0", _png((64, 96))), ("1", _offset_png((72, 120))))
        }
        inputs = {"portraits": {"layoutCode": layout, "templates": templates, "sources": sources}}
    saved = _post(app, CREATE, {**identity, "expectedRevision": rev, "inputs": inputs})["changeset"]
    assert saved["savedRevision"] == saved["revision"]
    return saved


def _assert_server_mirrors(exported, root, server_dir, client, cid, has_rank):
    rows_expected = server_entries(client, cid)
    if has_rank:
        rows_expected[RANK_MIRROR] = rows_expected["cdndata/character_text.json"]
    diff = {entry["target"]: entry for entry in _json(root / "server-diff.json")["files"]}
    assert set(diff) == set(rows_expected)
    for target, projection in rows_expected.items():
        prior = (server_dir / target).read_bytes()
        entry = diff[target]
        result = (root / entry["source"]).read_bytes()
        assert entry["added"] == [f"/{cid}"] and entry["replaced"] == entry["removed"] == []
        assert entry["before_sha256"] == sha256(prior) == exported["candidate"]["serverBefore"][target]
        assert result == merge_keys(prior, projection)
        final = json.loads(result)
        assert all(final[key] == value for key, value in json.loads(prior).items())
        assert (server_dir / target).read_bytes() == prior


def _accept(app, case, rarity, saved, *, simulate_first, evidence=None):
    cid, code = IDENTITIES[rarity]
    subject = f"{CREATE}/{cid}"
    assert _response(app, "GET", subject)["changeset"] == saved
    presets = _response(app, "GET", "/api/devrun/presets", query={"characterId": [cid]})
    assert presets["defaultParty"]["characters"][0] == presets["soloParty"]["characters"][0]
    assert presets["soloParty"]["characters"][0]["id"] == int(cid)
    candidate = {"kind": "character", "id": cid, "revision": saved["revision"], "draftHash": presets["draftHash"]}
    spec = {"quest_category": 15, "quest_id": 1, "party": presets["soloParty"], "skill_demo": False,
            "auto": True, "time_limit_sec": 35}
    validate = lambda: _post(app, "/api/devrun/validate", candidate)
    simulate = lambda: _post(app, "/api/devrun/simulate", {**candidate, "spec": spec, "seedList": SEEDS})
    if simulate_first:
        simulated, report = simulate(), validate()
    else:
        report, simulated = validate(), simulate()
    if evidence is not None:
        for name, result in (("validate", report), ("simulate", simulated)):
            (evidence / f"{name}.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    assert report["ok"] and report["issues"] == [], report
    assert simulated["ok"] and simulated["baseline"] == {"kind": "absent", "characterId": cid}, [run.get("exception") for run in simulated["runs"]]
    assert [run["seed"] for run in simulated["runs"]] == SEEDS
    assert all(any(actor["characterId"] == int(cid) and actor["totalDamage"] > 0
                   for actor in run["byCharacter"]) and not run.get("exception") for run in simulated["runs"])
    exported = _post(app, "/api/devrun/export", candidate)
    for result in (presets, report, simulated, exported):
        assert result["draftHash"] == candidate["draftHash"]
        assert result["revision"] == candidate["revision"]
        assert result["baseSnapshotSha256"] == presets["baseSnapshotSha256"]
    assert manifest_hash(exported["candidate"]) == candidate["draftHash"]
    output = Path(exported["output"])
    client = {}
    for item in exported["files"]:
        raw = (output / item["source"]).read_bytes()
        assert sha256(raw) == item["sha256"]
        if item["destination"] != "server":
            name = item["logicalPath"]
            assert raw == (Path(report["devDataDir"]) / name).read_bytes()
            assert raw == (Path(simulated["devDataDir"]) / name).read_bytes()
            client[name] = raw
    assert set(exported["counts"]) == {"overlay", "full", "server"}
    assert all(exported["counts"].values())
    assert not any("certificate" in item["flags"] for item in exported["files"])
    assert (T.CHAR in client and T.MANA_BOARD in client and T.MANA_NODE in client and T.SPEECH in client)
    assert PRIVATE_STRING in rows(client[CUSTOM])
    assert wf_assets.mp3_decode(client[voice_logical(code, PRIVATE_VOICE)]) == _audio_frame() * 3
    assert set(family_paths(code, "pixelart")) <= client.keys()
    assert all((path in client) == (rarity == 5) for path in family_paths(code, "special"))
    _assert_server_mirrors(exported, output, case.server, client, cid, rarity == 5)
    if evidence is not None:
        (evidence / "export.json").write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
    return {"client": client, "binding": candidate, "spec": spec, "validate": report,
            "simulate": simulated, "export": exported}


def _prepare_fixture(case, new_portrait):
    _, baseline, templates, masks = new_portrait
    for (asset_root, logical), raw in baseline.items():
        put(case.cfg.store_dir, member_name(asset_root, logical), raw)
    with ZipFile(case.cfg.unity_tree / "Assets/StreamingAssets/wf-fullflow-supplement.zip", "w"):
        pass
    with open_unity_base(case.cfg) as unity:
        for logical in (T.CHAR, T.TEXT):
            raw = unity.read(logical)
            donor = leaf([template_row(5, 0)]) if logical == T.CHAR else rows(
                unity.read(logical.replace(".orderedmap", "_bundled.orderedmap")))[DONOR]
            put(case.cfg.store_dir, member_name("common", logical), insert(raw, {"125": donor}, logical))
    # C03's overlays are sparse. Add unrelated rank keys so the old-value check is meaningful.
    for name in SERVER_RANK - {RANK_MIRROR}:
        path = case.server / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{"126": []}\n')
    return "layout", templates, masks


def _write_masks(app, masks):
    import numpy as np

    p = app.ops.store.root / "_cache/official-shape-masks.npz"
    p.parent.mkdir(parents=True, exist_ok=True)
    np.savez(p, **masks)
    p.with_suffix(".json").write_text(json.dumps({"sha256": sha256(p.read_bytes())}), encoding="utf-8")


def _other_order(result):
    runs = [{key: value for key, value in run.items() if key != "elapsedWallMs"}
            for run in result["simulate"]["runs"]]
    return result["client"], result["spec"], runs, result["export"]["candidate"]["servers"]


def _reopen(case, cfg, root, monkeypatch):
    return _new_app(case, cfg, root / "d", root / "e", monkeypatch)


def _fake_wfcheck(root):
    path = root / "check.py"
    path.write_text("""import json, sys
from pathlib import Path
a = sys.argv
def option(name): return a[a.index(name) + 1]
d = Path(option("--dev-data-dir"))
assert (d / "master/character/character.orderedmap").is_file()
if "validate" in a:
    print(json.dumps({"ok": True, "issues": [], "summary": {}}))
else:
    spec = json.loads(Path(option("--spec")).read_bytes())
    cid = spec["party"]["characters"][0]["id"]
    print(json.dumps({"ok": True, "summary": {}, "runs": [
        {"seed": seed, "byCharacter": [{"characterId": cid, "totalDamage": 1}]}
        for seed in option("--seed-list").split(",")]}))
""", encoding="utf-8")
    return path


@pytest.mark.parametrize("rarity", [3, 5])
def test_offline_character_draft_orders(formal_authoring, new_portrait, tmp_path, monkeypatch, rarity):
    case = formal_authoring
    layout, templates, masks = _prepare_fixture(case, new_portrait)
    wfcheck = _fake_wfcheck(tmp_path)
    results = []
    for i, order in enumerate((("ability", "speech", "pixels"), ("pixels", "speech", "ability"))):
        root = tmp_path / str(i)
        cfg = replace(case.cfg, wfcheck=wfcheck, dev_root=root / "r", dev_data_root=root / "l")
        app = _reopen(case, cfg, root, monkeypatch)
        _write_masks(app, masks)
        data, pixels, _ = _inputs(case, rarity, app, cfg, real=False)
        saved = _author(app, rarity, data, pixels, order, monkeypatch, (layout, templates))
        reopened = _reopen(case, cfg, root, monkeypatch)
        assert _post(reopened, f"{CREATE}/{saved['characterId']}/replay",
                     {"expectedRevision": saved["revision"]})["members"]
        results.append(_accept(reopened, case, rarity, saved, simulate_first=bool(i)))
    assert _other_order(results[0]) == _other_order(results[1])


def test_formal_export_rejects_any_mutated_mirror_key(formal_authoring, tmp_path, monkeypatch):
    case, rarity = formal_authoring, 3
    cid, _ = IDENTITIES[rarity]
    app = _reopen(case, case.cfg, tmp_path, monkeypatch)
    data, pixels, _ = _inputs(case, rarity, app, case.cfg, real=False)
    data["rankText"] = True
    _author(app, rarity, data, pixels, ("ability", "speech", "pixels"), monkeypatch)
    candidate = compile_dev_draft(app, "character", cid, config=case.cfg)
    assert set(candidate.servers) == {*SERVER_FILES, RANK_MIRROR}
    for target, original in candidate.servers.items():
        broken = merge_keys(original, {"124": ["corrupted old value"]})
        rejected = replace(candidate, servers={**candidate.servers, target: broken})
        with pytest.raises(DraftError) as exc:
            devrun_export._server_entries(rejected, case.server, tmp_path / "invalid")
        assert f"{target}/124" in str(exc.value)



@pytest.mark.parametrize("missing", ["string", "action", "audio"])
def test_character_closure_diagnostics(formal_authoring, tmp_path, monkeypatch, missing):
    case, cid, code = formal_authoring, *IDENTITIES[3]
    cfg = replace(case.cfg, wfcheck=_fake_wfcheck(tmp_path))
    app = _reopen(case, cfg, tmp_path, monkeypatch)
    data, _, _ = _inputs(case, 3, app, cfg, real=False)
    saved = _post(app, CREATE, {"characterId": cid, "code": code, "inputs": data})["changeset"]
    if missing == "audio":
        speech = deepcopy(SPEECH)
        speech["rows"][0][4] = PRIVATE_VOICE
        revision = _post(app, f"/api/drafts/{cid}/speech", speech)["changeset"]["revision"]
        error = _post(app, "/api/devrun/validate", {"kind": "character", "id": cid, "revision": revision},
                      status=400)["error"]
        assert cid in error and voice_logical(code, PRIVATE_VOICE) in error and "第 1 行" in error
    else:
        request = {**_ability_request(cid, code, 3), "expectedRevision": saved["revision"]}
        if missing == "string":
            del request["text"]["custom_ability_string"]
            expected = PRIVATE_STRING
        else:
            expected = _program(code, 3) + "_missing"
            request["operations"][0] = attach("ability", cid + "1", 1,
                native_row("ability", code + "_1", invoke=(PRIVATE_STRING, expected)))
        error = _post(app, f"/api/drafts/{cid}/ability", request, status=400)["error"]
        assert expected in error and cid + "1" in error and "InvokeSkill" in error
        assert app.ops.store.load(cid) == saved


def _prebuilt_config(case, root):
    headless = os.environ.get("WF_C13_HEADLESS")
    repo = os.environ.get("WF_C13_REPO")
    store = os.environ.get("WF_C13_STORE")
    if not (headless and repo and store):
        pytest.skip("set WF_C13_HEADLESS, WF_C13_REPO and WF_C13_STORE for the prebuilt P3 acceptance")
    headless, repo, store = map(Path, (headless, repo, store))
    assert which("dotnet") and (headless / "obj/runner/WfCheck.dll").is_file()
    assert (repo / "UnityProject-ws0/Assets/StreamingAssets/bundle.zip").is_file()
    assert (store / "production").is_dir()
    return replace(case.cfg, repo=repo, unity_tree=repo / "UnityProject-ws0", store_dir=store,
                   wfcheck=Path(__file__).parent / "fixtures/character-authoring/run_wfcheck.py",
                   dev_root=root / "r", dev_data_root=root / "l")


@pytest.mark.parametrize("rarity", [3, 5])
def test_prebuilt_p3_character_acceptance(formal_authoring, tmp_path, monkeypatch, rarity):
    case = formal_authoring
    cfg = _prebuilt_config(case, tmp_path)
    app = _reopen(case, cfg, tmp_path, monkeypatch)
    data, pixels, runtime_rows = _inputs(case, rarity, app, cfg, real=True)
    saved = _author(app, rarity, data, pixels, ("ability", "pixels", "speech"), monkeypatch,
                    runtime_rows=runtime_rows)
    accepted = _accept(_reopen(case, cfg, tmp_path, monkeypatch), case, rarity, saved, simulate_first=False,
                       evidence=tmp_path)
    read_only_server = os.environ.get("WF_C13_SERVER")
    if read_only_server:
        # This read-only projection accepts the installed CDN junction. Studio export
        # still takes a contained mirror root and independently verifies the preimages.
        client, cid = accepted["client"], saved["characterId"]
        server_root = Path(read_only_server)
        projected, before_shas = server_files(client, cid, server_root)
        assert set(projected) == {"assets/" + name for name in SERVER_FILES}
        if rarity == 5:
            target = "assets/" + RANK_MIRROR
            original = (server_root / target).read_bytes()
            projection = {cid: json.loads(projected["assets/cdndata/character_text.json"])[cid]}
            assert cid not in json.loads(original)
            projected[target], before_shas[target] = merge_keys(original, projection), sha256(original)
        evidence = {}
        for target, raw in projected.items():
            original = (server_root / target).read_bytes()
            assert before_shas[target] == sha256(original)
            original_rows = json.loads(original)
            after_rows = json.loads(raw)
            assert set(after_rows) == {*original_rows, cid}
            assert raw == merge_keys(original, {cid: after_rows[cid]})
            evidence[target] = {"oldKeys": len(original_rows), "beforeSha256": before_shas[target]}
        (tmp_path / "server-readback.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
