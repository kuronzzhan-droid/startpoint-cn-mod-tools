"""Stage lifecycle, reservations and guarded replay using offline fixtures."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import subprocess
import sys
from threading import Barrier
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import wf_quest_lib as codec

from test_studio_boss_checks import fixture_editor, request as shared_request
from wf.boss import schema as s
from wf.boss.stage_draft import (ResourceEdit, ServerEdit, StageDelta, TableEdit, allocation,
                                 server_key_sha256)
from wf.rules.catalog import result
from wf.studio import boss_dispatch
from wf.studio.boss import BossDraftStore, BossEditor, compile_boss
from wf.studio.deliver_bridge import compile_draft
from wf.studio import drafts
from wf.studio.drafts import DraftError, DraftStore
from wf.studio.server import StudioApp

CREATE = {"operation": "create_stage"}
FIRST = "1200000"
SECOND = "1200001"
MIRROR = "assets/practice_quest.json"
TERRAIN_DONOR = "battle/terrain/donor.amf3.deflate"
PRACTICE = s.QUEST_TABLES["practice"]


class EffectiveBase:
    version = "1.4.236"

    def __init__(self):
        self.files = {PRACTICE: codec.build_node({"1": "other_folder"}),
                      s.FIELD: codec.build_node({"donor": "untouched,csv"}),
                      TERRAIN_DONOR: b"fixture terrain"}

    def read_raw(self, logical):
        if logical not in self.files:
            raise FileNotFoundError(logical)
        return self.files[logical], "unity-fixture"


@pytest.fixture
def app(tmp_path):
    legacy = fixture_editor(tmp_path)
    legacy.source.stage_base = EffectiveBase()
    (legacy.server_dir / MIRROR).write_bytes(b'{ "unrelated" : { "flag": true } }\n')
    app = StudioApp(legacy.source, drafts=DraftStore(tmp_path / "drafts"), server_dir=legacy.server_dir)
    app.boss.store.delivery_roots = (tmp_path / "deliveries",)
    return app


def send(app, method, tail, body=None, query=None, status=200):
    response = app.dispatch(method, "/api/boss" + tail, query or {}, body)
    data = json.loads(response.body)
    assert response.status == status, data
    return data


def files(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def domain(inputs, ids, spec):
    candidate = ids["quest"]
    table = inputs.table(PRACTICE)
    before = table.get(candidate)
    label = spec.pop("label", "stage")
    return StageDelta(
        # Reversed targets exercise deterministic merge ordering.
        tables=(TableEdit(PRACTICE, (candidate,), before, f"fixtures,{label}"),
                TableEdit(s.FIELD, (ids["field"],), None, "stage,field")),
        resources=(ResourceEdit(ids["terrain"], None, inputs.raw(TERRAIN_DONOR)),),
        servers=(ServerEdit(MIRROR, candidate, server_key_sha256(inputs.server(MIRROR), candidate),
                            {"rankPointReward": 0}),),
        checks=(result("stage.fixture", "满足", "fixture compiler"),),
    )


def provide(monkeypatch, compiler):
    name = boss_dispatch.STAGE_COMPILERS["stage_encounter"]
    monkeypatch.setitem(sys.modules, name, SimpleNamespace(compile_stage=compiler))


def edit_request(revision=1):
    return {"operation": "stage_encounter", "expectedRevision": revision, "spec": {}}


def test_blank_http_save_reopen_then_replay_nonempty_candidate_twice(app, monkeypatch):
    store = app.boss.store
    original = app.source.stage_base.files.copy()
    preview = send(app, "POST", "/drafts", CREATE, {"preview": ["true"]})
    assert preview["questId"] == f"stage:{FIRST}" and not store.root.exists()
    assert not store.stage_allocation_file.exists()
    created = send(app, "POST", "/drafts", CREATE)
    quest = created["questId"]
    url = "/drafts/" + quote(quest, safe="")
    assert created["allocation"] == preview["allocation"]
    assert created["changeset"]["changes"][0]["params"]["requests"] == [
        {**CREATE, "questId": FIRST, "rewardId": created["allocation"]["reward"]}]
    assert send(app, "POST", url + "/save", {"expectedRevision": 1})["status"]["state"] == "saved"

    reopened = StudioApp(app.source, drafts=DraftStore(store.root.parent), server_dir=app.server_dir)
    reopened.boss.store.delivery_roots = store.delivery_roots
    assert send(reopened, "GET", url)["changeset"]["savedRevision"] == 1
    assert send(reopened, "GET", "/" + quote(quest, safe=""))["allocation"] == created["allocation"]
    blank = reopened.boss.store.load(quest)
    compiled = [compile_draft(app.source, reopened.boss.store, blank, server_dir=app.server_dir) for _ in range(2)]
    assert compiled[0] == compiled[1] == ({}, {}, {}, [], [])

    provide(monkeypatch, domain)
    response = send(reopened, "POST", url, {**edit_request(), "spec": {"label": "custom"}})
    assert response["changeset"]["revision"] == 2
    assert response["change"]["params"]["requests"][-1]["spec"] == {"label": "custom"}
    send(reopened, "POST", url + "/save", {"expectedRevision": 2})
    saved = store.load(quest)
    first = compile_draft(app.source, store, saved, server_dir=app.server_dir)
    second = compile_draft(reopened.source, reopened.boss.store, saved, server_dir=app.server_dir)
    assert first == second
    members, servers, _, changes, checks = first
    assert len(members) == 3 and len(changes) == 3 and len(checks) == 1
    assert codec.parse_node(members["common", PRACTICE]) == {"1": "other_folder", FIRST: "fixtures,custom"}
    assert codec.parse_node(members["common", s.FIELD])["donor"] == "untouched,csv"
    assert members["common", response["allocation"]["terrain"]] == original[TERRAIN_DONOR]
    assert b'"unrelated" : { "flag": true }' in servers[MIRROR]
    assert json.loads(servers[MIRROR])[FIRST]["rankPointReward"] == 0
    assert app.source.stage_base.files == original
    assert (app.server_dir / MIRROR).read_bytes() == b'{ "unrelated" : { "flag": true } }\n'


def test_concurrent_creates_allocate_distinct_ids_even_across_editors(app):
    store = app.boss.store
    barrier = Barrier(2)

    def create():
        independent_store = BossDraftStore(store.root, delivery_roots=store.delivery_roots)
        editor = BossEditor(app.source, store=independent_store, server_dir=app.server_dir)
        barrier.wait(timeout=5)
        return editor.apply("new", CREATE)

    with ThreadPoolExecutor(2) as workers:
        first = workers.submit(create)
        second = workers.submit(create)
        left, right = (job.result(timeout=10) for job in (first, second))
    assert {left["questId"], right["questId"]} == {f"stage:{FIRST}", f"stage:{SECOND}"}
    for key in allocation(FIRST):
        assert left["allocation"][key] != right["allocation"][key]
    assert len(files(store.root)) == 2


def test_shared_project_numbering_serializes_separate_studio_processes(app):
    script = """
import json
from pathlib import Path
from types import SimpleNamespace
import sys
sys.path.insert(0, 'tests')
from test_studio_stage_draft import CREATE, EffectiveBase
from wf.studio.boss import BossDraftStore, BossEditor
root, mirror = map(Path, sys.argv[1:])
editor = BossEditor(SimpleNamespace(stage_base=EffectiveBase()),
                    store=BossDraftStore(root, delivery_roots=()), server_dir=mirror)
print('ready', flush=True)
sys.stdin.readline()
print(json.dumps(editor.apply('new', CREATE)['allocation']))
"""
    args = [sys.executable, "-B", "-c", script, str(app.boss.store.root), str(app.server_dir)]
    ready = Barrier(2)

    def create():
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8") as child:
            assert child.stdout.readline().strip() == "ready"
            ready.wait(timeout=15)
            stdout, stderr = child.communicate("\n", timeout=20)
            assert child.returncode == 0, stderr
            return json.loads(stdout)

    with ThreadPoolExecutor(2) as workers:
        jobs = [workers.submit(create) for _ in range(2)]
        left, right = (job.result(timeout=35) for job in jobs)
    assert {left["quest"], right["quest"]} == {FIRST, SECOND}
    assert left["reward"] != right["reward"]


def test_stale_revision_and_draft_collision_leave_all_files_unchanged(app, monkeypatch):
    provide(monkeypatch, domain)
    created = send(app, "POST", "/drafts", CREATE)
    url = "/drafts/" + quote(created["questId"], safe="")
    send(app, "POST", url, edit_request())
    before = files(app.boss.store.root)
    revision = send(app, "POST", url, edit_request(), status=400)
    assert "修订" in str(revision)
    send(app, "POST", url + "/save", {"expectedRevision": 1}, status=400)
    occupied = send(app, "POST", "/drafts", {**CREATE, "questId": created["allocation"]["quest"]}, status=400)
    assert "collision" in str(occupied)
    assert files(app.boss.store.root) == before


@pytest.mark.parametrize("occupied", ["quest", "fieldData", "field", "zone", "boss", "reward",
                                       "terrain", "mirror", "delivery", "export"])
def test_allocation_rechecks_each_identity_before_writing(app, occupied):
    editor = app.boss.editor
    created = editor.apply("new", CREATE)
    ids = created["allocation"]
    base = app.source.stage_base
    tables = {"quest": PRACTICE, "fieldData": s.FIELD_DATA, "field": s.FIELD, "zone": s.ZONE,
              "boss": s.GENERAL_BOSS, "reward": s.SCORE_REWARD}
    if occupied in tables:
        base.files[tables[occupied]] = codec.build_node({ids[occupied]: "occupied"})
    elif occupied == "terrain":
        base.files[ids["terrain"]] = b"occupied"
    elif occupied == "mirror":
        (app.server_dir / MIRROR).write_text(json.dumps({FIRST: {}}), encoding="utf-8")
    else:
        target = app.boss.store.delivery_roots[0] / "delivered"
        if occupied == "export":
            other = str(int(FIRST) + 1)
            payload = {"kind": "boss", "subjectId": f"stage:{other}"}
            name = "export.json"
        else:
            target = target / "inputs"
            payload = {"payload": {"creation": {"tableTargets": []}, "tiers": [{"quest": FIRST}]}}
            name = "draft.json"
        target.mkdir(parents=True)
        (target / name).write_text(json.dumps(payload), encoding="utf-8")
    before = files(editor.store.root)
    if occupied == "export":
        with pytest.raises(DraftError, match="collision"):
            editor.apply("new", {**CREATE, "questId": other})
    else:
        with pytest.raises(DraftError, match="collision"):
            editor.save(created["questId"], 1)
    assert files(editor.store.root) == before


@pytest.mark.parametrize("error", ["table", "resource", "server", "duplicate", "blocking"])
def test_bad_domain_delta_rejects_whole_operation(app, monkeypatch, error):
    store = app.boss.store
    created = app.boss.editor.apply("new", CREATE)

    def bad(inputs, ids, spec):
        delta = domain(inputs, ids, spec)
        if error == "table":
            return replace(delta, tables=(delta.tables[0], replace(delta.tables[1], before="wrong")))
        if error == "resource":
            return replace(delta, resources=(replace(delta.resources[0], before_sha256="0" * 64),))
        if error == "server":
            return replace(delta, servers=(replace(delta.servers[0], before_sha256="0" * 64),))
        if error == "duplicate":
            return replace(delta, tables=delta.tables + (delta.tables[0],))
        return replace(delta, checks=(result("stage.fixture", "问题", "broken reference", blocking=True),))

    provide(monkeypatch, bad)
    before = files(store.root)
    quest = created["questId"]
    preview = app.boss.editor.preview(quest, edit_request())
    assert not preview["ok"]
    if error == "blocking":
        assert preview["checks"][1]["message"] == "broken reference"
    with pytest.raises(DraftError):
        app.boss.editor.apply(quest, edit_request())
    assert files(store.root) == before


@pytest.mark.parametrize("drift", ["client", "server", "negative", "deliveries"])
def test_replay_and_save_recheck_drift(app, drift):
    editor = app.boss.editor
    created = editor.apply("new", CREATE)
    before = files(editor.store.root)
    if drift == "client":
        app.source.stage_base.files[s.FIELD] = codec.build_node({"new_donor": "drift"})
    elif drift == "server":
        (app.server_dir / MIRROR).write_bytes(b"{}")
    elif drift == "negative":
        app.source.stage_base.files[created["allocation"]["terrain"]] = b"now occupied"
    else:
        # A different delivery namespace can reserve the same numeric quest.
        path = editor.store.delivery_roots[0] / "scene" / "inputs"
        path.mkdir(parents=True)
        payload = {"creation": {"tableTargets": []}, "tiers": [{"quest": created["allocation"]["quest"]}]}
        (path / "draft.json").write_text(json.dumps({"payload": payload}), encoding="utf-8")
    with pytest.raises(ValueError, match="drift|collision"):
        compile_boss(app.source, editor.store, created["changeset"], server_dir=editor.server_dir)
    with pytest.raises(DraftError, match="drift|collision"):
        editor.save(created["questId"], 1)
    assert files(editor.store.root) == before


@pytest.mark.parametrize("exported", [False, True])
def test_no_reuse_after_revert_with_or_without_export(app, exported):
    editor = app.boss.editor
    created = editor.apply("new", CREATE)
    quest = created["questId"]
    path = editor.store.delivery_roots[0] / "own-export"
    if exported:
        path.mkdir(parents=True)
        (path / "export.json").write_text(json.dumps({"kind": "boss", "subjectId": quest}), encoding="utf-8")
    assert editor.save(quest, 1)["savedRevision"] == 1
    send(app, "POST", "/drafts/" + quote(quest, safe="") + "/changes/" + created["change"]["id"] + "/revert",
         {"expectedRevision": 1})
    assert editor.apply("new", CREATE)["questId"] == f"stage:{SECOND}"


def test_malformed_explicit_quest_is_rejected_in_preview_and_apply(app):
    selector = {**CREATE, "questId": "2\n"}
    preview = send(app, "POST", "/drafts", selector, {"preview": ["true"]}, status=400)
    assert not preview["ok"]
    send(app, "POST", "/drafts", selector, status=400)
    assert not app.boss.store.root.exists()


def test_missing_k01_or_compiler_do_not_create_fake_candidate(app, monkeypatch):
    monkeypatch.setitem(sys.modules, boss_dispatch.STAGE_COMPILERS["stage_encounter"], None)
    editor = app.boss.editor
    created = editor.apply("new", CREATE)
    before = files(editor.store.root)
    with pytest.raises(DraftError, match="pending integration"):
        editor.apply(created["questId"], edit_request())
    del app.source.stage_base
    with pytest.raises(DraftError, match="K01"):
        editor.apply("new", CREATE)
    assert files(editor.store.root) == before


def test_empty_native_map_add_then_delete_preserves_original_bytes(app, monkeypatch):
    editor = app.boss.editor
    base = app.source.stage_base
    base.files[s.ZONE] = codec.build_node({})
    created = editor.apply("new", CREATE)

    def compile_wave(inputs, ids, spec):
        path = (ids["zone"],)
        return StageDelta(tables=(TableEdit(s.ZONE, path, inputs.table(s.ZONE).get(path[0]),
                                             spec["after"]),))

    provide(monkeypatch, compile_wave)
    quest = created["questId"]
    editor.apply(quest, {**edit_request(), "spec": {"after": "wave"}})
    candidate = compile_boss(app.source, editor.store, editor.store.load(quest), server_dir=app.server_dir)
    assert codec.parse_node(candidate["client"][s.ZONE]) == {created["allocation"]["zone"]: "wave"}
    editor.apply(quest, {**edit_request(2), "spec": {"after": None}})
    candidate = compile_boss(app.source, editor.store, editor.store.load(quest), server_dir=app.server_dir)
    assert s.ZONE not in candidate["client"]
    assert base.files[s.ZONE] == codec.build_node({})


def test_failed_atomic_replace_leaves_no_stage_files_and_can_retry(app, monkeypatch):
    editor = app.boss.editor
    with monkeypatch.context() as scoped:
        def fail_replace(temporary, final):
            raise OSError("injected replace failure")

        scoped.setattr(drafts.os, "replace", fail_replace)
        with pytest.raises(DraftError, match="injected replace failure"):
            editor.apply("new", CREATE)
    assert not files(editor.store.root)
    assert not editor.store.stage_allocation_file.exists()
    assert editor.apply("new", CREATE)["questId"] == f"stage:{FIRST}"


def test_failed_draft_save_restores_existing_allocation_cursor(app, monkeypatch):
    editor = app.boss.editor
    editor.apply("new", CREATE)
    marker = editor.store.stage_allocation_file
    prior_bytes = marker.read_bytes()
    replace_file = drafts.os.replace
    with monkeypatch.context() as scoped:
        def fail_replace(temporary, final):
            if final.name == "changeset.json":
                raise OSError("injected draft write failure")
            replace_file(temporary, final)

        scoped.setattr(drafts.os, "replace", fail_replace)
        with pytest.raises(DraftError, match="draft write failure"):
            editor.apply("new", CREATE)
    assert marker.read_bytes() == prior_bytes
    assert not editor.store.directory(f"stage:{SECOND}").exists()
    assert editor.apply("new", CREATE)["questId"] == f"stage:{SECOND}"


def test_create_shared_and_old_saved_draft_still_replay(app):
    editor = app.boss.editor
    editor.apply("new", CREATE)
    shared = editor.apply("new", shared_request())
    quest = shared["questId"]
    editor.save(quest)
    reopened = BossDraftStore(editor.store.root, delivery_roots=editor.store.delivery_roots)
    old = reopened.load(quest)
    assert old["changes"][0]["params"]["requests"][0]["operation"] == "create_shared"
    assert "stage" not in old["characterId"]
    assert compile_boss(app.source, reopened, old, server_dir=app.server_dir)["client"]


def test_stage_segments_persist_across_base_growth_and_reward_namespace_is_independent(app):
    editor = app.boss.editor
    base = app.source.stage_base
    base.files[s.SCORE_REWARD] = codec.build_node({"2103456": {"1": "reward"}})
    first = editor.apply("new", CREATE)["allocation"]
    assert (first["quest"], first["reward"]) == (FIRST, "2300000")
    base.files[PRACTICE] = codec.build_node({"1": "other_folder", "4100000": "later"})
    base.files[s.SCORE_REWARD] = codec.build_node({"5400000": {"1": "reward"}})
    reopened = BossEditor(app.source, store=BossDraftStore(editor.store.root), server_dir=app.server_dir)
    second = reopened.apply("new", CREATE)["allocation"]
    assert (second["quest"], second["reward"]) == (SECOND, "2300001")
    segments = reopened.store.stage_segments()
    assert (segments["quest"]["start"], segments["reward"]["start"]) == (int(FIRST), 2300000)
    assert (segments["quest"]["next"], segments["reward"]["next"]) == (1200002, 2300002)


def test_limited_namespace_falls_back_to_highest_free_contiguous_segment(app):
    base = app.source.stage_base
    base.files[PRACTICE] = codec.build_node({"999999998": "folder", "999995002": "folder"})
    result = app.boss.editor.apply("new", CREATE)
    assert result["allocation"]["quest"] == "999985002"
    assert app.boss.store.stage_segments()["quest"] == {
        "start": 999985002, "end": 999995001, "next": 999985003}


def test_manual_quest_outside_segment_and_supplied_reward_are_rejected_without_allocation(app):
    editor = app.boss.editor
    with pytest.raises(DraftError, match="next available quest ID"):
        editor.apply("new", {**CREATE, "questId": "92"})
    with pytest.raises(DraftError, match="assigned"):
        editor.apply("new", {**CREATE, "rewardId": "12"})
    assert not editor.store.stage_allocation_file.exists()
    assert not editor.store.root.exists()
    assert editor.apply("new", {**CREATE, "questId": FIRST})["allocation"]["quest"] == FIRST
