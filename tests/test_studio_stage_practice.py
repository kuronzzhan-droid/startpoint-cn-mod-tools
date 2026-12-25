"""Practice entry compilation through the real draft, encounter and reward adapters."""
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import quote

import pytest
import wf_quest_lib as codec

from test_boss_model import row
from test_studio_stage_draft import CREATE, FIRST, SECOND, app, files, send
from test_studio_stage_encounter import INITIAL, base
from wf.boss import schema as s
from wf.boss.edit_state import digest
from wf.boss.stage_draft import StageInputs, allocation
from wf.boss.stage_practice import compile_stage
from wf.studio.boss import compile_boss
from wf.studio.boss_dispatch import replay_stage
from wf.studio.devrun import DevRunConfig
from wf.studio.devrun_base import open_unity_base
from wf.view.base149 import join
from wf_mod_tool import read_orderedmap_raw_rows_from_bytes

PRACTICE = s.QUEST_TABLES["practice"]
MIRROR = "assets/practice_quest.json"
IDS = allocation(FIRST)
SPEC = {"folderId": "92", "sourceQuestId": "1", "name": "Fixture, practice"}
OLD_QUEST = row(127, {0: 92, 1: 4, 2: "Old dummy", 3: "quest/thumbnail/dummy",
                     4: "(None)", 5: "2000-01-01 00:00:00", 6: "(None)",
                     50: 1, 56: "(None)", 70: 0, 71: "(None)", 72: "(None)",
                     85: 231, 86: "173.5", 87: 116, 88: 70, 107: 100, 108: 7,
                     110: "one", 111: "town_normal_battle", 112: 18000, 119: "(None)",
                     126: "false"})
OLD_MIRROR = b'{ "1": { "name": "Old dummy", "clearRewardId": 1, "rankPointReward": 0 } }\n'


@pytest.fixture
def practice_app(app, base):
    app.source.stage_base.files.update(base.files)
    app.source.stage_base.files.update({
        PRACTICE: codec.build_node({"1": OLD_QUEST}),
        s.PRACTICE_FOLDER: codec.build_node({"92": "Old folder,quest/thumbnail/dummy"}),
    })
    (app.boss.editor.server_dir / MIRROR).write_bytes(OLD_MIRROR)
    return app


def operation(name, spec, revision):
    return {"operation": "stage_" + name, "expectedRevision": revision, "spec": spec}


def start(app, identity=IDS["quest"]):
    created = send(app, "POST", "/drafts", {**CREATE, "questId": identity})
    return "/drafts/" + quote(created["questId"], safe="")


def folder_entries(table, folder):
    # PracticeQuestSelectScene filters by c0 and sorts descending by c1.
    rows = {key: s.parse_rows(text)[0] for key, text in table.items()}
    return sorted((key for key, values in rows.items() if values[0] == folder),
                  key=lambda key: int(rows[key][1]), reverse=True)


def compiled(app, identity=IDS["quest"]):
    editor = app.boss.editor
    draft = editor.store.load("stage:" + identity)
    return compile_boss(app.source, editor.store, draft, server_dir=editor.server_dir)


def resolve_with_node(document, expected, old_name):
    root = os.environ.get("WF_STAGE_REWARD_SERVER")
    if not root:
        pytest.skip("set WF_STAGE_REWARD_SERVER to the read-only integrated resolver")
    payload = {"assets": {MIRROR: document}, "practiceEntries": expected, "oldName": old_name}
    result = subprocess.run(["node", str(Path(__file__).with_name("stage_reward_resolver.cjs")), root],
                            input=json.dumps(payload), text=True, encoding="utf-8",
                            capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_practice_draft_replays_updates_and_keeps_old_leaves(practice_app):
    app = practice_app
    url = start(app)
    send(app, "POST", url, operation("encounter", INITIAL, 1))
    applied = send(app, "POST", url, operation("practice", SPEC, 2))
    check = applied["checks"][-1]
    assert check["category"] == 15 and check["selector"] == "practice:" + IDS["quest"]
    assert check["folderName"] == "Old folder"
    assert check["questId"] == IDS["quest"]
    send(app, "POST", url, operation("rewards", {"kind": "practice"}, 3))
    send(app, "POST", url, operation("encounter", {"level": 90, "recommendedElement": 5}, 4))
    candidate = compiled(app)
    assert candidate == compiled(app)
    assert s.PRACTICE_FOLDER not in candidate["client"]
    table = codec.parse_node(candidate["client"][PRACTICE])
    assert folder_entries(table, "92") == [IDS["quest"], "1"]
    assert table["1"] == OLD_QUEST
    before = read_orderedmap_raw_rows_from_bytes(app.source.stage_base.files[PRACTICE])
    after = read_orderedmap_raw_rows_from_bytes(candidate["client"][PRACTICE])
    assert before.rows[0] == after.rows[after.keys.index("1")]
    values = s.parse_rows(table[IDS["quest"]])[0]
    assert (values[2], values[50], values[73], values[107], values[110], values[112]) == (
        SPEC["name"], "1", "5", "90", IDS["fieldData"], "18000")
    assert [values[index] for index in (4, 71, 72)] == ["(None)"] * 3
    assert candidate["server_before"][MIRROR] == digest(OLD_MIRROR)
    assert b'{ "name": "Old dummy", "clearRewardId": 1, "rankPointReward": 0 }' in candidate["servers"][MIRROR]
    server = json.loads(candidate["servers"][MIRROR])
    assert server[IDS["quest"]] == {"name": SPEC["name"], "folderId": 92, "element": 5,
                                   "bRankTime": 231000, "aRankTime": 173500, "sRankTime": 116000,
                                   "sPlusRankTime": 70000, "rankPointReward": 0,
                                   "characterExpReward": 0, "manaReward": 0, "poolExpReward": 0}
    assert (app.boss.editor.server_dir / MIRROR).read_bytes() == OLD_MIRROR


def test_separate_drafts_in_same_folder_have_unique_keys_and_order(practice_app):
    entries, merged = {}, {}
    for quest in [IDS["quest"], SECOND]:
        url = start(practice_app, quest)
        name = "Practice " + quest
        send(practice_app, "POST", url, operation("encounter", INITIAL, 1))
        send(practice_app, "POST", url, operation("practice", {**SPEC, "name": name}, 2))
        candidate = compiled(practice_app, quest)
        merged.update(codec.parse_node(candidate["client"][PRACTICE]))
        entries.update(json.loads(candidate["servers"][MIRROR]))
        assert entries[quest]["name"] == name and entries[quest]["folderId"] == 92
    assert folder_entries(merged, "92") == [SECOND, IDS["quest"], "1"]
    assert len({s.parse_rows(text)[0][1] for text in merged.values()}) == 3
    assert set(entries) == set(merged)


@pytest.mark.parametrize(("spec", "has_encounter", "code", "logical", "path"), [
    ({**SPEC, "folderId": "999"}, True, "folder", s.PRACTICE_FOLDER, ["999"]),
    ({**SPEC, "questId": "1"}, True, "identity", PRACTICE, [IDS["quest"]]),
    (SPEC, False, "eligibility", PRACTICE, [IDS["quest"]]),
    ({**SPEC, "sourceQuestId": "999"}, True, "eligibility", PRACTICE, ["999"]),
])
def test_practice_rejection_keeps_saved_draft(practice_app, spec, has_encounter, code, logical, path):
    app = practice_app
    url = start(app)
    if has_encounter:
        send(app, "POST", url, operation("encounter", INITIAL, 1))
    request = operation("practice", spec, 2 if has_encounter else 1)
    before = files(app.boss.store.root)
    diagnostic = send(app, "POST", url, request, {"preview": ["true"]}, status=400)["checks"][-1]
    assert diagnostic["blocking"] and diagnostic["code"] == code
    assert diagnostic["logical"] == logical and diagnostic["path"] == path
    send(app, "POST", url, request, status=400)
    assert files(app.boss.store.root) == before


@pytest.mark.parametrize(("column", "invalid"), [(5, ""), (6, "1999-01-01 00:00:00"),
                                                (50, "0"), (111, ""), (112, "garbage")])
def test_ineligible_native_template_returns_no_diffs(practice_app, column, invalid):
    editor = practice_app.boss.editor
    source = practice_app.source.stage_base
    values = s.parse_rows(OLD_QUEST)[0]
    values[column] = invalid
    source.files[PRACTICE] = codec.build_node({"1": join(values)})
    state, _, checks, ids = replay_stage(source, "new", [
        {**CREATE, "questId": IDS["quest"]}, operation("encounter", INITIAL, 1),
    ], server_dir=editor.server_dir, reserved={"quests": [], "rewards": []})
    delta = compile_stage(StageInputs(state.raw, state.readonly_table, state.server, tuple(checks)), ids, SPEC)
    assert delta.checks[0]["blocking"] and delta.checks[0]["code"] == "eligibility"
    assert delta.tables == delta.servers == delta.resources == ()


def test_effective_unity_directory_and_real_category_15():
    unity_tree = os.environ.get("WF_STAGE_PRACTICE_UNITY_TREE")
    server = os.environ.get("WF_STAGE_REWARD_SERVER")
    if not unity_tree or not server:
        pytest.skip("configure the read-only Unity tree and integrated resolver")
    config = DevRunConfig(unity_tree=Path(unity_tree))
    requests = [{**CREATE, "questId": IDS["quest"]},
                operation("encounter", {"sourceFieldData": "main_1_8_2", "level": 20,
                                        "recommendedElement": 2}, 1),
                operation("practice", SPEC, 2)]
    with open_unity_base(config, version="fixture-lock") as base:
        original = base.tables.read(PRACTICE).rows
        assert IDS["quest"] not in original and "1" in folder_entries(original, "92")
        state, _, checks, _ = replay_stage(base, "new", requests, server_dir=server,
                                           reserved={"quests": [], "rewards": []})
        actual = state.readonly_table(PRACTICE)
        assert folder_entries(actual, "92") == [IDS["quest"], *folder_entries(original, "92")]
        assert {key: actual[key] for key in original} == original
        assert checks[-1]["folderName"] == s.parse_rows(base.tables.read(s.PRACTICE_FOLDER).rows["92"])[0][0]
        mirror = state.server(MIRROR)
        old = json.loads((Path(server) / MIRROR).read_text(encoding="utf-8"))
        assert IDS["quest"] not in old
        assert {key: mirror[key] for key in old} == old
        resolve_with_node(mirror, {IDS["quest"]: {"name": SPEC["name"], "folderId": 92, "element": 2}},
                          old["1"]["name"])
