"""C05 new-character skill compilation with synthetic native assets."""
import copy
from types import SimpleNamespace
import zlib

import pytest
import wf_dsl
import wf_quest_lib as codec

from test_studio_skill_template_core import attack, cmd, fixture, root, stored
from test_studio_skill_template_effects import fixture as effect_fixture
from test_studio_character_values import template_row
from wf.balance.rows import join_leaf, split_leaf
from wf.studio import character_create
from wf.studio.clone_tables import insert, rows
from wf.studio.drafts import DraftError, DraftStore
from wf.studio.skill_template_inputs import ACTION, CHARACTER


IDENTITY = {"id": "199000", "code": "new_actor", "rarity": 5, "element": 1}
PROGRAM = "battle/action/skill/action/rare5/new_actor$new_actor_"
SUFFIX = ".action.dsl.amf3.deflate"
EFFECT = "battle/effect/skill_unique/donor/shine"
LINK = "battle/action/skill/shared$helper"


def skill_row(program=""):
    return ["新技能", '说明, 第一行\n第二行', "icon", "true", "100", "100", "0",
            program, "0", *([""] * 7), "(None)", *([""] * 7)]


class SkillSource:
    version = "1.4.999"

    def __init__(self):
        donor = "battle/action/skill/action/rare5/donor$donor_"
        self.skills = {"donor": {level: join_leaf("", [skill_row(donor + level)])
                                 for level in ("1", "2")}}
        official_char = ["donor", "1", "5", "1", "", "", "1", "", "donor"]
        self.assets = {("common", ACTION): codec.build_node(self.skills),
                       ("common", CHARACTER): codec.build_node({"151000": join_leaf("", [official_char])}),
                       **effect_fixture(EFFECT.rpartition("/")[0], "shine")}
        self.assets.update({("common", donor + level + SUFFIX): stored(fixture())
                            for level in ("1", "2")})
        self.assets["common", LINK + SUFFIX] = stored(root(attack()))
        self.official = dict(self.assets)

    def read_root(self, root, logical):
        return self.assets.get((root, logical))

    def read_official_root(self, root, logical):
        return self.official.get((root, logical))

    def raw(self, logical, official=False):
        return (self.official if official else self.assets).get(("common", logical))

    def table(self, table, official=False):
        if table in ("skill", ACTION):
            blob = codec.parse_node(self.raw(ACTION, official))
            return {key: {level: split_leaf(leaf, ACTION) for level, leaf in tiers.items()}
                    for key, tiers in blob.items()}
        if table in ("character", CHARACTER):
            blob = codec.parse_node(self.raw(CHARACTER, official))
            return {key: split_leaf(leaf, CHARACTER) for key, leaf in blob.items()}
        return {}


@pytest.fixture
def ops(tmp_path):
    return SimpleNamespace(source=SkillSource(), store=DraftStore(tmp_path / "drafts"))


@pytest.fixture
def tiers():
    first, second = fixture(), root(attack(12))
    second[11][1][0][1][6][0]["alv_min"] = 15
    second[11][1][0][1][6][0]["alv_max"] = 16
    second[11][1].append(cmd("CreateTargetAttack", -17, 2, 0, ["Specify", 30], LINK))
    return {"1": {"row": skill_row(), "tree": first}, "2": {"row": skill_row(), "tree": second}}


def compile_skill(ops, tiers=None, **kwargs):
    from wf.studio import character_skill
    return character_skill.compile_character_skill(
        ops, identity=IDENTITY, required_levels=("1", "2"), tiers=tiers, **kwargs)


def test_two_independent_tiers_round_trip_and_attach_to_c02(ops, tiers):
    from wf.studio.character_values import build_character_row

    before = copy.deepcopy(tiers)
    result = compile_skill(ops, tiers)
    assert tiers == before
    assert result["references"] == {"action_skill": "new_actor"}
    assert result["assetPaths"] == [PROGRAM + level + SUFFIX for level in ("1", "2")]
    assert not ops.store.root.exists()
    base = ops.source.raw(ACTION)
    combined = insert(base, result["additions"][ACTION], ACTION)
    assert rows(base)["donor"] == rows(combined)["donor"]
    new = codec.parse_node(combined)["new_actor"]
    for level, tier in before.items():
        row, = split_leaf(new[level], ACTION)
        assert row[:7] == tier["row"][:7]
        assert row[7] == PROGRAM + level
        raw = result["members"]["common", row[7] + SUFFIX]
        assert wf_dsl.parse_dsl(zlib.decompress(raw, -15))["tree"] == tier["tree"]
    assert result["levels"][1]["damageNodes"][0]["coefficient"] == [
        {"min": 12, "max": 13, "alv_min": 15, "alv_max": 16}]
    assert result["levels"][1]["actionPaths"] == [LINK + SUFFIX]
    char = build_character_row(template_row(5, 1), identity={**IDENTITY, "races": ["Human"], "type": 0,
                               "gender": "Unknown", "stance": "Supporter"},
                               resources={}, references=result["references"])
    assert char[8] == "new_actor"


@pytest.mark.parametrize("problem,location", [
    ("wrapper", r"/tiers/2/tree.*ActionDsl"),
    ("missing", r"/tiers/2.*缺少"),
    ("signature", r"/tiers/2/tree.*Block\[1\].*CreateTargetAttack"),
    ("coefficient", r"/tiers/2/tree.*/11/1/0/1/6/0.*SLvValue"),
    ("ref", r"/tiers/2/tree/11/1/1/1/5.*helper"),
    ("malformed-ref", r"/tiers/2/tree/11/1/1/1/5.*路径"),
    ("effect", r"/tiers/1/tree/11/1/0/1/2/1.*shine"),
    ("foreign-program", r"/tiers/2/row/7.*私有"),
])
def test_rejects_invalid_tier_with_location(ops, tiers, problem, location):
    if problem == "wrapper":
        tiers["2"]["tree"] = {"tree": tiers["2"]["tree"]}
    elif problem == "missing":
        del tiers["2"]
    elif problem == "signature":
        tiers["2"]["tree"][11][1][1][1][5] = False
    elif problem == "coefficient":
        tiers["2"]["tree"][11][1][0][1][6] = [12]
    elif problem == "ref":
        del ops.source.assets["common", LINK + SUFFIX]
    elif problem == "malformed-ref":
        tiers["2"]["tree"][11][1][1][1][5] = "battle/action/../helper"
    elif problem == "effect":
        del ops.source.assets["common", EFFECT + ".timeline.amf3.deflate"]
    else:
        tiers["2"]["row"][7] = LINK
    with pytest.raises(DraftError, match=location):
        compile_skill(ops, tiers)
    assert not ops.store.root.exists()


def test_uses_c01_to_check_and_register_private_programs(ops, tiers):
    result = compile_skill(ops, tiers)
    request = {"characterId": IDENTITY["id"], "code": IDENTITY["code"], "assetPaths": result["assetPaths"]}
    saved = character_create.save(ops, request)
    with pytest.raises(DraftError, match="目标草稿目录已存在"):
        compile_skill(ops, tiers)
    again = compile_skill(ops, tiers, expected_revision=saved["revision"])
    assert again == result


def test_rejects_conflicting_path_from_another_draft(ops, tiers):
    character_create.save(ops, {"characterId": "199001", "code": "other_actor",
                                "assetPaths": [PROGRAM + "2" + SUFFIX]})
    with pytest.raises(DraftError, match=r"/tiers/2/row/7.*已占用"):
        compile_skill(ops, tiers)


def test_template_fallback_produces_private_key_programs_and_effects(ops):
    result = compile_skill(ops, template={"source": {"key": "donor"}, "scale": 2})
    assert result["references"] == {"action_skill": "new_actor"}
    raw = result["members"]["common", PROGRAM + "2" + SUFFIX]
    tree = wf_dsl.parse_dsl(zlib.decompress(raw, -15))["tree"]
    path = tree[11][1][0][1][2][1]
    assert path.startswith("battle/effect/skill_unique/new_actor/")
    assert path + ".timeline.amf3.deflate" in result["assetPaths"]
    assert tree[11][1][-1][1][6] == [{"min": 10, "max": 12}]


def test_resolves_context_effect_without_modifying_authored_tree(ops, tiers):
    base = "battle/effect/generic/spark"
    directory = base + "/spark_blue"
    ops.source.assets.update(effect_fixture(directory, "spark_blue", frame=True))
    effect = ["ResolveByElement", base, 255]
    tiers["1"]["tree"][11][1][0][1][2] = effect
    result = compile_skill(ops, tiers)
    raw = result["members"]["common", PROGRAM + "1" + SUFFIX]
    assert wf_dsl.parse_dsl(zlib.decompress(raw, -15))["tree"][11][1][0][1][2] == effect
    assert result["levels"][0]["effectPaths"] == [directory + "/spark_blue"]
    assert "current:common:" + directory + "/spark_blue.frame.amf3.deflate" in result["inputs"]


def test_missing_effect_in_referenced_action_reports_call_site(ops, tiers):
    nested = fixture()
    missing = "battle/effect/generic/missing/missing"
    nested[11][1][0][1][2][1] = missing
    ops.source.assets["common", LINK + SUFFIX] = stored(nested)
    with pytest.raises(DraftError, match=r"/tiers/2/tree/11/1/1/1/5.*helper.*/11/1/0/1/2/1.*missing"):
        compile_skill(ops, tiers)


def test_missing_template_effect_reports_donor_tier_and_node(ops):
    del ops.source.official["common", EFFECT + ".timeline.amf3.deflate"]
    with pytest.raises(DraftError, match=r"/tiers/1/tree/11/1/0/1/2/1.*shine"):
        compile_skill(ops, template={"source": {"key": "donor"}})
