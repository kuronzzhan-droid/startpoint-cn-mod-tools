"""C11 joins the C12A compiled candidate to P3, P1 and P5."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import time
from zipfile import ZipFile

from test_studio_character_authoring import CID, CODE, CREATE, IDENTITY, SPEECH, _response, formal_authoring
from test_studio_devrun import _write_fake_player, write_fake_gate
from wf.studio import devrun_export
from wf.studio.clone_tables import T
from wf.studio.devrun import DevRunService, UnityGateAdapter
from wf.studio.drafts import sha256


def _configure(case, app, root, monkeypatch):
    wfcheck = root / "headless.py"
    wfcheck.write_text(
        """import json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from wf.studio.clone_tables import rows
args = sys.argv[1:]
def value(flag):
    return args[args.index(flag) + 1]
if "validate" in args:
    print(json.dumps({"ok": True, "issues": [], "summary": {}}))
else:
    spec = json.loads(Path(value("--spec")).read_text(encoding="utf-8"))
    cid = str(spec["party"]["characters"][0]["id"])
    if "--dev-data-dir" in args:
        overlay = Path(value("--dev-data-dir")) / "master/character/character.orderedmap"
        assert cid in rows(overlay.read_bytes())
    seeds = value("--seed-list").split(",")
    runs = [{"seed": seed, "byCharacter": [{"characterId": int(cid), "totalDamage": 100 + i}]}
            for i, seed in enumerate(seeds)]
    print(json.dumps({"ok": True, "runs": runs, "summary": {"seeds": len(runs)},
                      "baselineDir": value("--baseline-dir") if "--baseline-dir" in args else None}))
""", encoding="utf-8")
    player = root / "player.py"
    _write_fake_player(player, root / "player-args.json")
    cfg = replace(case.cfg, wfcheck=wfcheck, player_exe=player,
                  dev_data_root=root / "dev-data", dev_root=root / "dev-root")
    app.devrun.service = DevRunService(app, config_loader=lambda: cfg,
        gate_factory=lambda _: UnityGateAdapter(write_fake_gate(root / "slots")))
    with ZipFile(case.cfg.unity_tree / "Assets/StreamingAssets/wf-fullflow-supplement.zip", "w"):
        pass
    # Leave room for generated action paths under the Windows pytest temp root.
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", root.parent / "c11-out")
    monkeypatch.setattr(devrun_export, "local_output", lambda path: path.resolve())


def test_formal_presets_and_export_share_candidate(formal_authoring, tmp_path, monkeypatch):
    case, app = formal_authoring, formal_authoring.new_app()
    _configure(case, app, tmp_path, monkeypatch)
    _response(app, "POST", CREATE, {**IDENTITY, "inputs": case.data})
    saved = _response(app, "POST", f"/api/drafts/{CID}/speech", SPEECH)["changeset"]
    inputs = {"kind": "character", "id": CID, "revision": saved["revision"]}
    presets = _response(app, "GET", "/api/devrun/presets",
                        query={"characterId": [CID], "revision": [str(saved["revision"])]})
    assert presets["revision"] == saved["revision"]
    first = {"id": int(CID), "level": 100, "over_limit_step": 8, "evolution_level": 1,
             "mana_node_ids": [int(CID) * 2000 + 213], "awake": False}
    assert presets["defaultParty"]["characters"][0] == presets["soloParty"]["characters"][0] == first
    assert presets["soloParty"]["characters"][1:] == [None, None]
    assert all(slot is None or slot["id"] in (123, 124)
               for slot in presets["defaultParty"]["characters"][1:])
    inputs["draftHash"] = presets["draftHash"]
    report = _response(app, "POST", "/api/devrun/validate", inputs)
    assert report["draftHash"] == inputs["draftHash"]
    for preset in ("defaultParty", "soloParty"):
        spec = {"quest_id": 1, "party": presets[preset]}
        body = {**inputs, "spec": spec, "seedList": ["c11-1", "c11-2", "c11-3"]}
        simulated = _response(app, "POST", "/api/devrun/simulate", body)
        assert simulated["draftHash"] == report["draftHash"]
        assert simulated["baseline"]["kind"] == "absent" and simulated["baselineDir"] is None
        assert all(run["byCharacter"][0]["characterId"] == int(CID)
                   and run["byCharacter"][0]["totalDamage"] > 0 for run in simulated["runs"])
        assert len(simulated["runs"]) == 3
    created = _response(app, "POST", "/api/devrun/battle", {**inputs, "spec": spec})
    assert created["revision"] == report["revision"] and created["draftHash"] == report["draftHash"]
    expected = json.loads(Path(created["specPath"]).read_bytes())
    expected.pop("result_path")
    assert expected == simulated["spec"]
    assert sha256((Path(created["devDataDir"]) / T.CHAR).read_bytes()) == sha256(
        (Path(report["devDataDir"]) / T.CHAR).read_bytes())
    deadline = time.monotonic() + 10
    job = created
    while job["status"] in ("queued", "starting", "running") and time.monotonic() < deadline:
        time.sleep(0.05)
        job = _response(app, "GET", f"/api/devrun/jobs/{created['id']}")
    assert job["status"] == "completed", job
    result = _response(app, "POST", "/api/devrun/export", inputs)
    assert result["revision"] == saved["revision"] and result["draftHash"] == report["draftHash"]
    files = {(item["destination"], item["logicalPath"]): item for item in result["files"]}
    assert ("overlay", T.CHAR) in files and ("server", "character.json") in files
    assert any(kind == "full" and CODE in logical for kind, logical in files)
    for (kind, logical), item in files.items():
        assert sha256((Path(result["output"]) / item["source"]).read_bytes()) == item["sha256"]
        if kind != "server":
            assert sha256((Path(report["devDataDir"]) / logical).read_bytes()) == item["sha256"]
    delta = json.loads((Path(result["output"]) / "server-diff.json").read_bytes())
    assert any(item["target"] == "character.json" and f"/{CID}" in item["added"] for item in delta["files"])

    edited = deepcopy(case.data["base"])
    edited["growth"]["overrides"] = [[100, 2000, 1100]]
    newer = _response(app, "POST", CREATE, {**IDENTITY, "expectedRevision": saved["revision"],
                     "inputs": {"base": edited}})["changeset"]
    next_presets = _response(app, "GET", "/api/devrun/presets", query={"characterId": [CID]})
    assert next_presets["draftHash"] != report["draftHash"]
    assert _response(app, "POST", "/api/devrun/export", inputs, status=400)["error"]
    second = {**body, "revision": newer["revision"], "draftHash": next_presets["draftHash"],
              "spec": {**spec, "party": next_presets["soloParty"]},
              "baselineDraftHash": report["draftHash"]}
    compared = _response(app, "POST", "/api/devrun/simulate", second)
    assert not compared["cached"] and compared["baseline"]["draftHash"] == report["draftHash"]
    assert [run["seed"] for run in compared["baseline_runs"]] == ["c11-1", "c11-2", "c11-3"]
    assert all(run["byCharacter"][0]["characterId"] == int(CID) for run in compared["baseline_runs"])

    previous = Path(simulated["devDataDir"]) / T.CHAR
    previous.write_bytes(b"tampered")
    assert _response(app, "POST", "/api/devrun/simulate", second, status=400)["error"]
    reference = {key: value for key, value in second.items() if key != "baselineDraftHash"}
    reference["baselineCharacterId"] = "123"
    compared = _response(app, "POST", "/api/devrun/simulate", reference)
    assert compared["baseline"] == {"kind": "reference", "characterId": "123"}
    assert all(run["byCharacter"][0]["characterId"] == 123 for run in compared["baseline_runs"])

    omitted = {**body, "revision": newer["revision"], "draftHash": next_presets["draftHash"],
               "spec": {"quest_id": 1, "party": {"characters": [{"id": 123}]}}}
    for operation in ("simulate", "battle"):
        assert str(CID) in _response(app, "POST", f"/api/devrun/{operation}", omitted, status=400)["error"]
