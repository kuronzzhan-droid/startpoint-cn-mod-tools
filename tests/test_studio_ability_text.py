"""Text and skill tiers cannot bypass wf text or either server mirror."""
from copy import deepcopy
import json
from types import SimpleNamespace
import zlib

import pytest

import wf_quest_lib as codec
from wf.balance.rows import TABLES, join_leaf, split_leaf
from wf.studio.ability import AbilityEditor, compile_ability_operations
from wf.studio.drafts import DraftError, DraftStore
from wf.text.model import CHARACTER, CHARACTER_TEXT, CUSTOM, SERVER_TARGETS
from wf.dsl.references import DSL_SUFFIX
from wf.studio import character_create, character_values
from wf.studio.character_ability import CharacterAbilityEditor, compile_character_abilities
from wf.studio.character_clone import overlay_source
from wf.studio.clone_ids import character_claims
from wf.studio.clone_tables import insert, leaf, rows
from wf.studio.source import StudioSource
from wf.text.model import ABILITY, ACTION_SKILL, LEADER, cells, custom_text
from wf.view.layout import col
from test_m11_dsl_gate import dsl
from test_studio_character_create import CID, CODE, SPEC, View
from test_studio_character_values import ordered, template_row
from test_m1_balance import valid_row
from test_studio_ability import Source, full, skill_row


def setup(tmp_path, *, shared=False):
    source = Source(shared=shared)
    text = ["英雄", "LANG", "角色介绍", "白狼骑士", "斩击", "攻击敌人", "斩击+", "攻击敌人", "斩击++", "攻击敌人", "队长", "声优"]
    characters = codec.parse_node(source.raw[CHARACTER])
    source.raw[CHARACTER_TEXT] = codec.build_node({cid: join_leaf("\r\n", [text]) for cid in characters})
    source.raw[CUSTOM] = codec.build_node({"desc_override_first": "自身攻击力提升"})
    server = tmp_path / "server"
    for target in SERVER_TARGETS:
        path = server / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({cid: [text] for cid in characters}, ensure_ascii=False, indent=2), "utf-8")
    ed = AbilityEditor(source, store=DraftStore(tmp_path / "draft"), server_dir=server)
    return ed, server


def text_operations(value="对敌人造成伤害", *, shared_ok=False):
    return [{"op": "set_cells", "table": "action_skill", "key": "hero", "level": str(i),
             "row": 0, "row_count": 1, "shared_ok": shared_ok,
             "cells": [{"column": "c1", "old": "攻击敌人", "new": value}]} for i in (1, 2, 3)]


def compile_text(ed, server):
    return compile_ability_operations(ed.source, ed.store, ed.store.load("139985"), server)


def test_visible_columns_synchronize_client_and_both_mirrors(tmp_path):
    ed, server = setup(tmp_path)
    old = {target: (server / target).read_bytes() for target in SERVER_TARGETS}
    ed.apply("139985", {"operations": text_operations()})
    result = compile_text(ed, server)
    client = split_leaf(codec.parse_node(result["client"][CHARACTER_TEXT])["139985"], "character_text")[0]
    assert [client[c] for c in (5, 7, 9)] == ["对敌人造成伤害"] * 3
    for target in SERVER_TARGETS:
        row = json.loads(result["servers"][target])["139985"][0]
        assert row == client
        assert (server / target).read_bytes() == old[target]
    assert set(result["server_before"]) == set(SERVER_TARGETS)
    assert "\r\n" in codec.parse_node(result["client"][TABLES["action_skill"]])["hero"]["1"]


def test_visible_text_rules_missing_mirror_partial_tiers_and_misbound_key(tmp_path):
    ed, server = setup(tmp_path)
    for request, match in [({"operations": text_operations("生命值100%以下时攻击力提升")}, "text rules"),
                           ({"operations": text_operations()[:1]}, "every existing"),
                           ({"operations": [{**op, "key": "other"} for op in text_operations()]}, "not an owner")]:
        with pytest.raises(DraftError, match=match):
            ed.apply("139985", request)
        assert ed.store.load("139985") is None
    (server / SERVER_TARGETS[1]).unlink()
    with pytest.raises(DraftError):
        ed.apply("139985", {"operations": text_operations()})
    assert ed.store.load("139985") is None


def test_shared_visible_skill_requires_opt_in_and_updates_all_owners(tmp_path):
    ed, server = setup(tmp_path, shared=True)
    with pytest.raises(DraftError, match="owners=.*shared_ok"):
        ed.apply("139985", {"operations": text_operations()})
    ed.apply("139985", {"operations": text_operations(shared_ok=True)})
    result = compile_text(ed, server)
    for target in SERVER_TARGETS:
        document = json.loads(result["servers"][target])
        assert document["139985"][0][5] == document["100"][0][5] == "对敌人造成伤害"


def test_mirror_drift_and_foreign_draft_identity_rejected(tmp_path):
    ed, server = setup(tmp_path)
    ed.apply("139985", {"operations": text_operations()})
    target = server / SERVER_TARGETS[1]
    target.write_text(target.read_text("utf-8") + "\n", "utf-8")
    with pytest.raises(ValueError, match="输入已变化"):
        compile_text(ed, server)
    source_version = ed.source.version
    ed.source.version = "1.4.234"
    with pytest.raises(DraftError, match="baseView"):
        ed.read("139985")
    ed.source.version = source_version
    draft = ed.store.load("139985")
    draft["code"] = "wrong"
    with pytest.raises(ValueError, match="code"):
        compile_ability_operations(ed.source, ed.store, draft, server)


def test_skill_tier_delete_insert_move_preserves_one_row_per_tier(tmp_path):
    ed, server = setup(tmp_path)
    rows = [skill_row("斩击" + "+" * (i - 1)) for i in (1, 2, 3)]
    delete = {"op": "delete_row", "table": "action_skill", "key": "hero", "level": "2",
              "row": 0, "row_count": 3, "cells": full(rows[1], "delete_row")}
    ed.apply("139985", {"operations": [delete]})
    removed = compile_text(ed, server)
    assert json.loads(removed["servers"][SERVER_TARGETS[0]])["139985"][0][8:10] == ["", ""]
    preview = ed.row_preview("139985", "action_skill", "hero", level="3")
    assert preview["before"]["cells"] == rows[2] and preview["after"]["cells"] is None
    new = skill_row("斩击+", "150")
    insert = {**delete, "op": "insert_row", "row_count": 2, "cells": full(new, "insert_row")}
    ed.apply("139985", {"operations": [insert]})
    move = {**delete, "op": "move_row", "to_row": 2, "cells": full(new, "move_row")}
    ed.apply("139985", {"operations": [move]})
    result = compile_text(ed, server)
    table = codec.parse_node(result["client"][TABLES["action_skill"]])["hero"]
    assert set(table) == {"1", "2", "3"}
    assert [split_leaf(table[level], "action_skill")[0] for level in ("1", "2", "3")] == [rows[0], rows[2], new]
    assert all(len(split_leaf(leaf, "action_skill")) == 1 for leaf in table.values())
    snapshot = deepcopy(ed.store.load("139985"))
    with pytest.raises(DraftError, match="三档上限"):
        ed.apply("139985", {"operations": [{**insert, "row_count": 3}]})
    assert ed.store.load("139985") == snapshot


def test_text_request_cannot_edit_previous_key_after_attach(tmp_path):
    ed, server = setup(tmp_path)
    skill = codec.parse_node(ed.source.raw[TABLES["action_skill"]])
    skill["new_skill"] = deepcopy(skill["hero"])
    ed.source.raw[TABLES["action_skill"]] = codec.build_node(skill)
    request = {"operations": [
        {"op": "attach_key", "table": "action_skill", "key": "new_skill", "old_key": "hero", "slot": 0},
        *text_operations()]}
    with pytest.raises(DraftError, match="key.*不同"):
        ed.apply("139985", request)
    assert ed.store.load("139985") is None


@pytest.mark.parametrize("levels,match", [
    ({"2": [full(["技能", "攻击敌人", "100"], "insert_row")]}, "contiguous"),
    ({"1": [full(["技能", "攻击敌人", "100"], "insert_row")] * 2}, "单行"),
    ({"1": [full(["技能", "攻击敌人"], "insert_row")]}, "列数"),
])
def test_new_skill_key_rejects_missing_tier_multiline_and_truncated_row(tmp_path, levels, match):
    ed, _ = setup(tmp_path)
    request = {"operations": [{"op": "attach_key", "table": "action_skill", "slot": 0,
                               "key": "new_skill", "old_key": "hero", "levels": levels}]}
    with pytest.raises(DraftError, match=match):
        ed.apply("139985", request)
    assert ed.store.load("139985") is None

# Formal-character fixtures use the C01 reservation API and C02's actual row builder.

OLD = "123"
PRIVATE_STRING = "fixture_invoke_name"
SHARED_STRING = "fixture_shared_invoke"
PROGRAM = "battle/action/skill/action/rare5/new_hero$new_hero_1"
CHILD = "battle/action/skill/action/rare5/new_hero$child"


def native_row(table, key, *, awake="0", invoke=None):
    row = valid_row(key)
    row[3:5] = [awake, "1" if awake != "0" else ""]
    if table == "leader_ability":
        row = row[:1] + row[3:]
    if invoke is not None:
        for field, value in zip(("kind", "string_id", "action_path"), ("629", *invoke)):
            row[col(table, "instant_content", field)] = value
    return row


def attach(table, key, slot, row=None, **extras):
    operation = {"op": "attach_key", "table": table, "slot": slot, "key": key,
                 "old_key": "(None)", "column_space": "native", **extras}
    if row is not None:
        operation["rows"] = [full(row, "insert_row")]
    return operation


def leader_text(new="Leader title", old=""):
    return {"character_text": {"10": {"old": old, "new": new}}}


def invoke_request(sid=PRIVATE_STRING, path=PROGRAM):
    return {"operations": [attach("ability", CID + "1", 1,
                                  native_row("ability", CODE + "_1", invoke=(sid, path)))],
            "text": {"custom_ability_string": {sid: {"old": None, "new": "Chasing strike"}}}}


@pytest.fixture
def formal(tmp_path, request):
    donor = template_row(3, 0)
    donor[17:25] = [OLD, "Donor leader", OLD + "1", "(None)", "(None)", "(None)", "(None)", "(None)"]
    text = ["Donor", "", "", "", "Strike", "Damage", "Strike+", "Damage", "", "", donor[18], ""]
    leader_invoke = (SHARED_STRING, PROGRAM) if getattr(request, "param", False) else None
    source = StudioSource(View({("common", logical): ordered(leaves) for logical, leaves in {
        CHARACTER: {OLD: leaf([donor])},
        CHARACTER_TEXT: {OLD: leaf([text])},
        ABILITY: {OLD + "1": zlib.compress(join_leaf("\r\n", [
            native_row("ability", "fixture_donor", invoke=(SHARED_STRING, PROGRAM))]).encode(), level=1)},
        LEADER: {OLD: leaf([native_row("leader_ability", "fixture_leader", invoke=leader_invoke)])},
        ACTION_SKILL: {"fixture_original": ordered({"1": leaf([skill_row()])})},
        CUSTOM: {SHARED_STRING: leaf([["Shared strike"]])},
    }.items()}))
    server = tmp_path / "server"
    for i, target in enumerate(SERVER_TARGETS):
        output = server / target
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text('{"123" : ' + json.dumps([text], indent=i + 1) + '}\n', encoding="utf-8")
    store = DraftStore(tmp_path / "draft")
    draft = character_create.save(SimpleNamespace(source=source, store=store), SPEC, server_dir=server)

    row = character_values.build_character_row(
        donor, identity={"id": CID, "code": CODE, "rarity": 3, "element": 0, "races": ["Human"],
                         "type": 2, "gender": "Female", "stance": "Supporter"},
        resources={}, references={"action_skill": CODE})
    own_text = ["New hero", "", "", "", "Strike", "Damage", "Strike+", "Damage", "", "", "", ""]
    tiers = {}
    for level in ("1", "2"):
        skill = skill_row()
        skill[0], skill[1], skill[7] = "Strike" + "+" * (int(level) - 1), "Damage", PROGRAM
        tiers[level] = leaf([skill])
    additions = {CHARACTER: {CID: leaf([row])}, CHARACTER_TEXT: {CID: leaf([own_text])},
                 ACTION_SKILL: {CODE: ordered(tiers)}}
    members = {("common", logical): insert(source.raw(logical), leaves, logical)
               for logical, leaves in additions.items()}
    members["common", PROGRAM + DSL_SUFFIX] = dsl(["Command", ["Trace", "safe"]])
    case = SimpleNamespace(source=source, store=store, server=server, members=members, draft=draft)
    case.candidate = lambda _: overlay_source(source, members)
    case.editor = CharacterAbilityEditor(source, store, case.candidate, server_dir=server, rank_text=True)
    case.compile = lambda current, rank_text=True: compile_character_abilities(
        source, case.candidate(current), store, current, server_dir=server, rank_text=rank_text)
    return case


def test_formal_six_slots_leader_string_two_mirrors_save_reopen_and_revert(formal):
    request = invoke_request()
    request["operations"] += [
        attach("ability", CID + str(slot), slot, native_row("ability", CODE + "_" + str(slot)))
        for slot in range(2, 7)]
    request["operations"].append(attach("leader_ability", CID, 0, native_row("leader_ability", CODE)))
    request["text"].update(leader_text())
    request["text"]["desc_override"] = {"desc_override_" + CODE: {"old": None, "new": "Team effect"}}
    base_mirrors = {target: (formal.server / target).read_bytes() for target in SERVER_TARGETS}
    initial = formal.compile(formal.draft)
    preview = formal.editor.preview(CID, request, expected_revision=1)
    assert preview["serverTargets"] == list(SERVER_TARGETS)
    assert formal.store.load(CID) == formal.draft
    applied = formal.editor.apply(CID, request, expected_revision=1)
    assert len(applied["changeset"]["changes"]) == 1
    edit = {"operations": [
        {"op": "set_cells", "table": "ability", "key": CID + "2", "column_space": "native",
         "row": 0, "row_count": 1, "cells": [
             {"column": 3, "old": "0", "new": "2"}, {"column": 4, "old": "", "new": "1"}]}],
        "text": {**leader_text("Revised leader", "Leader title"),
                 "custom_ability_string": {PRIVATE_STRING: {"old": "Chasing strike", "new": "Follow-up strike"}}}}
    current = formal.editor.apply(CID, edit, expected_revision=2)["changeset"]
    saved = formal.editor.save(CID, expected_revision=current["revision"])
    assert saved["savedRevision"] == saved["revision"] == 3
    reopened = CharacterAbilityEditor(formal.source, DraftStore(formal.store.root), formal.candidate,
                                      server_dir=formal.server, rank_text=True)
    dto = reopened.read(CID)
    assert dto["slots"]["ability"] == [CID + str(slot) for slot in range(1, 7)]
    assert dto["slots"]["leader_ability"] == CID
    assert dto["slots"]["leaderName"] == dto["slots"]["leaderNameText"] == "Revised leader"
    abilities = {e["slot"]: e["rows"] for e in dto["entries"] if e["table"] == "ability"}
    assert set(abilities) == set(range(1, 7))
    assert abilities[2][0][3:5] == ["2", "1"]
    assert dto["strings"][PRIVATE_STRING] == "Follow-up strike"
    assert dto["strings"]["desc_override_" + CODE] == "Team effect"
    assert PRIVATE_STRING in character_claims(saved)["stringIds"]

    compiled = formal.compile(saved)
    client = compiled["client"]
    actor = cells(codec.parse_node(client[CHARACTER])[CID])
    text = cells(codec.parse_node(client[CHARACTER_TEXT])[CID])
    assert actor[17:19] == [CID, "Revised leader"]
    assert custom_text(codec.parse_node(client[CUSTOM])[PRIVATE_STRING]) == "Follow-up strike"
    for logical, new_raw in client.items():
        old_leaves = rows(formal.source.raw(logical))
        assert {key: rows(new_raw)[key] for key in old_leaves} == old_leaves
    for target in SERVER_TARGETS:
        mirror = compiled["servers"][target]
        assert json.loads(mirror)[CID] == [text]
        assert json.loads(mirror)[OLD] == json.loads(base_mirrors[target])[OLD]
        assert mirror.startswith(base_mirrors[target].rsplit(b"}", 1)[0].rstrip() + b",")
        assert (formal.server / target).read_bytes() == base_mirrors[target]
    assert formal.compile(reopened.store.load(CID)) == compiled
    reverted = reopened.store.revert(CID, current["changes"][0]["id"])
    assert formal.compile(reverted) == initial
    assert PRIVATE_STRING not in character_claims(reverted)["stringIds"]
    assert reopened.read(CID)["slots"]["ability"] == ["(None)"] * 6


def test_formal_rank_overlay_stays_sparse(formal):
    editor = CharacterAbilityEditor(formal.source, formal.store, formal.candidate, server_dir=formal.server)
    request = {"operations": [attach("leader_ability", CID, 0, native_row("leader_ability", CODE))],
               "text": leader_text()}
    draft = editor.apply(CID, request, expected_revision=1)["changeset"]
    compiled = formal.compile(draft, rank_text=False)
    assert set(compiled["servers"]) == set(SERVER_TARGETS[:1])
    with pytest.raises(DraftError, match="rank mirror"):
        formal.compile(draft, rank_text=True)


def test_formal_allows_explicit_shared_references_without_owning_them(formal):
    request = invoke_request(SHARED_STRING)
    request.pop("text")
    request["shared_strings"] = [SHARED_STRING]
    request["operations"].append(attach("ability", OLD + "1", 2, shared_ok=True))
    change = formal.editor.apply(CID, request, expected_revision=1)["changeset"]
    assert SHARED_STRING not in character_claims(change)["stringIds"]
    assert formal.editor.read(CID)["strings"][SHARED_STRING] == "Shared strike"
    result = formal.compile(change)
    assert CUSTOM not in result["client"]
    assert rows(result["client"][ABILITY])[OLD + "1"] == rows(formal.source.raw(ABILITY))[OLD + "1"]


@pytest.mark.parametrize("failure, match", [
    ("empty key", "slot 1 requires private key"),
    ("absent shared key", "key does not exist"),
    ("no opt-in", "select an existing key explicitly"),
    ("missing string", "InvokeSkill.*custom_ability_string"),
    ("string collision", "new string key is occupied"),
    ("missing path", "action_path"),
    ("missing file", "InvokeSkill.*no_asset"),
    ("invalid DSL", "InvokeSkill.*ActionDsl"),
    ("missing child", "InvokeSkill.*child"),
    ("leader without title", "requires a c18/c10 name assertion"),
    ("leader without precedent", "leader kind 629 has no native precedent"),
    ("leader stale name", "old-value assertion.*c18"),
    ("stale slot", "old-value assertion.*c19"),
    ("awake flag", "awake_kind"),
    ("awake level", "awake_level"),
    ("server ID", "new character text key is occupied"),
])
def test_formal_failure_leaves_persisted_revision_untouched(formal, failure, match):
    request = invoke_request()
    operation = request["operations"][0]
    if failure == "empty key":
        operation["key"] = CID + "2"
    elif failure in {"absent shared key", "no opt-in"}:
        operation.pop("rows")
        operation["key"] = "5421" if failure == "absent shared key" else OLD + "1"
        operation["shared_ok"] = failure == "absent shared key"
        request.pop("text")
    elif failure == "missing string":
        request.pop("text")
    elif failure == "string collision":
        request = invoke_request(SHARED_STRING)
    elif failure in {"missing path", "missing file"}:
        request = invoke_request(path="(None)" if failure == "missing path" else PROGRAM + "_no_asset")
    elif failure == "invalid DSL":
        from wf.studio.deliver_media import encode_tree
        formal.members["common", PROGRAM + DSL_SUFFIX] = encode_tree(["Block", []])
    elif failure == "missing child":
        formal.members["common", PROGRAM + DSL_SUFFIX] = dsl(["Command", ["Trace", CHILD]])
    elif failure.startswith("leader"):
        row = native_row("leader_ability", CODE, invoke=(PRIVATE_STRING, PROGRAM)
                         if failure == "leader without precedent" else None)
        request = {"operations": [attach("leader_ability", CID, 0, row)]}
        if failure != "leader without title":
            request["text"] = leader_text(old="Wrong" if failure == "leader stale name" else "")
    elif failure == "stale slot":
        operation["old_key"] = OLD + "1"
    elif failure == "awake flag":
        operation["rows"][0][3]["new"] = "3"
    elif failure == "awake level":
        operation["rows"][0][3]["new"] = "1"
    elif failure == "server ID":
        path = formal.server / SERVER_TARGETS[1]
        path.write_text(json.dumps({CID: [["occupied"]]}), encoding="utf-8")

    before = (formal.store.directory(CID) / "changeset.json").read_bytes()
    with pytest.raises(ValueError, match=match):
        formal.editor.apply(CID, request, expected_revision=1)
    assert (formal.store.directory(CID) / "changeset.json").read_bytes() == before


@pytest.mark.parametrize("drift", ["mirror", "dsl", "row", "revision", "draft claim", "client key"])
def test_formal_rechecks_preimages_and_private_claims(formal, drift):
    if drift == "draft claim":
        other = {"characterId": "199001", "code": "other", "stringIds": [PRIVATE_STRING]}
        character_create.save(formal.editor, other, server_dir=formal.server)
        with pytest.raises(DraftError, match=PRIVATE_STRING):
            formal.editor.apply(CID, invoke_request(), expected_revision=1)
        assert formal.store.load(CID) == formal.draft
        return
    if drift == "client key":
        logical = ("common", ABILITY)
        raw = formal.source.view.files[logical]
        formal.source.view.files[logical] = insert(raw, {CID + "1": leaf([native_row("ability", "other")])},
                                                   ABILITY)
        # The effective source must be refreshed when its immutable base changes.
        formal.editor.source = StudioSource(View(formal.source.view.files))
        with pytest.raises(DraftError, match=CID + "1"):
            formal.editor.apply(CID, invoke_request(), expected_revision=1)
        assert formal.store.load(CID) == formal.draft
        return
    applied = formal.editor.apply(CID, invoke_request(), expected_revision=1)["changeset"]
    if drift == "mirror":
        path = formal.server / SERVER_TARGETS[1]
        path.write_bytes(path.read_bytes() + b"\n")
    elif drift == "dsl":
        formal.members["common", PROGRAM + DSL_SUFFIX] = dsl(["Command", ["Trace", "changed"]])
    elif drift == "row":
        request = {"operations": [{"op": "set_cells", "table": "ability", "key": CID + "1",
                                   "column_space": "native", "row": 0, "row_count": 1,
                                   "cells": [{"column": 3, "old": "2", "new": "1"}]}]}
        with pytest.raises(ValueError, match="old-value assertion"):
            formal.editor.apply(CID, request, expected_revision=2)
    if drift == "revision":
        with pytest.raises(DraftError):
            formal.editor.apply(CID, invoke_request(), expected_revision=1)
    elif drift in {"mirror", "dsl"}:
        with pytest.raises(ValueError, match="输入已变化"):
            formal.editor.save(CID, expected_revision=2)
    assert formal.store.load(CID) == applied

@pytest.mark.parametrize("formal", [True], indirect=True)
def test_formal_leader_invoke_uses_the_leader_native_columns(formal):
    base_row = native_row("leader_ability", "fixture_leader", invoke=(SHARED_STRING, PROGRAM))
    row = native_row("leader_ability", CODE, awake="1", invoke=(PRIVATE_STRING, PROGRAM))
    request = {"operations": [attach("leader_ability", CID, 0, row)],
               "text": {**leader_text(), "custom_ability_string": {
                   PRIVATE_STRING: {"old": None, "new": "Leader strike"}}}}
    draft = formal.editor.apply(CID, request, expected_revision=1)["changeset"]
    compiled = formal.compile(draft)
    actual = cells(codec.parse_node(compiled["client"][LEADER])[CID])
    assert actual[1:3] == ["1", "1"]
    assert actual[68:70] == [PRIVATE_STRING, PROGRAM]
    assert rows(compiled["client"][LEADER])[OLD] == leaf([base_row])


def test_formal_explicit_shared_rows_are_read_only(formal):
    request = {"operations": [attach("ability", OLD + "1", 1, shared_ok=True)]}
    draft = formal.editor.apply(CID, request, expected_revision=1)["changeset"]
    request = {"operations": [{"op": "set_cells", "table": "ability", "key": OLD + "1",
                               "row": 0, "row_count": 1, "column_space": "native",
                               "cells": [{"column": 3, "old": "0", "new": "1"}]}]}
    with pytest.raises(DraftError, match="only draft-owned rows"):
        formal.editor.apply(CID, request, expected_revision=draft["revision"])
    assert formal.store.load(CID) == draft


def test_formal_accepts_server_assets_directory(formal):
    assets = formal.server / "assets"
    editor = CharacterAbilityEditor(formal.source, formal.store, formal.candidate,
                                    server_dir=assets, rank_text=True)
    draft = editor.apply(CID, invoke_request(), expected_revision=1)["changeset"]
    result = compile_character_abilities(formal.source, formal.candidate(draft), formal.store, draft,
                                         server_dir=assets, rank_text=True)
    assert result == formal.compile(draft)
