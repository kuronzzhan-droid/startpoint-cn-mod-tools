"""Skill refresh, text consistency, safety and same-draft summon regressions."""
import json
from hashlib import sha256
from types import SimpleNamespace
import pytest
import wf_quest_lib as codec

from test_studio_skill_template import (skill_env, CID, NEW_KEY, DSL, ACTION, CHARACTER, request,
                                       skill_tree, encode_tree, effect_files, action_row, ordered, leaf, rows)
from test_studio_skill_template_core import root, cmd, area, attack, Source
from wf.balance.rows import split_leaf
from wf.boss.edit_state import merge_keys
from wf.studio.ability import AbilityEditor, AFTER_TEMPLATE
from wf.studio.deliver_bridge import compile_draft
from wf.studio.drafts import DraftStore
from wf.studio.skill_template_compile import compile_skill_template
from wf.studio.skill_template_validation import validate_tree
from wf.studio.skill_template_catalog import template_detail
from wf.studio.drafts import DraftError
from wf.studio.skill_template_text import TEXT
from wf.studio.text_panel import MAIN_ICON
from wf.text.json_patch import patch_columns
from wf.text.model import ABILITY, CUSTOM, SERVER_TARGET, RANK_TARGET
from test_studio_ability_text import formal, attach, native_row, leader_text
from test_studio_ability_text import CID as FORMAL_CID, CODE as FORMAL_CODE


def test_refresh_after_source_drift_and_text_mirrors(skill_env, tmp_path):
    source, store, editor, official = skill_env
    editor.apply(CID, request())
    changed = skill_tree()
    changed[11][1][-1][1][6] = [{"min": 9, "max": 9}]
    official["common", DSL] = encode_tree(changed)
    with pytest.raises(DraftError, match="输入已变化"):
        compile_skill_template(source, store, store.load(CID))
    update = request(text={"1": {"name": "New skill", "description": "New description"}})
    assert editor.preview(CID, update)["ok"]
    editor.apply(CID, update)
    from wf.studio.deliver_bridge import compile_draft
    server = tmp_path / "server"
    for name in ("character", "character_text", "character_text_rank_p5b"):
        path = server / f"assets/cdndata/{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"keep": [["untouched"]]}', encoding="utf-8")
    members, mirrors, _, _, _ = compile_draft(source, store, store.load(CID), server_dir=server)
    from wf.balance.rows import split_leaf
    text = split_leaf(codec.parse_node(members["common", TEXT])[CID], TEXT)
    assert text[0][4:6] == ["New skill", "New description"]
    doc = json.loads(mirrors["assets/cdndata/character_text.json"])
    assert doc[CID] == text and doc["keep"] == [["untouched"]]
    assert "assets/cdndata/character_text_rank_p5b.json" not in mirrors
    assert json.loads(mirrors["assets/cdndata/character.json"])[CID][0][8] == NEW_KEY
    from wf.studio.ability import AbilityEditor
    ability = AbilityEditor(source, store=store)
    assert ability.read(CID)["slots"]["action_skill"] == NEW_KEY
    assert ability.read(CID)["entries"][-1]["rows"][0][:2] == ["New skill", "New description"]


def test_existing_ability_edit_remains_visible_before_template_takeover(skill_env):
    source, store, editor, _ = skill_env
    from wf.studio.ability import AbilityEditor
    ability = AbilityEditor(source, store=store)
    ability.apply(CID, {"operations": [{"op": "set_cells", "table": "action_skill", "key": "donor",
        "level": "1", "row": 0, "row_count": 1, "column_space": "native", "shared_ok": True,
        "cells": [{"column": 4, "old": "100", "new": "101"}]}]})
    from wf.studio.summon import _effective
    effective = _effective(source, store, store.load(CID))
    assert codec.parse_node(effective.raw(ACTION))["donor"]["1"].split(",")[4] == "101"
    editor.apply(CID, request())
    assert ability.read(CID)["slots"]["action_skill"] == NEW_KEY


def _two_tier_template(skill_env, tmp_path, layers):
    source, store, _, official = skill_env
    row = action_row()
    second = ["Official skill II", *row[1:]]
    official["common", ACTION] = ordered({"donor": ordered({"1": leaf([row]), "2": leaf([second])})})
    text_table = codec.parse_node(source.raw(TEXT))
    text = [*split_leaf(text_table[CID], TEXT)[0], ""]
    source.view.files["common", TEXT] = ordered({**rows(source.raw(TEXT)), CID: leaf([text])})
    source._raw.clear()
    server = tmp_path / "mirrors"
    raw = {}
    for target in (SERVER_TARGET, RANK_TARGET, "assets/cdndata/character.json"):
        path = server / target
        path.parent.mkdir(parents=True, exist_ok=True)
        contents = b'{ "keep" : [["untouched"]] }\n'
        if target in layers:
            contents = merge_keys(contents, {CID: [[*text[:2], target, *text[3:]]]})
        path.write_bytes(contents)
        raw[target] = contents
    from wf.studio.skill_template import SkillTemplateEditor
    return source, store, SkillTemplateEditor(source, store=store, server_dir=server), server, raw


def _pair(old, new):
    return {"old": old, "new": new}


@pytest.mark.parametrize("layers", [(SERVER_TARGET,), (SERVER_TARGET, RANK_TARGET), (RANK_TARGET,)])
def test_template_ability_and_two_tiers_replay_with_actual_rank_membership(skill_env, tmp_path, layers):
    source, store, template, server, raw = _two_tier_template(skill_env, tmp_path, layers)
    ability = AbilityEditor(source, store=store, server_dir=server, cache=True)
    ability.apply(CID, {"operations": [{"op": "set_cells", "table": "action_skill", "key": "donor",
        "level": "1", "row": 0, "row_count": 1, "column_space": "native", "shared_ok": True,
        "cells": [{"column": 4, **_pair("100", "101")}]}]})
    template_change = template.apply(CID, request())["change"]
    assert ability.text_panel(CID)["server"]["effectiveSource"] == layers[-1]
    attach_existing = {"op": "attach_key", "table": "ability", "slot": 1, "key": "1",
                       "old_key": "", "column_space": "native"}
    attach_leader = {**attach_existing, "table": "leader_ability", "slot": 0}
    applied_slot = ability.apply(CID, {"operations": [attach_existing, attach_leader]})
    assert applied_slot["change"]["target"]["phase"] == AFTER_TEMPLATE
    override_key = "desc_override_fixture_ability"
    override = MAIN_ICON + "自身攻击力+10%"
    edits = {"character_text": {"0": _pair("Hero", "星之旅人"), "3": _pair("", "巡星者"),
                                "10": _pair("", "并肩同行")},
             "action_skill": {"1": {"c0": _pair("Official skill", "星光斩"), "c1": _pair("Original description", "攻击敌人")},
                              "2": {"c0": _pair("Official skill II", "星光斩·二"), "c1": _pair("Original description", "攻击敌人")}},
             "desc_override": {override_key: _pair(None, override)}}
    assert ability.text_panel(CID, edits, light=True)["leaderName"] == {
        "characterText": "并肩同行", "character": "并肩同行"}
    applied_text = ability.apply(CID, {"text": edits})
    assert len(applied_text["changeset"]["changes"]) == 3
    assert store.save(CID)["savedRevision"] == applied_text["changeset"]["revision"]

    reopened = DraftStore(store.root)
    read = AbilityEditor(source, store=reopened, server_dir=server).text_panel(CID)
    assert read["skillKey"] == NEW_KEY
    assert read["leaderName"] == {"characterText": "并肩同行", "character": "并肩同行"}
    assert read["server"]["inBase"] == (SERVER_TARGET in layers)
    assert read["server"]["inRank"] == (RANK_TARGET in layers)
    assert all(column["match"] for column in read["server"]["columns"])
    assert next(slot for slot in read["slots"] if slot["slot"] == 1)["overrideSources"] == [
        {"fromLevel": 0, "key": override_key, "value": override}]

    draft = reopened.load(CID)
    compiled = compile_draft(source, reopened, draft, server_dir=server)
    assert compile_draft(source, reopened, draft, server_dir=server) == compiled
    members, mirrors, before, _, _ = compiled
    action = codec.parse_node(members["common", ACTION])
    assert split_leaf(action["donor"]["1"], ACTION)[0][4] == "101"
    assert [split_leaf(action[NEW_KEY][level], ACTION)[0][:2] for level in ("1", "2")] == [
        ["星光斩", "攻击敌人"], ["星光斩·二", "攻击敌人"]]
    assert split_leaf(codec.parse_node(members["common", CHARACTER])[CID], CHARACTER)[0][17:20] == [
        "1", "并肩同行", "1"]
    assert codec.parse_node(members["common", CUSTOM])[override_key] == override
    text = split_leaf(codec.parse_node(members["common", TEXT])[CID], TEXT)[0]
    assert text[0] == "星之旅人" and text[3] == "巡星者" and text[4:8] == [
        "星光斩", "攻击敌人", "星光斩·二", "攻击敌人"]
    assert set(mirrors) & {SERVER_TARGET, RANK_TARGET} == set(layers)
    for target in layers:
        assert json.loads(mirrors[target])[CID] == [[*text[:2], target, *text[3:]]]
        assert mirrors[target] == patch_columns(raw[target], CID, {i: text[i] for i in (0, 3, 4, 5, 6, 7, 10)})
        assert before[target] == sha256(raw[target]).hexdigest()
        assert (server / target).read_bytes() == raw[target]
    with pytest.raises(DraftError, match="后续词条或文案"):
        reopened.revert(CID, template_change["id"])
    with pytest.raises(DraftError, match="旧值|old-value"):
        ability.apply(CID, {"text": {"character_text": {"0": _pair("Hero", "过期值")}}})
    with pytest.raises(DraftError, match="输入已变化|old-value"):
        template.apply(CID, request(text={"1": {"name": "另一个模板名"}}))
    assert reopened.load(CID) == draft
    reverted = reopened.revert(CID, applied_text["change"]["id"])
    assert [change["kind"] for change in reverted["changes"]] == ["ability_edit", "skill_template"]
    old_panel = AbilityEditor(source, store=reopened, server_dir=server).text_panel(CID)
    assert old_panel["skillKey"] == NEW_KEY and old_panel["slots"] == []


@pytest.mark.parametrize("rank_text", [False, True])
def test_formal_text_uses_c05_rows_and_replays_after_c06(formal, rank_text):
    from wf.studio.character_ability import CharacterAbilityEditor
    from wf.studio.character_skill import compile_character_skill
    from wf.studio.clone_tables import insert
    existing = codec.parse_node(formal.members["common", ACTION])[FORMAL_CODE]
    tiers = {}
    for level, leaf_text in existing.items():
        row = split_leaf(leaf_text, ACTION)[0]
        row[7] = ""
        tiers[level] = {"row": row, "tree": root(attack(int(level)))}
    compiled_skill = compile_character_skill(SimpleNamespace(source=formal.source, store=formal.store),
        identity={"id": FORMAL_CID, "code": FORMAL_CODE, "rarity": 3, "element": 0},
        required_levels=["1", "2"], tiers=tiers, expected_revision=1, server_dir=formal.server)
    formal.members["common", ACTION] = insert(formal.source.raw(ACTION), compiled_skill["additions"][ACTION], ACTION)
    formal.members.update(compiled_skill["members"])
    unprojected = ["New hero", *[""] * 11]
    formal.members["common", TEXT] = insert(formal.source.raw(TEXT), {FORMAL_CID: leaf([unprojected])}, TEXT)
    editor = CharacterAbilityEditor(formal.source, formal.store, formal.candidate,
                                    server_dir=formal.server, rank_text=rank_text)
    aid, lid = FORMAL_CID + "1", FORMAL_CID
    operations = [attach("ability", aid, 1, native_row("ability", FORMAL_CODE + "_1")),
                  attach("leader_ability", lid, 0, native_row("leader_ability", FORMAL_CODE))]
    editor.apply(FORMAL_CID, {"operations": operations, "text": leader_text()},
                 expected_revision=formal.draft["revision"])
    value = MAIN_ICON + "自身攻击力+10%\n" + MAIN_ICON + "自身生命值+20%"
    override_key = "desc_override_" + FORMAL_CODE + "_1"
    text = {"character_text": {"0": _pair("New hero", "巡游者"), "3": _pair("", "夜行客"),
                               "10": _pair("Leader title", "结伴而行")},
            "action_skill": {"1": {"c0": _pair("Strike", "星芒"), "c1": _pair("Damage", "攻击敌人")},
                             "2": {"c0": _pair("Strike+", "星芒·二"), "c1": _pair("Damage", "攻击敌人")}},
            "desc_override": {override_key: _pair(None, value)}}
    applied = editor.apply(FORMAL_CID, {"text": text}, expected_revision=2)
    assert editor.save(FORMAL_CID, expected_revision=3)["savedRevision"] == 3
    store = DraftStore(formal.store.root)
    reopened = CharacterAbilityEditor(formal.source, store, formal.candidate,
                                      server_dir=formal.server, rank_text=rank_text)
    panel = reopened.text_panel(FORMAL_CID)
    assert panel["revision"] == 3
    assert panel["leaderName"] == {"character": "结伴而行", "characterText": "结伴而行"}
    assert panel["server"]["inRank"] is rank_text
    assert all(column["match"] for column in panel["server"]["columns"])
    assert {field["location"]: field["value"] for field in panel["fields"]} == {
        "character_text.0": "巡游者", "character_text.3": "夜行客", "action_skill.1.c0": "星芒",
        "action_skill.1.c1": "攻击敌人", "action_skill.2.c0": "星芒·二", "action_skill.2.c1": "攻击敌人",
        "desc_override." + override_key: value}
    assert next(slot for slot in panel["slots"] if slot["slot"] == 1)["overrideSources"] == [
        {"fromLevel": 0, "key": override_key, "value": value}]
    compiled = formal.compile(store.load(FORMAL_CID), rank_text)
    assert formal.compile(applied["changeset"], rank_text) == compiled
    edited_skill = codec.parse_node(compiled["client"][ACTION])[FORMAL_CODE]
    assert [split_leaf(edited_skill[level], ACTION)[0][7] for level in ("1", "2")] == [
        entry["program"] for entry in compiled_skill["levels"]]
    assert split_leaf(codec.parse_node(compiled["client"][ABILITY])[aid], ABILITY)[0][0] == FORMAL_CODE + "_1"
    assert set(compiled["servers"]) == ({SERVER_TARGET, RANK_TARGET} if rank_text else {SERVER_TARGET})
    assert "\n" in split_leaf(codec.parse_node(compiled["client"][CUSTOM])[override_key], CUSTOM)[0][0]


def test_override_projects_first_row_after_awake_filter():
    from wf.balance.rows import join_leaf
    from wf.studio.text_panel import override_slots
    character = [""] * 37
    character[17], character[19] = "leader", "ability"
    rows = [["awake", "true", "", "1", "2"], ["normal", "true", "", "0", ""],
            ["later", "true", "", "2", "1"]]
    leader = [["awakened_lead", "2", "1"], ["lead", "0", ""]]
    slots = override_slots(character, {"leader": join_leaf("", leader)},
                           {"ability": join_leaf("", rows)}, {})
    assert slots[1]["overrideSources"] == [{"fromLevel": 0, "key": "desc_override_normal"},
                                           {"fromLevel": 2, "key": "desc_override_awake"},
                                           {"fromLevel": 3, "key": "desc_override_normal"}]
    assert slots[0]["overrideSources"] == [{"fromLevel": 0, "key": "desc_override_lead"},
                                           {"fromLevel": 2, "key": "desc_override_awakened_lead"}]


def test_missing_element_context_is_uncloneable_not_catalog_error():
    source = Source()
    source.official["character"] = {}
    value = skill_tree()
    value[11][1][0][1][2] = ["ResolveByElement", "battle/effect/generic/demo", 255]
    for path in source.raws:
        source.raws[path] = encode_tree(value)
    detail = template_detail(source, "donor")
    assert detail["cloneable"] is False
    assert any(c["level"] == "error" for c in detail["tiers"][0]["checks"])


def test_target_effect_color_is_preferred_and_source_fallback_is_explicit(skill_env):
    _, _, editor, official = skill_env
    base = "battle/effect/generic/shine"
    value = skill_tree()
    value[11][1][0][1][2] = ["ResolveByElement", base, 255]
    official["common", DSL] = encode_tree(value)
    official.update(effect_files(directory=base + "/shine_yellow", name="shine_yellow"))
    result = editor.preview(CID, request(element=1))
    assert any(c["rule"] == "skill-template.effect-color" for c in result["checks"])
    assert result["summary"]["effectFamilies"][0]["source"].endswith("shine_yellow")
    official.update(effect_files(directory=base + "/shine_blue", name="shine_blue"))
    result = editor.preview(CID, request(element=1))
    assert not any(c["rule"] == "skill-template.effect-color" for c in result["checks"])
    assert result["summary"]["effectFamilies"][0]["source"].endswith("shine_blue")


@pytest.mark.parametrize("name,args", [("AddCombo", [[1]]), ("AddFeverPoint", [[1]]),
                                       ("CreateBarrier", [-17, [1], ["None"]])])
def test_additional_native_slv_slots_reject_scalar_arrays(name, args):
    with pytest.raises(ValueError, match="SLvValue"):
        validate_tree(root(cmd(name, *args)))


def test_callback_cd_coordinate_and_invalid_hit_target_are_rejected():
    value = root(area())
    nested = area(coord=["CD"], target=2)
    value[11][1][0][1][23][1].append(nested)
    with pytest.raises(ValueError, match="CD|坐标"):
        validate_tree(value)
    value = root(area(target=9999))
    with pytest.raises(ValueError):
        validate_tree(value)


def test_summon_and_template_joint_compile_from_one_draft(skill_env, tmp_path):
    source, store, editor, official = skill_env
    from test_studio_summon import fixture_files, MOTHER, NEW_BALL, request as ball_request
    from wf.studio.summon import SummonEditor
    fixture = fixture_files()
    for (kind, logical), raw in fixture.items():
        if logical in (CHARACTER, ACTION):
            existing = codec.parse_node(source.raw(logical))
            incoming = codec.parse_node(raw)
            source.view.files[kind, logical] = codec.build_node({**existing, **incoming})
        elif logical != TEXT:
            source.view.files[kind, logical] = raw
    prefix = "battle/effect/skill_unique/donor/shine"
    # Every animation shares the same synthetic texture, as an ordinary atlas family does.
    sheet = "battle/effect/skill_unique/donor/donor.atlas.amf3.deflate"
    from wf.studio.deliver_media import tree
    atlas = tree(official["common", sheet])
    for suffix in ("_ready_generation", "_ready_left", "_ready_right", "_appear", "_disappear"):
        assets = effect_files(name="shine" + suffix)
        atlas.extend(tree(assets["common", sheet]))
        official.update(assets)
    official["common", sheet] = encode_tree(atlas)
    source._raw.clear()
    ball = SummonEditor(source, store=store).apply(CID, ball_request())
    summon = {**ball["skillTemplate"]["summon"], "effectPrefix": prefix}
    assert editor.preview(CID, request(summon=summon))["ok"]
    editor.apply(CID, request(summon=summon))
    from wf.studio.skill_template_inputs import current_source
    effective = current_source(source, store, store.load(CID))
    members, _, _ = compile_skill_template(effective, store, store.load(CID), official_source=source)
    from wf.studio.pf_dsl import nodes
    program = next(raw for (_, path), raw in members.items() if path.endswith(".action.dsl.amf3.deflate"))
    assert next(nodes(tree(program), "CreateSummonsMultiball"))[2] == int(NEW_BALL)
