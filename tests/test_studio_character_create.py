"""Formal character identity claims with native tables and offline mirror fixtures."""
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
from types import SimpleNamespace
import json
import threading

import pytest

from wf.studio import character_create
from wf.studio.character_clone import clone, clone_change
from wf.studio.clone_tables import T, leaf
from wf.studio.drafts import DraftError, DraftStore, status, validate
from wf.studio.ids import check_id, next_id
from wf.studio.scratch import create as create_scratch
from wf.studio.source import StudioSource
from test_studio_character_clone import View, env, ordered, request as clone_request  # noqa: F401
from test_studio_drafts import _portrait_change


CID = "199000"
CODE = "new_hero"
SPEC = {"characterId": CID, "code": CODE}
PROGRAM = "battle/action/skill/action/rare5/new_hero$new_hero_1.action.dsl.amf3.deflate"


def ops_for(root, files=None):
    return SimpleNamespace(source=StudioSource(View(files or {})), store=DraftStore(root))


def available(ops, kind, key):
    return check_id(ops.source, kind, key, drafts_root=ops.store.root)["available"]


def test_preview_and_id_suggestion_are_read_only(tmp_path):
    ops = ops_for(tmp_path / "drafts")
    suggestion = next_id(ops.source, "character", CID, drafts_root=ops.store.root)
    preview = character_create.preview(ops, {**SPEC, "assetPaths": [PROGRAM]})
    identity = preview["identity"]
    assert preview["available"] and not preview["reserved"] and not suggestion["reserved"]
    assert suggestion["id"] == CID and preview["revision"] is None
    assert identity["skillKey"] == CODE and identity["leaderAbilityKey"] == CID
    assert identity["abilityKeys"] == [f"{CID}{slot}" for slot in range(1, 7)]
    assert identity["manaSegment"] == {"start": "398000000", "end": "398000999"}
    assert identity["stringIds"] == [CODE, *(f"{CODE}_{i}" for i in range(1, 7))]
    assert PROGRAM in identity["assetPaths"]
    assert f"character/{CODE}/voice/home/home_0.mp3" in identity["assetPaths"]
    assert not any(tmp_path.iterdir())


def test_save_reopen_resave_and_discard_releases_all_claims(tmp_path):
    ops = ops_for(tmp_path / "drafts")
    request = {**SPEC, "stringIds": ["private_old"], "assetPaths": [PROGRAM]}
    saved = character_create.save(ops, request)
    assert saved["revision"] == saved["savedRevision"] == 1
    assert status(saved)["state"] == "saved"
    reopened = ops_for(ops.store.root)
    assert reopened.store.load(CID) == saved
    assert reopened.store.characters()[0]["characterCreate"] == saved["characterCreate"]
    for kind, key in (("character", CID), ("mana_node", CID), ("action_skill", CODE),
                      ("string_id", CODE + "_6"), ("string_id", "private_old")):
        assert not available(reopened, kind, key)
    other = {"characterId": "199001", "code": "other", "assetPaths": [PROGRAM]}
    with pytest.raises(DraftError, match="资源路径"):
        character_create.save(reopened, other)
    with pytest.raises(DraftError, match="身份复核"):
        reopened.store.save(CID)

    updated = character_create.save(reopened, {**SPEC, "stringIds": ["private_new"], "assetPaths": []},
                                    expected_revision=1)
    assert updated["revision"] == updated["savedRevision"] == 2
    assert available(reopened, "string_id", "private_old")
    assert character_create.preview(reopened, other)["available"]
    with pytest.raises(DraftError, match="修订已变化"):
        character_create.discard(reopened, CID, expected_revision=1)
    character_create.discard(reopened, CID, expected_revision=2)
    assert reopened.store.load(CID) is None and not reopened.store.directory(CID).exists()
    for kind, key in (("character", CID), ("mana_node", CID), ("action_skill", CODE),
                      ("string_id", "private_new")):
        assert available(reopened, kind, key)
    assert character_create.preview(reopened, SPEC)["available"]


@pytest.mark.parametrize(("logical", "entries", "reason"), [
    (T.ACTION, {CODE: ordered({"1": leaf([["skill"]])})}, "action_skill"),
    (T.ABILITY, {CID + "3": leaf([["different_string"]])}, "ability.orderedmap"),
    (T.LEADER, {CID: leaf([["different_string"]])}, "leader_ability"),
    (T.TRIMMED, {f"character/{CODE}/ui/skill_cutin_0": leaf([["0"]])}, "trimmed_image"),
    (T.CHAR, {"10": leaf([[CODE]])}, "角色 code"),
    (T.CHAR_IMAGE, {CID: ordered({"0": leaf([["0"]])})}, "character_image"),
    (T.MANA_NODE, {"10": ordered({"1": ordered({"1": leaf([["398000001", "0"]])})})}, "mana_node"),
])
def test_client_collision_rejects_without_creating_draft(tmp_path, logical, entries, reason):
    ops = ops_for(tmp_path / "drafts", {("common", logical): ordered(entries)})
    assert not character_create.preview(ops, SPEC)["available"]
    with pytest.raises(DraftError, match=reason):
        character_create.save(ops, SPEC)
    assert not ops.store.root.exists()


def test_client_orphan_assets_and_native_string_keys_are_occupied(tmp_path):
    path = f"character/{CODE}/ui/skill_cutin_0.png"
    ops = ops_for(tmp_path / "drafts", {("medium", path): b"fixture",
        ("common", "master/string/custom_ability_string.orderedmap"): ordered({
            CODE + "_3": leaf([["existing"]])})})
    result = character_create.preview(ops, SPEC)
    assert any(path in reason for reason in result["reasons"])
    assert any(f"string_id/{CODE}_3" in reason for reason in result["reasons"])


def test_server_rank_code_and_role_id_are_rechecked_at_save(tmp_path):
    ops = ops_for(tmp_path / "drafts")
    server = tmp_path / "server"
    rank = server / "assets/cdndata/character_rank_p5b.json"
    rank.parent.mkdir(parents=True)
    before = character_create.preview(ops, SPEC, server_dir=server)
    assert before["available"] and before["serverChecked"]
    rank.write_text(json.dumps({"10": [[CODE]], CID: [["another"]]}), "utf-8")
    result = character_create.preview(ops, SPEC, server_dir=server)
    assert any(f"角色 code/{CODE}" in reason and "server" in reason for reason in result["reasons"])
    assert any(f"character/{CID}" in reason and "server" in reason for reason in result["reasons"])
    with pytest.raises(DraftError, match="server"):
        character_create.save(ops, SPEC, server_dir=server)
    assert ops.store.load(CID) is None


def test_legacy_existing_clone_and_scratch_remain_readable(env):
    _, store, ops, server = env
    existing_id = clone_request()["from"]
    existing = store.create(existing_id, store.load_or_new(existing_id, "mother", ops.source.version))
    cloned = clone(ops, clone_request(), server_dir=server)["changeset"]
    assert clone_change(cloned)
    scratch = create_scratch(ops, {"name": "Scratch", "base": existing_id, "element": "火"})
    scratch_id = scratch["characterId"]
    before = {cid: (store.directory(cid) / "changeset.json").read_bytes()
              for cid in (existing_id, cloned["characterId"], scratch_id)}
    assert store.load(existing_id) == existing and store.load(cloned["characterId"]) == cloned
    assert store.load(scratch_id)["scratch"]["base"]["characterId"] == existing_id
    for occupied in (cloned["code"], store.load(scratch_id)["code"]):
        with pytest.raises(DraftError, match="draft"):
            character_create.save(ops, {**SPEC, "code": occupied}, server_dir=server)
    character_create.save(ops, SPEC, server_dir=server)
    character_create.save(ops, {"characterId": "199001", "code": "scratch_later"}, server_dir=server)
    with pytest.raises(DraftError, match="代码名已被正式角色草稿占用"):
        create_scratch(ops, {"name": "Later", "base": existing_id, "element": "火"})
    for cid, raw in before.items():
        validate(store.load(cid))
        assert (store.directory(cid) / "changeset.json").read_bytes() == raw


def test_resave_rechecks_new_sources_and_preserves_previous_revision(tmp_path):
    ops = ops_for(tmp_path / "drafts")
    status_before = character_create.save(ops, SPEC)
    other_id = "199001"
    character_create.save(ops, {"characterId": other_id, "code": "other", "stringIds": ["other_text"]})
    revised = {**SPEC, "stringIds": ["other_text", "failed_text"]}
    with pytest.raises(DraftError, match="string_id/other_text"):
        character_create.save(ops, revised, expected_revision=1)
    assert ops.store.load(CID) == status_before and available(ops, "string_id", "failed_text")
    with pytest.raises(DraftError, match="code 或基线"):
        character_create.save(ops, {**SPEC, "code": "changed"}, expected_revision=1)

    baseline = ops_for(ops.store.root, {("common", T.CHAR): ordered({CID: leaf([[CODE]])})})
    with pytest.raises(DraftError, match=f"character/{CID}"):
        character_create.save(baseline, SPEC, expected_revision=1)
    assert ops.store.load(CID) == status_before


def test_failed_initial_atomic_replace_leaves_no_claim(tmp_path, monkeypatch):
    from wf.studio import drafts

    ops = ops_for(tmp_path / "drafts")

    def failed(source, target):
        raise OSError("fixture replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(drafts.os, "replace", failed)
        with pytest.raises(OSError, match="fixture replace failure"):
            character_create.save(ops, {**SPEC, "stringIds": ["failed_text"]})
    assert not ops.store.directory(CID).exists()
    assert available(ops, "character", CID) and available(ops, "string_id", "failed_text")
    assert character_create.save(ops, SPEC)["savedRevision"] == 1


def test_reverting_one_change_releases_its_claims_but_keeps_identity(tmp_path):
    ops = ops_for(tmp_path / "drafts")
    character_create.save(ops, SPEC)
    change = _portrait_change()
    change["params"]["reservations"] = {"string_id": ["later_text"]}
    entry = change["files"][0]
    entry["logical"] = f"character/{CODE}/ui/square_0.png"
    ops.store.write_file(CID, entry["draft"], b"x")
    dirty = ops.store.put_change(CID, CODE, ops.source.version, change)
    assert dirty["revision"] == 2 and not available(ops, "string_id", "later_text")
    with pytest.raises(DraftError, match="修订已变化"):
        character_create.save(ops, SPEC, expected_revision=1)
    ops.store.write_file(CID, entry["draft"], b"invalid")
    with pytest.raises(DraftError, match="哈希不符"):
        character_create.save(ops, {**SPEC, "stringIds": ["failed_text"]}, expected_revision=2)
    assert ops.store.load(CID) == dirty and available(ops, "string_id", "failed_text")
    ops.store.write_file(CID, entry["draft"], b"x")
    checked = character_create.save(ops, SPEC, expected_revision=2)
    assert checked["savedRevision"] == 2
    reverted = ops.store.revert(CID, change["id"])
    assert reverted["revision"] == 3 and status(reverted)["state"] == "dirty"
    assert ops.store.read_file(CID, entry["draft"]) is None
    assert available(ops, "string_id", "later_text") and not available(ops, "character", CID)


@pytest.mark.parametrize("requests", [
    (SPEC, {**SPEC, "code": "another"}),
    (SPEC, {**SPEC, "characterId": "199001"}),
    ({**SPEC, "assetPaths": [PROGRAM]}, {"characterId": "199001", "code": "another", "assetPaths": [PROGRAM]}),
])
def test_concurrent_writers_in_separate_store_instances(tmp_path, requests):
    barrier = threading.Barrier(2)

    def submit(request):
        ops = ops_for(tmp_path / "drafts")
        barrier.wait(timeout=20)
        try:
            return character_create.save(ops, request)["code"]
        except DraftError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, requests))
    assert sum(result is not None for result in results) == 1
    assert len(DraftStore(tmp_path / "drafts").characters()) == 1


def _submit_process(root, ready, out, code):
    ops = ops_for(root)
    ready.wait(timeout=25)
    try:
        character_create.save(ops, {**SPEC, "code": code})
    except DraftError as exc:
        out.put(str(exc))
    else:
        out.put("saved")


def test_concurrent_save_across_processes(tmp_path):
    context = get_context("spawn")
    ready, out = context.Barrier(2), context.Queue()
    processes = [context.Process(target=_submit_process, args=(tmp_path, ready, out, code))
                 for code in (CODE, "another")]
    for process in processes:
        process.start()
    try:
        results = [out.get(timeout=35) for _ in processes]
    finally:
        for process in processes:
            process.join(timeout=5)
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        out.close()
        out.join_thread()
    assert [process.exitcode for process in processes] == [0, 0]
    assert results.count("saved") == 1 and any(f"character/{CID}" in value for value in results)
    assert len(DraftStore(tmp_path).characters()) == 1


@pytest.mark.parametrize("invalid", [
    {**SPEC, "characterId": "0199000"},
    {**SPEC, "characterId": "1073742"},
    {**SPEC, "assetPaths": ["battle/action/../foo"]},
    {**SPEC, "assetPaths": ["character/donor/ui/square_0.png"]},
])
def test_identity_rejects_invalid_input_without_draft(tmp_path, invalid):
    ops = ops_for(tmp_path / "drafts")
    with pytest.raises(ValueError):
        character_create.save(ops, invalid)
    assert not ops.store.characters()
