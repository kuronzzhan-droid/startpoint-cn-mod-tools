"""Exercise the real stage replay, K01 sources and P5 export with offline DevRun tools."""
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import wf_quest_lib as codec

from test_boss_behavior_stage import packed
from test_boss_model import row
from test_studio_boss_checks import request as shared_request
from test_studio_devrun import _wait_job, _write_fake_gate
from test_studio_devrun_export import put
from test_studio_stage_activity import activity, compose, PATH, QUEST as ADVENT_ID, SELECTOR
from test_studio_stage_draft import app, CREATE, FIRST, send
from test_studio_stage_encounter import base, INITIAL
from test_studio_stage_practice import practice_app, PRACTICE, SPEC
from wf.boss import schema as s
from wf.boss.esdl import transform
from wf.boss.scene_types import AQ
from wf.deliver.changeset import member_name, sha256
from wf.studio import devrun_export
from wf.studio.devrun import DevRunConfig, DevRunService
from wf.studio.devrun_candidate import manifest_hash
from wf.view.safety import local_output

LORD = s.QUEST_TABLES["boss_battle"]
SHARED = s.QUEST_TABLES["hard_multi"]
NATIVE_DSL = "battle/enemy/boss/native.esdl.amf3.deflate"

FAKE_WFCHECK = """
import hashlib, json, sys
from pathlib import Path

args = sys.argv[1:]

def option(key):
    return args[args.index(key) + 1]

root = Path(option("--dev-data-dir"))
files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in root.rglob("*") if p.is_file()}
if "validate" in args:
    print(json.dumps({"ok": True, "issues": [], "summary": {"files": files}}))
else:
    spec = json.loads(Path(option("--spec")).read_text("utf-8"))
    print(json.dumps({
        "ok": True, "questCategory": spec["quest_category"], "questId": spec["quest_id"],
        "runs": [{"seed": seed} for seed in option("--seed-list").split(",")],
        "summary": {"clearRate": 1.0, "files": files},
    }))
"""

FAKE_PLAYER = """
import hashlib, json, sys
from pathlib import Path

def option(key):
    return Path(sys.argv[sys.argv.index(key) + 1])

spec = json.loads(option("--pl-dev-battle").read_text("utf-8"))
root = option("--pl-dev-data-dir")
files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in root.rglob("*") if p.is_file()}
Path(spec["result_path"]).write_text(json.dumps({
    "outcome": "QuestClear", "questId": spec["quest_id"], "questCategory": spec["quest_category"],
    "files": files,
}), encoding="utf-8")
"""


def post(rig, op, data, status=200):
    response = rig.app.dispatch("POST", "/api/devrun/" + op, {}, data)
    payload = json.loads(response.body)
    assert response.status == status, payload
    return payload


def spec(category, quest):
    return {"quest_category": category, "quest_id": quest, "party": {}}


def mount(rig, kind):
    if kind == "advent_event":
        compose(rig.app)
        return SELECTOR
    if kind == "practice":
        created = send(rig.app, "POST", "/drafts", CREATE)
        identity = created["questId"]
        url = "/drafts/" + identity
        send(rig.app, "POST", url, {"operation": "stage_encounter", "expectedRevision": 1,
                                   "spec": {**INITIAL, "cooperative": False}})
        send(rig.app, "POST", url, {"operation": "stage_phases", "expectedRevision": 2,
                                   "spec": {"kind": "standard", "sourceEnemyCode": "standard", "level": 20}})
        send(rig.app, "POST", url, {"operation": "stage_encounter", "expectedRevision": 3,
                                   "spec": {"slots": [{"wave": "0", "mode": "single", "slot": 1, "kind": 0,
                                                       "code": created["allocation"]["boss"]}]}})
        send(rig.app, "POST", url, {"operation": "stage_practice", "expectedRevision": 4, "spec": SPEC})
        send(rig.app, "POST", url + "/save", {"expectedRevision": 5})
        return identity
    if kind == "hard_multi":
        created = send(rig.app, "POST", "/drafts", shared_request())
        return created["questId"]
    return "boss_battle:1/1/1"


@pytest.fixture
def rig(app, base, tmp_path, monkeypatch):
    activity.__wrapped__(app, base)
    practice_app.__wrapped__(app, base)
    source = app.source
    lord_row = row(124, {0: 111001, 2: "Lord fixture", 109: "one"})
    source.view.files[LORD] = codec.build_node({"1": {"1": {"1": lord_row}}})
    effective = source.stage_base
    effective.files[LORD] = source.view.files[LORD]
    effective.files[SHARED] = source.view.files[SHARED]
    effective.files[s.STANDARD_BOSS] = codec.build_node({"standard": {"30": "Boss,battle/enemy/boss/native"}})
    levels = codec.parse_node(effective.files[s.BOSS_LEVEL])
    effective.files[s.BOSS_LEVEL] = codec.build_node({**levels, "standard": "native,level"})
    tree = {"initialPosition": ["Absolute", "alt"], "animations": ["idle"],
            "forms": [{"states": [{"canonicalPath": 0, "animation": 0}]}]}
    effective.files[NATIVE_DSL] = packed(transform(tree, encode=True))
    store, unity_tree = tmp_path / "store", tmp_path / "unity-fixture"
    for logical, raw in effective.files.items():
        put(store, member_name("common", logical), raw)
    streaming = unity_tree / "Assets/StreamingAssets"
    streaming.mkdir(parents=True)
    with ZipFile(streaming / "bundle.zip", "w"), ZipFile(streaming / "wf-fullflow-supplement.zip", "w"):
        pass
    wfcheck, player = tmp_path / "check.py", tmp_path / "WFPort-fake.exe"
    wfcheck.write_text(FAKE_WFCHECK, encoding="utf-8")
    player.write_text(FAKE_PLAYER, encoding="utf-8")
    gate = _write_fake_gate(tmp_path, cap=1, real=1)
    config = DevRunConfig(wfcheck=wfcheck, player_exe=player, store_dir=store, unity_gate=gate / "unity_gate.py",
                          unity_tree=unity_tree, dev_root=tmp_path / "runtime", dev_data_root=tmp_path / "data")
    svc = DevRunService(app, config_loader=lambda: config, poll_interval=.05)
    app.devrun.service = svc
    output = tmp_path / "exports"
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", output)
    monkeypatch.setattr(devrun_export, "local_output", lambda value: local_output(value, tmp_path))
    return SimpleNamespace(app=app, config=config, gate=gate, output=output)


def binding(report):
    return {key: report[key] for key in ("revision", "draftHash")}


@pytest.mark.parametrize(("kind", "category", "table", "path"), [
    ("boss_battle", 2, LORD, ["1", "1", "1"]),
    ("advent_event", 7, AQ, list(PATH)),
    ("practice", 15, PRACTICE, [FIRST]),
    ("hard_multi", 26, SHARED, None),
])
def test_native_mapping_and_one_candidate_across_tools(rig, kind, category, table, path):
    subject = mount(rig, kind)
    ref = {"kind": "boss", "id": subject}
    validated = post(rig, "validate", ref)
    entry = validated["entry"]
    assert (entry["category"], entry["kind"], entry["logical"]) == (category, kind, table)
    assert entry["selector"] == kind + ":" + "/".join(entry["path"])
    if path is not None:
        assert entry["path"] == path
    ref.update(binding(validated))
    quest = entry["questId"]

    if category == 26:
        for op in ("simulate", "battle"):
            for submitted in (7, 26):
                blocked = post(rig, op, {**ref, "spec": spec(submitted, quest)}, status=400)
                assert "共同决战仅支持校验和导出" in blocked["error"]
        assert not (rig.config.dev_root / "jobs").exists()
    else:
        simulated = post(rig, "simulate", {**ref, "spec": spec(category, quest), "seedList": ["a", "b", "c"]})
        assert binding(simulated) == binding(validated) and simulated["entry"] == entry
        assert (simulated["questCategory"], simulated["questId"]) == (category, quest)
        assert [run["seed"] for run in simulated["runs"]] == ["a", "b", "c"]
        assert simulated["summary"]["files"] == validated["summary"]["files"]
        job = post(rig, "battle", {**ref, "spec": spec(category, quest)})
        (rig.gate / "real").write_text("0", encoding="utf-8")
        finished = _wait_job(rig.app.devrun.service, job, "completed", "failed")
        assert finished["status"] == "completed", finished
        assert binding(job) == binding(finished) == binding(validated)
        assert finished["entry"] == entry
        result = finished["result"]
        assert (result["questCategory"], result["questId"]) == (category, quest)
        assert result["files"] == validated["summary"]["files"]
        manifest = json.loads(Path(job["specPath"]).with_name("candidate.json").read_text("utf-8"))
        assert manifest_hash(manifest) == validated["draftHash"]
        assert manifest["entry"] == entry
    if category == 2:
        assert quest == 111001 and entry["group"] == "1/1"
        return

    exported = post(rig, "export", ref)
    assert exported["entry"] == entry and binding(exported) == binding(validated)
    assert manifest_hash(exported["candidate"]) == validated["draftHash"]
    for file in exported["files"]:
        assert sha256((Path(exported["output"]) / file["source"]).read_bytes()) == file["sha256"]
    if category == 26:
        assert entry["group"] == entry["path"][0]
        assert not any("advent_event" in file["logicalPath"] for file in exported["files"])
        return

    assert quest == (int(FIRST) if category == 15 else int(ADVENT_ID))
    assert entry["group"] == ("92" if category == 15 else PATH[0])
    assert simulated["baseline"]["kind"] == "absent"
    output = Path(exported["output"])
    by_logical = {file["logicalPath"]: file for file in exported["files"]}
    client = by_logical[table]
    assert client["destination"] == "overlay" and client["flags"] == ["battle"]
    assert client["base"][0]["sha256"] == client["draftBeforeSha256"]
    overlay_file = codec.parse_node((output / client["source"]).read_bytes())
    assert s.get_leaf(overlay_file, entry["path"]) is not None
    mirror = by_logical["assets/" + table.rsplit("/", 1)[-1].replace(".orderedmap", ".json")]
    assert mirror["destination"] == "server" and mirror["flags"] == ["battle"]
    diff = json.loads((output / "server-diff.json").read_text("utf-8"))
    assert any(f["target"] == mirror["logicalPath"] and f"/{quest}" in f["added"] for f in diff["files"])
    assert any(f["destination"] == "full" and f["logicalPath"].endswith("amf3.deflate")
               for f in exported["files"])
    if category == 15:
        phase, = entry["phaseRefs"]
        assert phase["logical"] == s.STANDARD_BOSS
        assert s.get_leaf(codec.parse_node((output / by_logical[s.STANDARD_BOSS]["source"]).read_bytes()),
                          phase["path"])
        assert by_logical[phase["resource"]]["destination"] == "full"


@pytest.mark.parametrize(("category", "quest_id"), [
    (15, 0), (15, -1), (15, 2147483648), (15, True), (15, "12x"), (7, 1200000), (15, 1),
])
def test_illegal_or_foreign_spec_stops_before_fake_player(rig, category, quest_id):
    subject = mount(rig, "practice")
    report = post(rig, "validate", {"kind": "boss", "id": subject})
    rejected = post(rig, "battle", {"kind": "boss", "id": subject, **binding(report),
                                   "spec": spec(category, quest_id)}, status=400)
    assert "quest_id" in rejected["error"] or rejected["logical"] == PRACTICE
    assert not (rig.config.dev_root / "jobs").exists()


def test_bad_subject_and_unmounted_stage_do_not_default_to_practice(rig):
    created = send(rig.app, "POST", "/drafts", CREATE)
    assert "entry" not in post(rig, "validate", {"kind": "boss", "id": created["questId"]})
    no_entry = post(rig, "battle", {"kind": "boss", "id": created["questId"], "spec": spec(15, 1)}, status=400)
    assert no_entry["keyPath"] == [created["allocation"]["quest"]]
    for identity in ("stage:0", "stage:-1", "stage:2147483648", "stage:abc", "stage:999999999", "boss_battle:0"):
        post(rig, "validate", {"kind": "boss", "id": identity}, status=400)


@pytest.mark.parametrize("drift", ["missing_dsl", "practice_leaf"])
def test_compiler_and_saved_snapshot_fail_with_table_key(rig, drift):
    subject = mount(rig, "practice")
    ref = {"kind": "boss", "id": subject}
    ref.update(binding(post(rig, "validate", ref)))
    store = rig.config.store_dir
    if drift == "missing_dsl":
        (store / member_name("common", NATIVE_DSL)).unlink()
        logical = s.STANDARD_BOSS
    else:
        location = store / member_name("common", PRACTICE)
        rows = codec.parse_node(location.read_bytes())
        location.write_bytes(codec.build_node({**rows, "98": rows["1"]}))
        logical = PRACTICE
    for op in ("validate", "export"):
        failed = post(rig, op, ref, status=400)
        assert failed["logical"] == logical and failed["keyPath"]
        assert logical in failed["error"]
    assert not rig.output.exists()


def test_candidate_uses_the_active_studio_version(rig):
    subject = mount(rig, "practice")
    ref = {"kind": "boss", "id": subject}
    ref.update(binding(post(rig, "validate", ref)))
    rig.app.source.view.tip = "1.4.237"
    failed = post(rig, "export", ref, status=400)
    assert "source version mismatch" in failed["error"]
    assert failed["keyPath"] == [FIRST]
    assert not rig.output.exists()


def test_server_drift_after_queue_blocks_fake_player(rig):
    subject = mount(rig, "advent_event")
    ref = {"kind": "boss", "id": subject}
    ref.update(binding(post(rig, "validate", ref)))
    job = post(rig, "battle", {**ref, "spec": spec(7, int(ADVENT_ID))})
    target = rig.app.server_dir / "assets/clear_reward.json"
    target.write_bytes(target.read_bytes() + b"\n")
    (rig.gate / "real").write_text("0", encoding="utf-8")
    finished = _wait_job(rig.app.devrun.service, job, "completed", "failed")
    assert finished["status"] == "failed"
    assert "assets/clear_reward.json" in finished["error"]
    assert not Path(finished["resultPath"]).exists()
