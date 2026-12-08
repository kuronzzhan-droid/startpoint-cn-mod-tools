"""K02 candidate identity, comparison, queue and release integration."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from contextlib import contextmanager
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from wf.boss.schema import NODE, QUEST_TABLES
from wf.deliver.changeset import member_name, sha256
from wf.studio import devrun, devrun_export
from wf.studio.devrun import CompiledDevDraft, DevRunConfig, DevRunService, compile_dev_draft
from wf.studio.devrun_base import open_unity_base
from wf.studio.devrun_candidate import manifest_hash
from wf.studio.devrun_routes import DevRunRoutes
from wf.studio.drafts import DraftError
from test_studio_devrun import _minimal_app, _write_dummy_draft
from test_studio_devrun_export import put
from test_studio_pf_catalog import table


PRACTICE = QUEST_TABLES["practice"]
BOSS = QUEST_TABLES["boss_battle"]
NEW_LOGICAL = "battle/terrain/fixture/added.amf3.deflate"


def spec(quest_id, category=15):
    return {"quest_category": category, "quest_id": quest_id, "party": {"characters": [{"id": 111003}]}}


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path / "exports"
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", root)
    monkeypatch.setattr(devrun_export, "local_output", lambda path: path)
    tree = tmp_path / "tree"
    store = tmp_path / "store"
    streaming = tree / "Assets/StreamingAssets"
    streaming.mkdir(parents=True)
    for name in ("bundle.zip", "wf-fullflow-supplement.zip"):
        with ZipFile(streaming / name, "w"):
            pass
    old = table({"1": ["old"], "2": ["another"]})
    for logical in (PRACTICE, BOSS, NODE):
        put(store, member_name("common", logical), old)
    wfcheck = tmp_path / "wfcheck.py"
    wfcheck.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "assert 'validate' in sys.argv\n"
        "assert Path(sys.argv[sys.argv.index('--dev-data-dir')+1]).is_dir()\n"
        "print(json.dumps({'ok': True, 'issues': [], 'summary': {}}))\n", encoding="utf-8")
    config = DevRunConfig(wfcheck=wfcheck, player_exe=tmp_path / "fake_player.py",
                         unity_tree=tree, store_dir=store, dev_root=tmp_path / "runtime",
                         dev_data_root=tmp_path / "materialized")
    draft = CompiledDevDraft("boss", "practice:3", "boss-practice-3", 4, {
        PRACTICE: table({"1": ["old"], "2": ["another"], "3": ["new"]}),
        BOSS: b"certificate quest", NODE: b"certificate node", NEW_LOGICAL: b"first terrain",
    }, {}, {}, base_version="fixture-v1")
    state = [draft]
    app = SimpleNamespace(devrun_compilers={"boss": lambda *_: state[0]}, server_dir=tmp_path / "server")
    return SimpleNamespace(app=app, config=config, drafts=state, root=root)


def test_same_new_reference_and_bad_baseline(candidate, monkeypatch, tmp_path):
    cfg = candidate.config
    svc = DevRunService(candidate.app, config_loader=lambda: cfg)
    calls = []

    def simulate(_cfg, _tool, cmd, _cancel):
        read = lambda flag: cmd[cmd.index(flag) + 1] if flag in cmd else None
        inputs = json.loads(Path(read("--spec")).read_bytes())
        qid = inputs["quest_id"]
        seeds = read("--seed-list").split(",")
        runs = [{"seed": seed, "exception": None} for seed in seeds]
        payload = {"ok": True, "runs": runs, "summary": {"totalDamage": {"mean": 10 * qid}}}
        baseline = read("--baseline-dir")
        if baseline == "default":
            payload.update(baseline_runs=runs, baseline_summary={"totalDamage": {"mean": 4}},
                           comparison={"totalDamageMeanDelta": 6})
        elif baseline:
            payload.update(ok=False, baseline_runs=[{"exception": "bad overlay\nstack"}],
                           comparison={"totalDamageMeanDelta": 6})
        calls.append((qid, seeds, read("--dev-data-dir"), baseline))
        return payload

    monkeypatch.setattr(svc, "_simulate_process", simulate)
    fixed = ["s1", "s2", "s3"]
    run = lambda qid, **kwargs: svc.simulate("boss", "practice:3", spec=spec(qid), seed_list=fixed, **kwargs)
    old = run(1)
    assert old["baseline"] == {"kind": "same", "questCategory": 15, "questId": 1}
    assert old["comparison"]["totalDamageMeanDelta"] == 6
    assert run(1)["cached"]
    assert len(calls) == 1

    new = run(3)
    assert new["ok"] and new["baseline"] == {"kind": "absent", "questCategory": 15, "questId": 3}
    assert new.get("comparison") is None and calls[-1][-1] is None
    assert old["draftHash"] == new["draftHash"]

    reference = run(3, baseline_quest={"questCategory": 15, "questId": 2})
    assert reference["baseline"] == {"kind": "reference", "questCategory": 15, "questId": 2}
    assert reference["comparison"]["totalDamageMeanDelta"] == 10
    assert [call[0] for call in calls[-2:]] == [3, 2]
    assert all(call[1] == fixed for call in calls[-2:])
    assert calls[-2][2] and calls[-1][2] is None
    assert run(3, baseline_quest={"quest_category": 15, "quest_id": 2})["cached"]
    assert run(3, baseline_quest={"quest_category": 15, "quest_id": 1})["comparison"]["totalDamageMeanDelta"] == 20
    with pytest.raises(DraftError, match="practice_quest.orderedmap#99"):
        run(3, baseline_quest={"quest_category": 15, "quest_id": 99})
    with pytest.raises(DraftError, match="目录不存在"):
        run(3, baseline_dir=str(tmp_path / "missing"))
    put(tmp_path / "explicit", "readme.txt", b"not a baseline")
    with pytest.raises(DraftError, match="缺少逻辑数据"):
        run(3, baseline_dir=str(tmp_path / "explicit"))
    put(tmp_path / "explicit", PRACTICE, b"invalid rows")
    bad = run(3, baseline_dir=str(tmp_path / "explicit"))
    assert bad["baseline"]["kind"] == "invalid" and bad["baselineError"] == "bad overlay"
    assert not bad["ok"] and bad["comparison"] is None and bad["summary"]["totalDamage"]["mean"] == 30
    with pytest.raises(DraftError, match="共同决战仅支持"):
        svc.simulate("boss", "practice:3", spec=spec(3, 26))
    for category in ({}, "-2", "1-5", 0, 2.5):
        with pytest.raises(DraftError, match="spec.quest_category"):
            svc.simulate("boss", "practice:3", spec=spec(3, category))


def test_snapshot_drift_and_same_bytes_with_new_revision(candidate):
    cfg = candidate.config
    svc = DevRunService(candidate.app, config_loader=lambda: cfg)
    first = svc.validate("boss", "practice:3")
    assert svc.validate("boss", "practice:3")["cached"]
    with open_unity_base(cfg) as base:
        consumed = base.tables.snapshot(PRACTICE, compat_name="PracticeQuestTable")
    candidate.drafts[0] = replace(candidate.drafts[0], base_inputs=consumed, revision=5)
    second = svc.validate("boss", "practice:3")
    assert second["revision"] == 5 and not second["cached"] and first["draftHash"] != second["draftHash"]
    assert Path(first["devDataDir"]) != Path(second["devDataDir"])
    put(cfg.store_dir, member_name("common", PRACTICE), table({"1": ["changed"]}))
    with pytest.raises(DraftError, match="Unity 基底已变化.*practice_quest"):
        svc.validate("boss", "practice:3", revision=5, draft_hash=second["draftHash"])


def test_legacy_compile_rejects_edit_during_replay(tmp_path, monkeypatch):
    app = _minimal_app(tmp_path)
    _write_dummy_draft(app.ops.store, "111003", revision=1)

    def compile_and_edit(*_args, **_kwargs):
        _write_dummy_draft(app.ops.store, "111003", revision=2)
        return {}, {}, {}, [], []

    monkeypatch.setattr(devrun, "compile_draft", compile_and_edit)
    with pytest.raises(DraftError, match="编译期间草稿已更新"):
        compile_dev_draft(app, "character", "111003")


class HeldGate:
    def __init__(self, slot):
        self.resume = threading.Event()
        self.released = threading.Event()
        self.slot = slot

    def inspect(self):
        return {"available": True, "busy": int(not self.resume.is_set()), "slots": 1}

    @contextmanager
    def player_slot(self, _label, cancel, on_acquired):
        from wf.studio.devrun_process import Cancelled

        try:
            while not self.resume.wait(0.02):
                if cancel.is_set():
                    raise Cancelled()
            on_acquired()
            yield {}
        finally:
            self.released.set()

    def finish(self, service, job_id):
        assert self.released.wait(10)
        service._jobs[job_id].worker.join(timeout=10)
        return service.get_job(job_id)


@pytest.mark.parametrize("drift", ["draft", "base", "loose-data"])
def test_queue_binds_candidate_and_blocks_changed_inputs(candidate, tmp_path, drift):
    cfg = candidate.config
    gate = HeldGate(tmp_path / "slot")
    cfg.player_exe.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "def arg(name): return Path(sys.argv[sys.argv.index(name)+1])\n"
        "spec = json.loads(arg('--pl-dev-battle').read_bytes())\n"
        f"raw = (arg('--pl-dev-data-dir') / {NEW_LOGICAL!r}).read_text()\n"
        "Path(spec['result_path']).write_text(json.dumps({'clear': True, 'raw': raw}))\n",
        encoding="utf-8")
    svc = DevRunService(candidate.app, config_loader=lambda: cfg, gate_factory=lambda _: gate)
    first = svc.validate("boss", "practice:3")
    req = {"kind": "boss", "id": "practice:3", "revision": 4, "draftHash": first["draftHash"],
           "spec": spec(3)}
    routes = DevRunRoutes(candidate.app, service=svc)
    job = json.loads(routes.battle({}, req).body)
    assert job["status"] == "queued"
    assert job["revision"] == first["revision"] == 4
    assert job["draftHash"] == first["draftHash"]
    assert sha256(Path(job["specPath"]).read_bytes()) == job["specSha256"]
    signed = json.loads((Path(job["specPath"]).parent / "candidate.json").read_bytes())
    assert manifest_hash(signed) == first["draftHash"]

    if drift == "draft":
        draft = candidate.drafts[0]
        candidate.drafts[0] = replace(draft, revision=5, members={**draft.members, NEW_LOGICAL: b"second terrain"})
        latest = svc.validate("boss", "practice:3", revision=5)
        assert latest["draftHash"] != first["draftHash"]
        assert (Path(latest["devDataDir"]) / NEW_LOGICAL).read_bytes() == b"second terrain"
        assert (Path(first["devDataDir"]) / NEW_LOGICAL).read_bytes() == b"first terrain"
        with pytest.raises(DraftError, match="草稿已更新"):
            routes.battle({}, req)
    elif drift == "base":
        put(cfg.store_dir, member_name("common", PRACTICE), table({"1": ["changed"]}))
    else:
        (Path(job["devDataDir"]) / NEW_LOGICAL).write_bytes(b"tampered")
    gate.resume.set()
    done = gate.finish(svc, job["id"])
    assert done["draftHash"] == first["draftHash"] and done["revision"] == 4
    if drift == "draft":
        assert done["status"] == "completed" and done["result"]["raw"] == "first terrain"
    else:
        assert done["status"] == "failed" and not Path(done["resultPath"]).exists()
        assert "已变化" in done["error"]


def test_parallel_export_pins_candidate_and_classifies_files(candidate, monkeypatch):
    cfg, app = candidate.config, candidate.app
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(devrun_export, "datetime", SimpleNamespace(now=lambda: now))
    original = devrun_export._client_entries
    started, unblock = threading.Event(), threading.Event()

    def client_entries(draft, root):
        if draft.revision == 4:
            started.set()
            assert unblock.wait(10)
        return original(draft, root)

    monkeypatch.setattr(devrun_export, "_client_entries", client_entries)
    svc = DevRunService(app, config_loader=lambda: cfg)

    def export(binding):
        return devrun_export.export_draft(app, cfg, "boss", "practice:3",
                                         revision=binding["revision"], draft_hash=binding["draftHash"])

    first = svc.validate("boss", "practice:3")
    with ThreadPoolExecutor(max_workers=3) as pool:
        older = pool.submit(export, first)
        try:
            assert started.wait(10)
            draft = candidate.drafts[0]
            candidate.drafts[0] = replace(draft, revision=5, members={**draft.members, NEW_LOGICAL: b"update"})
            second = svc.validate("boss", "practice:3")
            later = [pool.submit(export, second) for _ in range(2)]
            same_revision = [job.result(timeout=10) for job in later]
        finally:
            unblock.set()
        old = older.result(timeout=10)

    assert len({result["exportId"] for result in [old, *same_revision]}) == 3
    for result, binding, terrain in [(old, first, b"first terrain"),
                                     *((item, second, b"update") for item in same_revision)]:
        output = Path(result["output"])
        assert result["revision"] == binding["revision"]
        assert manifest_hash(result["candidate"]) == result["draftHash"] == binding["draftHash"]
        assert json.loads((output / "export.json").read_bytes()) == result
        files = {item["logicalPath"]: item for item in result["files"]}
        assert (output / files[NEW_LOGICAL]["source"]).read_bytes() == terrain
        assert files[PRACTICE]["destination"] == "overlay"
        assert files[NEW_LOGICAL]["destination"] == "full"
        for logical in BOSS, NODE:
            assert files[logical]["destination"] == "full" and files[logical]["flags"] == ["certificate", "battle"]
        rows = [line.split("\t") for line in (output / "entries/entries.tsv").read_text().splitlines()
                if not line.startswith("#")]
        assert [row[2] for row in rows] == [PRACTICE]
        for logical, item in files.items():
            raw = (output / item["source"]).read_bytes()
            assert sha256(raw) == item["sha256"] == result["candidate"]["members"][logical]
            assert raw == (Path(binding["devDataDir"]) / logical).read_bytes()
