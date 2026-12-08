from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile
import json

import pytest

from wf.deliver.changeset import member_name, sha256
from wf.studio import devrun_export
from wf.studio.devrun import CompiledDevDraft, DevRunConfig
from wf.studio.devrun_routes import DevRunRoutes
from wf.studio.drafts import DraftError
from wf.view.safety import local_output


ABILITY = "master/ability/ability.orderedmap"
ART = "character/clarisse/ui/full_shot_1440_1920_1.png"
QUEST = "master/quest/boss_battle_quest.orderedmap"
TERRAIN = "battle/terrain/studio/stage.amf3.deflate"
TARGET = "assets/ability.json"


def put(root, name, raw):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


@pytest.fixture
def release_input(tmp_path, monkeypatch):
    root = tmp_path / "exports"
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", root)
    monkeypatch.setattr(devrun_export, "local_output", lambda value: local_output(value, tmp_path))
    tree = tmp_path / "tree"
    store = tmp_path / "store"
    tail = "Assets/StreamingAssets"
    (tree / tail).mkdir(parents=True)
    ability_key = member_name("common", ABILITY)
    put(store, ability_key, b"store")
    put(store, member_name("common", QUEST), b"old quest")
    with ZipFile(tree / tail / "bundle.zip", "w") as bundle:
        bundle.writestr(ability_key.replace("/upload/", "/bundle/"), b"new ability")
        bundle.writestr(ability_key.replace("/upload/", "/android_bundle/"), b"android")
    with ZipFile(tree / tail / "wf-fullflow-supplement.zip", "w") as supplement:
        supplement.writestr("logical/" + ABILITY, b"supplement")
    config = DevRunConfig(unity_tree=tree, store_dir=store)
    before = b'{"ability":{"one":1,"remove":3}}'
    put(tmp_path / "mirror", TARGET, before)
    draft = CompiledDevDraft("character", "111003", "character-111003", 3,
                            {ABILITY: b"new ability", ART: b"portrait", QUEST: b"quest", TERRAIN: b"map"},
                            {TARGET: b'{"ability":{"one":2,"new":4}}'}, {TARGET: sha256(before)})
    app = SimpleNamespace(server_dir=tmp_path / "mirror",
                          devrun_compilers={"character": lambda *_: draft})
    return root, app, config, draft


def test_export_classification_overlay_tsv_and_server_diff(release_input):
    root, app, config, draft = release_input
    routes = DevRunRoutes(app, service=SimpleNamespace(config=lambda: config))
    response = routes.export({}, {"kind": "character", "id": "111003", "revision": 3})
    assert response.status == 200
    result = json.loads(response.body)
    assert result["counts"] == {"overlay": 1, "full": 3, "server": 1}
    output = Path(result["output"])
    assert output.parent == root
    assert json.loads((output / "export.json").read_text("utf-8")) == result
    entries = {item["logicalPath"]: (item["destination"], item["flags"]) for item in result["files"]}
    assert entries == {ABILITY: ("overlay", ["battle"]), ART: ("full", []),
                       QUEST: ("full", ["certificate", "battle"]), TERRAIN: ("full", ["battle"]),
                       TARGET: ("server", ["battle"])}

    rows = [line.split("\t") for line in (output / "entries/entries.tsv").read_text("utf-8").splitlines()
            if not line.startswith("#")]
    bases = ",".join(sorted(sha256(raw) for raw in (b"store", b"android", b"supplement")))
    assert rows == [["character-111003-1", "1", ABILITY, bases, sha256(b"new ability"),
                     member_name("common", ABILITY), ABILITY]]
    assert (output / "entries" / ABILITY).read_bytes() == draft.members[ABILITY]
    assert (output / "full" / ART).read_bytes() == draft.members[ART]
    assert (output / "full" / QUEST).read_bytes() == draft.members[QUEST]
    assert (output / "server" / TARGET).read_bytes() == draft.servers[TARGET]
    diff = json.loads((output / "server-diff.json").read_text("utf-8"))["files"]
    assert diff == [{"target": TARGET, "source": f"server/{TARGET}", "before_sha256": draft.server_before[TARGET],
                     "sha256": sha256(draft.servers[TARGET]), "added": ["/ability/new"],
                     "replaced": ["/ability/one"], "removed": ["/ability/remove"]}]
    report = (output / "EXPORT.md").read_text("utf-8")
    assert "需更新联机证书清单" in report and "PC 与安卓需同版同发" in report


def test_export_refuses_stale_revision_and_never_publishes_partial_output(release_input):
    root, app, config, draft = release_input
    with pytest.raises(DraftError, match="草稿已更新"):
        devrun_export.export_draft(app, config, "character", "111003", revision=2)
    put(app.server_dir, TARGET, b"{}")
    with pytest.raises(DraftError, match="镜像已变化"):
        devrun_export.export_draft(app, config, "character", "111003", revision=3)
    draft.server_before[TARGET] = None
    with pytest.raises(DraftError, match="镜像已变化"):
        devrun_export.export_draft(app, config, "character", "111003", revision=3)
    assert not list(root.iterdir())
    with pytest.raises(DraftError, match="无效"):
        devrun_export.open_export_directory("../elsewhere")


@pytest.mark.parametrize(("logical", "flags"), [
    ("master/quest/boss_battle_stage_node.orderedmap", ["certificate", "battle"]),
    ("master/quest/practice/practice_quest.orderedmap", ["battle"]),
    ("master/quest/event/advent_event_quest.orderedmap", ["battle"]),
    ("master/quest/event/hard_multi_event_quest.orderedmap", ["battle"]),
    ("production_en/master/quest/event/advent_event_quest_iosbundled.orderedmap", ["battle"]),
    ("assets/hard_multi_event_quest.json", ["battle"]),
    ("master/ability/leader_ability.orderedmap", ["battle"]),
    ("master/skill/action_skill.orderedmap", ["battle"]),
    ("master/character/character_status.orderedmap", ["battle"]),
    ("master/action/power_flip_action.orderedmap", ["battle"]),
    ("battle/action/mod/skill.action.dsl.amf3.deflate", ["battle"]),
    ("battle/action/mod/skill.action.dsl.json", ["battle"]),
])
def test_release_flags(logical, flags):
    assert devrun_export.file_flags(logical) == flags
