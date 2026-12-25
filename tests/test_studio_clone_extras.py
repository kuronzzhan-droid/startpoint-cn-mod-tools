"""One-shot clones: carried states, strings and programs, ability edits, and full rollback."""
import base64
import json

import pytest

import wf_mod_tool as core
from test_studio_character_clone import CODE, NEW, OLD, View, env, leaf, ordered, request  # noqa: F401
from test_m1_balance import valid_row
from wf.studio.character_clone import clone, clone_members, compile_clone
from wf.studio.clone_extras import STRINGS, SUFFIX, UNIQUE, program_kind
from wf.studio.clone_tables import T, rows
from wf.studio.deliver_media import encode_tree
from wf.studio.drafts import DraftError, DraftStore, schema_errors
from wf.studio.operations import DraftOps
from wf.studio.server import StudioApp
from wf.studio.source import StudioSource
from wf.view.layout import col

UID, ICON = "13998801", "battle/common/unique_condition/demo"
ROOT = "battle/action/skill/action/"
FREE = f"{ROOT}ability_skill/ability_skill_{CODE}$ability_skill_{CODE}"
MAIN = f"{ROOT}rare5/{CODE}${CODE}_1"
STATE = [UID, ["plain_state", "状态", ICON, "600", "1", "(None)", "(None)", "(None)", "(None)", "false", "false", "0", "0", "false", "(None)"]]


def program(*commands):
    return ["ActionDsl", 1, ["None"], *[False] * 7, 0, ["Block", list(commands)]]


def unique(uid):
    one = [{"min": 1, "max": 1}]
    return ["Command", ["CreateCondition", -1, [["ACUnique", uid, one]], one, ["None"], True, False, "", None, False, 3, one, False]]


def encoded(tree):
    return base64.b64encode(encode_tree(tree)).decode()


def cells(before, changes):
    return [{"column": c, "old": before[c], "new": new} for c, new in sorted(changes.items()) if before[c] != new]


def edits(path=FREE, *, skill=None, ability=True):
    before, ops = valid_row("mother_0"), []
    if ability:
        block = {"kind": "629", "string_id": f"ability_skill_{CODE}", "action_path": path}
        ops.append({"op": "set_cells", "table": "ability", "key": NEW + "1", "row": 0, "row_count": 1, "column_space": "native",
                    "cells": cells(before, {col("ability", "instant_content", name): value for name, value in block.items()})})
    if skill:
        ops.append({"op": "set_cells", "table": "action_skill", "key": CODE, "level": "1", "row": 0, "row_count": 1,
                    "cells": [{"column": 7, "old": "battle/action/skill/mother", "new": skill}]})
    return {"operations": ops}


def full(**changes):
    extras = {"uniqueConditions": dict([STATE]), "strings": {f"ability_skill_{CODE}": "发动追加攻击"},
              "programs": {FREE: encoded(program(unique(int(UID))))}}
    extras.update(changes.pop("extras", {}))
    return request(**{"extras": {k: v for k, v in extras.items() if v}, "abilityEdits": edits(), **changes})


@pytest.fixture
def ready(env, tmp_path):  # noqa: F811
    source, _, ops, server = env
    files = dict(source.view.files)
    files["common", UNIQUE] = ordered({"77": leaf([["old_state", *STATE[1][1:]]])})
    files["common", STRINGS] = ordered({"taken_text": leaf([["旧文案"]])})
    files["common", ICON + ".png"] = b"icon"
    # The shared fixture has an 8-column skill row; edits need the 24 native columns.
    row = ["技能", "说明", "dynamic/skill/atk_nearest", "true", "500", "450", "1", "battle/action/skill/mother", "1", "0",
           "150", "", "0", "0", "", "", "(None)", *[""] * 7]
    files["common", T.ACTION] = ordered({"mother_skill": ordered({"1": leaf([row])})})
    source = StudioSource(View(files))
    store = DraftStore(tmp_path / "extras-drafts")
    (server / "cdndata/character_text_rank_p5b.json").write_text("{}", encoding="utf-8")
    return source, store, DraftOps(source, store=store, characters=ops.character_list), server


def rejected(ready, body, match):
    source, store, ops, server = ready
    for preview in (True, False):
        with pytest.raises(DraftError, match=match):
            clone(ops, body, server_dir=server, preview=preview)
        assert store.load(NEW) is None and not store.directory(NEW).exists()


def test_one_submit_carries_rows_programs_and_ability_edits_to_the_export(ready):
    source, store, ops, server = ready
    before = dict(source.view.files)
    preview = clone(ops, full(), server_dir=server, preview=True)
    assert "character.extras" in {c["code"] for c in preview["checks"]} and not store.directory(NEW).exists()
    result = clone(ops, full(), server_dir=server)
    draft = result["changeset"]
    assert not schema_errors(draft) and [c["kind"] for c in draft["changes"]] == ["character_clone", "ability_edit"]
    assert draft["changes"][0]["params"]["extras"] == {
        "uniqueConditions": [UID], "strings": [f"ability_skill_{CODE}"], "programs": [FREE]}
    members, _, _, _, checks = compile_clone(source, store, draft, server_dir=server)
    assert set(rows(members["common", UNIQUE])) == {"77", UID}
    assert rows(members["common", UNIQUE])["77"] == rows(before["common", UNIQUE])["77"]
    assert set(rows(members["common", STRINGS])) == {"taken_text", f"ability_skill_{CODE}"}
    assert members["common", FREE + SUFFIX] == encode_tree(program(unique(int(UID))))
    ability = core.read_csv_lines(core.read_orderedmap_file_from_bytes(members["common", T.ABILITY])[NEW + "1"])[0]
    assert ability[col("ability", "instant_content", "action_path")] == FREE
    assert "character.extras" in {c.get("code") for c in checks} and source.view.files == before


def test_main_skill_program_is_carried_for_the_tier_that_uses_it(ready):
    source, store, ops, server = ready
    body = request(extras={"programs": {MAIN: encoded(program())}}, abilityEdits=edits(ability=False, skill=MAIN))
    draft = clone(ops, body, server_dir=server)["changeset"]
    members = compile_clone(source, store, draft, server_dir=server)[0]
    assert ("common", MAIN + SUFFIX) in members


@pytest.mark.parametrize("extras,match", [
    ({"uniqueConditions": {"77": STATE[1]}}, "unique_condition 键已占用：77"),
    ({"strings": {"taken_text": "x"}}, "string_id 键已占用：taken_text"),
])
def test_occupied_keys_are_refused(ready, extras, match):
    rejected(ready, full(extras=extras), match)


@pytest.mark.parametrize("path", [FREE, MAIN])
def test_occupied_program_paths_are_refused(ready, path):
    source, store, ops, server = ready
    files = {**source.view.files, ("common", path + SUFFIX): encode_tree(program())}
    source = StudioSource(View(files))
    body = full() if path == FREE else request(extras={"programs": {MAIN: encoded(program())}},
                                               abilityEdits=edits(ability=False, skill=MAIN))
    rejected((source, store, DraftOps(source, store=store, characters=ops.character_list), server), body, "技能程序路径已占用")


@pytest.mark.parametrize("path", [
    f"{ROOT}rare5/other${CODE}_1", f"{ROOT}rare5/{CODE}$other_1", f"{ROOT}rare4/{CODE}${CODE}_1",
    f"{ROOT}rare5/{CODE}${CODE}_4", f"{ROOT}ability_skill/ability_skill_other$ability_skill_other",
    f"{ROOT}ability_skill/../rare5/{CODE}${CODE}_1", f"{ROOT}ability_skill/ability_skill_{CODE}$ability_skill_{CODE}_x",
])
def test_paths_outside_this_character_are_refused(ready, path):
    rejected(ready, full(extras={"programs": {path: encoded(program())}}), "技能程序路径越界")


def test_unreferenced_items_are_refused(ready):
    rejected(ready, full(abilityEdits=edits(ability=False, skill=MAIN), extras={"programs": {
        FREE: encoded(program(unique(int(UID)))), MAIN: encoded(program())}}), "技能程序未被引用")
    rejected(ready, request(extras={"programs": {MAIN: encoded(program())}}), "技能程序未被引用")
    rejected(ready, full(extras={"programs": {FREE: encoded(program())}}), f"固有状态未被引用：{UID}")
    rejected(ready, full(extras={"strings": {f"ability_skill_{CODE}": "x", "lonely_text": "y"}}), "文案键未被引用：lonely_text")


def test_referenced_but_missing_items_are_refused(ready):
    rejected(ready, request(abilityEdits=edits()), "被引用的技能程序缺失")
    rejected(ready, request(abilityEdits=edits(ability=False, skill=MAIN)), "被引用的技能程序缺失")
    rejected(ready, full(extras={"uniqueConditions": None}), f"被引用的固有状态不存在：{UID}")


def test_program_tier_must_match_the_skill_tier(ready):
    second = MAIN[:-1] + "2"
    rejected(ready, request(extras={"programs": {second: encoded(program())}},
                            abilityEdits=edits(ability=False, skill=second)), "档号与引用它的技能档不一致")


@pytest.mark.parametrize("command,match", [
    (["Command", ["ShowEffect", "x", ["SpecifyEffectDirectly", "battle/effect/skill_unique/none/none_hit"], -1,
                  ["ForesideOfCharacter"], ["PlayOnlyFirstSequence"], ["CD"], 0, 0, 0, False, False, ["None"]]], "none_hit"),
    (unique(424242), "被引用的固有状态不存在：424242"),
])
def test_program_dependencies_must_exist_in_the_view(ready, command, match):
    rejected(ready, full(extras={"programs": {FREE: encoded(program(unique(int(UID)), command))}}), match)


@pytest.mark.parametrize("row,match", [
    (["wfx:24:3", *STATE[1][1:]], "固有状态 .* 无效"),
    ([*STATE[1][:2], "battle/common/unique_condition/none", *STATE[1][3:]], "图标不存在"),
    (STATE[1][:-1], "列数 14"),
])
def test_invalid_state_rows_are_refused(ready, row, match):
    rejected(ready, full(extras={"uniqueConditions": {UID: row}}), match)


def test_failed_ability_edit_rolls_back_the_whole_submit(ready):
    source, store, ops, server = ready
    body = full()
    body["abilityEdits"]["operations"][0]["cells"][0]["old"] = "wrong"
    rejected(ready, body, "c0|old|旧值|expected|assert")
    # The IDs stay free: the corrected request succeeds afterwards.
    assert clone(ops, full(), server_dir=server)["ok"]


def test_losing_the_reference_later_blocks_the_export(ready):
    source, store, ops, server = ready
    clone(ops, full(), server_dir=server)
    from wf.studio.ability import AbilityEditor
    row = AbilityEditor(ops.source, store=store, server_dir=server).read(NEW)["entries"][0]["rows"][0]
    back = valid_row("mother_0")
    draft = AbilityEditor(ops.source, store=store, server_dir=server).apply(NEW, {"operations": [{
        "op": "set_cells", "table": "ability", "key": NEW + "2", "row": 0, "row_count": 1, "column_space": "native",
        "cells": [{"column": 51, "old": back[51], "new": "20000"}]}, {
        "op": "set_cells", "table": "ability", "key": NEW + "1", "row": 0, "row_count": 1, "column_space": "native",
        "cells": cells(row, dict(enumerate(back)))}]})["changeset"]
    with pytest.raises(DraftError, match="未被引用"):
        compile_clone(source, store, draft, server_dir=server)


def test_profile_replaces_race_identity_status_and_speech(ready):
    source, store, ops, server = ready
    char = rows(source.raw(T.CHAR))[OLD]
    files = dict(source.view.files)
    donor = core.read_csv_lines(__import__("zlib").decompress(char).decode("utf-8"))[0]
    other = [*donor]
    other[0], other[4], other[27] = "other", "Beast", "111008"
    files["common", T.CHAR] = ordered({OLD: char, "111008": leaf([other])})
    files["common", T.STATUS] = ordered({OLD: rows(files["common", T.STATUS])[OLD], "111008": ordered({"1": leaf([["8", "9"]])})})
    files["common", "character/mother/voice/home/home_0.mp3"] = b"donor-clip"
    source = StudioSource(View(files))
    ops = DraftOps(source, store=store, characters=ops.character_list)
    speech = [["0", "2", "", "新台词", "home/new_line"], ["2", "", "", "加入", "ally/join"], ["1", "", "1", "进化", "ally/evolution"]]
    profile = {"race": "Beast", "identityCharacterId": "111008", "statusFrom": "111008", "speech": speech}
    draft = clone(ops, request(profile=profile), server_dir=server)["changeset"]
    members = clone_members(source, store, draft)
    row = core.read_csv_lines(core.read_orderedmap_file_from_bytes(members["common", T.CHAR])[NEW])[0]
    assert (row[4], row[27], row[17]) == ("Beast", "111008", NEW)
    assert rows(members["common", T.STATUS])[NEW] == rows(files["common", T.STATUS])["111008"]
    assert core.read_csv_lines(core.read_orderedmap_file_from_bytes(members["common", T.SPEECH])[NEW]) == speech
    assert ("common", f"character/{CODE}/voice/home/home_0.mp3") not in members
    for bad in ({"race": "Robot"}, {"statusFrom": "999"}, {"identityCharacterId": "999"}):
        with pytest.raises(DraftError):
            clone(ops, {**request(profile=bad), "to": "139987", "code": "other_demo"}, server_dir=server)
    assert store.load("139987") is None


def test_route_returns_the_failure_and_writes_nothing(ready):
    source, store, _, server = ready
    app = StudioApp(source, drafts=store, server_dir=server, screenshot_dirs=[])
    bad = app.dispatch("POST", "/api/studio/characters/clone", {}, full(extras={"uniqueConditions": None}))
    assert bad.status == 400 and "固有状态不存在" in json.loads(bad.body)["error"] and not store.directory(NEW).exists()
    good = app.dispatch("POST", "/api/studio/characters/clone", {}, full())
    assert good.status == 200 and any(c["rule"] == "character.extras" for c in json.loads(good.body)["checks"])


def test_program_kind_uses_the_draft_rarity():
    assert program_kind(MAIN, CODE, "5") == "skill" and program_kind(FREE, CODE, "5") == "ability"
    with pytest.raises(DraftError):
        program_kind(MAIN, CODE, "4")


def test_clone_accepts_fixed_battle_voices_the_donor_does_not_have(ready):
    source, store, ops, server = ready
    clone(ops, request(), server_dir=server)
    assert ops._registered_voice(NEW, "battle/skill_2") == {"subtitle": ""}
    with pytest.raises(DraftError, match="不是已登记的语音路径"):
        ops._registered_voice(NEW, "battle/unknown_9")
    with pytest.raises(DraftError, match="不是已登记的语音路径"):
        ops._registered_voice(OLD, "battle/skill_2")
