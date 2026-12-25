"""K01 contracts for Unity authority, baseline drift, and source evidence."""
import json
import re
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from wf_describe import layout
from wf.boss.weapon_rules import check_ability_rows
from wf.deliver.changeset import member_name, sha256
from wf.studio import pf_catalog
from wf.studio.capability_artifacts import UnityKindSource
from wf.studio.devrun import CompiledDevDraft, DevRunConfig, DevRunConfigError
from wf.studio.devrun_base import OVERLAY, open_unity_base, snapshot_digest
from wf.studio.devrun_candidate import bind_candidate
from wf.studio.devrun_export import _client_entries
from wf.studio.deliver_media import encode_tree
from wf.studio.drafts import DraftError, DraftStore
from wf.studio.pf_actions import clone, detail
from wf.studio.pf_catalog import DSL_SUFFIX, PF_TABLE, open_pf_catalog
from wf.studio.pf_compile import compile_pf
from wf.studio.pf_routes import PFActionsRoutes
from wf.view.base149 import join
from wf_quest_lib import build_node, parse_node
from test_studio_devrun_export import put
from test_studio_pf_catalog import Source, action, paths, source, table


TERRAIN = "battle/terrain/fixture/field.amf3.deflate"
QUEST = "master/quest/practice/practice_quest.orderedmap"
BUILTIN = PF_TABLE.replace(".orderedmap", "_iosbundled.orderedmap")
PARSER = ("Assets/Spike/FullFlow/UiAssemblies/WfFullFlowCore/Generated/pinball/"
          "master/generated/AbilitySoulValues.cs")


def bundle_key(logical, layer="bundle"):
    return member_name("common", logical).replace("/upload/", f"/{layer}/")


def write_archive(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        for key, raw in entries.items():
            archive.writestr(key, raw)


def write_overlay(tree, logical, preimages, replacement):
    digest = sha256(replacement)
    fields = ["fixture", "1", logical, ",".join(map(sha256, preimages)), digest, "-", logical]
    index = "#wf-client-data-overlay-v1\n" + "\t".join(fields) + "\n"
    write_archive(tree / OVERLAY, {"index.tsv": index, "data/" + digest: replacement})


@pytest.fixture
def unity(tmp_path):
    return DevRunConfig(unity_tree=tmp_path / "unity", store_dir=tmp_path / "store")


def test_p3_effective_bytes_and_p5_raw_hashes(unity, tmp_path):
    tree, store = unity.unity_tree, unity.store_dir
    streaming = tree / "Assets/StreamingAssets"
    cdn, prior, replacement = b"mod store", b"bundle", b"effective"
    key = member_name("common", TERRAIN)
    put(store, key, cdn)
    write_archive(streaming / "bundle.zip", {bundle_key(TERRAIN): prior})
    write_archive(streaming / "wf-fullflow-supplement.zip", {"logical/" + TERRAIN: b"supplement"})
    write_overlay(tree, TERRAIN, (cdn, b"new preimage"), replacement)

    with open_unity_base(unity, require_export_layers=True) as base:
        candidates = base.matches(TERRAIN)
        assert [(m.layer, m.sha256) for m in candidates] == [
            ("store", sha256(cdn)), ("bundle", sha256(prior)), ("supplement", sha256(b"supplement"))]
        effective = base.resolve(TERRAIN)
        assert effective.raw == replacement
        assert effective.match.layer == "overlay:fixture@1|store"
        assert effective.match.sha256 == sha256(replacement)
        draft = CompiledDevDraft("boss", "fixture", "boss-fixture", 1, {TERRAIN: b"new"}, {}, {})
        export_dir = tmp_path / "export"
        files = _client_entries(bind_candidate(draft, base), export_dir)
        assert files[0]["base"][0]["sha256"] == sha256(cdn)
        tsv = (export_dir / "entries/entries.tsv").read_text(encoding="utf-8")
        assert sha256(cdn) in tsv and sha256(replacement) not in tsv
        expected = base.snapshot([TERRAIN, "missing.asset"])
        assert expected["missing.asset"] is None
        assert snapshot_digest(expected) == snapshot_digest(dict(reversed(list(expected.items()))))

    # A different accepted preimage still changes the signed candidate basis.
    put(store, key, b"new preimage")
    with open_unity_base(unity) as base:
        assert base.read(TERRAIN) == replacement
        with pytest.raises(DraftError, match=f"基底已变化：{TERRAIN}.*原 .*现 "):
            base.require_snapshot(expected)

    put(store, key, b"unaccepted preimage")
    with open_unity_base(unity) as base:
        assert base.read(TERRAIN) == b"unaccepted preimage"


def test_p3_platform_bundle_priority_and_supplement(unity):
    terrain = encode_tree({"layers": [{"type": "objectgroup", "objects": []}]})
    image = "character/fixture/ui/illustration.png"
    special = "character/fixture/ui/other.png"
    streaming = unity.unity_tree / "Assets/StreamingAssets"
    (unity.store_dir / "production").mkdir(parents=True)
    entries = {}
    for logical in [image, special]:
        entries[bundle_key(logical)] = b"cn common"
        entries[bundle_key(logical, "medium_bundle")] = b"primary medium"
    write_archive(streaming / "bundle.zip", entries)
    special_hash = bundle_key(special).split("/bundle/")[1]
    write_archive(streaming / "wf-fullflow-supplement.zip", {
        "compat/cn-bundle-override-hashes.txt": f"# comment\n {special_hash}\n",
        "logical/" + TERRAIN: terrain,
        "compat/fixture.txt": b"compat",
    })
    put(unity.store_dir, member_name("common", "compat/fixture.txt"), b"ignored store")
    with open_unity_base(unity) as base:
        assert base.read(image) == b"primary medium"
        assert base.read(special) == b"cn common"
        assert base.read("compat/fixture.txt") == b"compat"
        assert base.resolve(TERRAIN).match.sha256 == sha256(terrain)
        assert base.read(TERRAIN) == terrain
        with pytest.raises(ValueError, match="unsafe"):
            base.read("../outside")


def test_stage_occupancy_preserves_p3_variant_and_corridor_order(unity):
    bundled = QUEST.replace(".orderedmap", "_bundled.orderedmap")
    ios = QUEST.replace(".orderedmap", "_iosbundled.orderedmap")
    streaming = unity.unity_tree / "Assets/StreamingAssets"
    write_archive(streaming / "bundle.zip", {
        bundle_key(bundled): build_node({"both": "bundle", "only_builtin": "yes"}),
        bundle_key(ios): build_node({"both": "ios", "only_ios": "yes"}),
    })
    corridor = {"both": "fallback", "branch": {"old": "ignored", "new": "added"}, "new": "sr005"}
    write_archive(streaming / "sr005-store-v1.zip", {
        member_name("common", QUEST): build_node(corridor),
    })
    put(unity.store_dir, member_name("common", QUEST), build_node({
        "both": "cdn", "branch": {"old": "cdn"},
    }))
    with open_unity_base(unity, version="fixture-v1") as base:
        assert base.version == "fixture-v1"
        raw, origin = base.read_raw(QUEST)
        assert origin.startswith("store:") and parse_node(raw)["both"] == "cdn"
        with pytest.raises(FileNotFoundError, match=TERRAIN):
            base.read_raw(TERRAIN)
        result = base.tables.read(QUEST)
        assert result.rows == {"both": "cdn", "only_builtin": "yes", "only_ios": "yes",
                               "branch": {"old": "cdn", "new": "added"}, "new": "sr005"}
        assert result.occupied("both") == (bundled, ios, QUEST, "sr005:" + QUEST)
        assert result.occupied("absent") == ()
        expected = base.tables.snapshot(QUEST)
        assert expected["sr005:" + QUEST].layer == "sr005"
        base.require_snapshot(expected)
    corridor["new"] = "changed"
    write_archive(streaming / "sr005-store-v1.zip", {member_name("common", QUEST): build_node(corridor)})
    with open_unity_base(unity) as base:
        with pytest.raises(DraftError, match=f"基底已变化：sr005:{QUEST}"):
            base.require_snapshot(expected)


def pf_config(unity, monkeypatch, *, with_conflict=False):
    streaming = unity.unity_tree / "Assets/StreamingAssets"
    rows = {"knight": paths("knight")}
    if with_conflict:
        rows["colliding"] = paths("knight")
    entries = {bundle_key(BUILTIN, "android_bundle"): table(rows)}
    for level, logical in enumerate(paths("knight"), 1):
        if level == 2:
            entries[bundle_key(logical + ".action.dsl.json")] = json.dumps(action(2))
        else:
            entries[bundle_key(logical + DSL_SUFFIX)] = encode_tree(action(level))
    write_archive(streaming / "bundle.zip", entries)
    put(unity.store_dir, member_name("common", PF_TABLE), table({
        "colliding" if with_conflict else "preserve": paths("knight"),
    }))
    monkeypatch.setattr(pf_catalog, "load_devrun_config", lambda: unity)

    def reject_air(*args, **kwargs):
        pytest.fail("Unity PF lookup touched legacy APK configuration")

    monkeypatch.setattr(pf_catalog, "resolve_apks", reject_air)


def test_unity_native_pf_and_collision_are_visible_through_routes(unity, monkeypatch, tmp_path):
    pf_config(unity, monkeypatch, with_conflict=True)
    ops = SimpleNamespace(store=DraftStore(tmp_path / "drafts"))
    routes = PFActionsRoutes(SimpleNamespace(source=Source(), ops=ops))
    listing = json.loads(routes.listing({}).body)
    items = {item["key"]: item for item in listing["items"]}
    knight, conflict = items["knight"], items["colliding"]
    assert listing["bundledAvailable"] and listing["warnings"] == []
    assert knight["selectable"] and knight["source"] == "unity-bundled"
    assert [level["level"] for level in knight["levels"]] == [1, 2, 3]
    with open_pf_catalog(Source()) as catalog:
        assert catalog.resolve("knight")["trees"] == [action(level) for level in (1, 2, 3)]
    assert not conflict["selectable"] and "同时存在" in conflict["error"]
    checked = json.loads(routes.check({"key": ["colliding"]}).body)
    assert checked["status"] == "occupied"
    assert {owner["source"] for owner in checked["owners"]} == {"unity-cdn", "unity-bundled"}


def test_unity_pf_clone_keeps_effective_cdn_rows_and_guards_dsl_replay(unity, monkeypatch, tmp_path):
    pf_config(unity, monkeypatch)
    cid = "199997"
    store = DraftStore(tmp_path / "drafts")
    ops = SimpleNamespace(source=Source(), store=store, character=lambda _: {"code": "fixture"})
    spec = {"source": "knight", "key": "cloned", "element": "火", "scale": 2}
    saved = clone(ops, cid, spec)
    assert saved["sourceKind"] == "unity-bundled"
    draft = store.load(cid)
    members, _, _ = compile_pf(ops.source, store, draft)
    assert set(parse_node(members["common", PF_TABLE])) == {"preserve", "cloned"}
    program = paths("knight")[0] + DSL_SUFFIX
    put(unity.store_dir, member_name("common", program), encode_tree(action(5)))
    with pytest.raises(DraftError, match=f"输入已变化.*{re.escape(program)}"):
        compile_pf(ops.source, store, draft)


def test_directory_declaration_keeps_pf_diagnostics_pending(unity, monkeypatch):
    unity.unity_tree.mkdir()
    unity = DevRunConfig(unity_tree=unity.unity_tree)
    monkeypatch.setattr(pf_catalog, "load_devrun_config", lambda: unity)
    with open_pf_catalog(source()) as catalog:
        assert not catalog.bundled_available
        assert "待验证" in catalog.warnings[0]
        with pytest.raises(DraftError, match="待验证"):
            catalog.require_usable()
    assert detail(source(), "special")["selectable"]
    with pytest.raises(DevRunConfigError, match="待验证"):
        with open_unity_base(unity, require_export_layers=True):
            pytest.fail("bare directory cannot supply export preimages")


def test_weapon_kind_looks_at_the_exact_unity_parser_and_preserves_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("WF_DEVRUN_UNITY_TREE", str(tmp_path))
    row = [""] * layout("ability_soul")["ncols"]
    for column in (2, 3, 10, 17, 24, 43, 45):
        row[column] = "0"
    row[0], row[36], row[44], row[48], row[49] = "fixture", "(None)", "32", "1000", "1000"
    with pytest.raises(ValueError, match="待验证.*ability_soul/0/instant_content=32"):
        check_ability_rows("ability_soul", join(row))
    parser = b'''public class AbilitySoulValues {
public AbilitySoulValues(AS3Array @param1) {
Use(AS3.Object("instant_content", global::Pinball.Master.Generated.AbilitySoulValues.@parseAt44(@param1)));
}
public static Tables.InstantAbilityContentMasterValue @parseAt44(AS3Array @param1) {
AS3.Eval((@kind = AS3.ToStringValue(AS3.ArrayGet(@param1, AS3.ToInt(44d)))));
if (AS3.Truthy((@kind == "32"))) {
return Tables.InstantAbilityContentMasterValue.@Attack(AS3.Object("target", @param1));
}
/*
if (AS3.Truthy((@kind == "34"))) {
return Tables.InstantAbilityContentMasterValue.@Attack(AS3.Object("target", @param1));
}
*/
return null;
}
public static Tables.InstantAbilityContentMasterValue @parseAt47(AS3Array @param1) {
if (AS3.Truthy((@kind == "34"))) {
return Tables.InstantAbilityContentMasterValue.@Attack(AS3.Object("target", @param1));
}
return null;
}
}'''
    put(tmp_path, PARSER, parser)
    evidence = UnityKindSource(tmp_path)
    supported = evidence.check("ability_soul", "instant_content", 32)
    assert (supported.state, supported.method, supported.sha256, supported.runtime) == (
        "源码已验证", "parseAt44", sha256(parser), "未执行")
    check_ability_rows("ability_soul", join(row))
    check_ability_rows("ability_soul", join(row), client_profile=False)
    row[44] = "34"
    with pytest.raises(ValueError, match="待验证.*ability_soul/0/instant_content=34"):
        check_ability_rows("ability_soul", join(row))
    assert evidence.check("ability_soul", "during_content", 32).state == "待验证"
    with pytest.raises(ValueError, match="must have"):
        check_ability_rows("ability_soul", "fixture,0")
