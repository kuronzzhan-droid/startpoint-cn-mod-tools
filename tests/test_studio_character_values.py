from pathlib import Path
from types import SimpleNamespace
from zlib import compress

import pytest

import wf_mod_tool as core
from wf.studio import character_values as values
from wf.studio.characters import character_levels
from wf.studio.clone_tables import insert, leaf, rows
from wf.studio.drafts import DraftError
from wf.studio.source import StudioSource


def ordered(leaves):
    return core.build_orderedmap_raw_rows(
        core.OrderedMap("fixture", list(leaves), list(leaves.values()), Path("."))
    )


def level_tables(*, low_missing=None, high_max=120, high_steps=8, xp_edits=None):
    cap = ordered({"3": leaf([["60", "8", "5", "0.8", "0.8"]]),
                   "5": leaf([["80", str(high_steps), "5", "3", "3"]])})
    xp = {}
    for rarity, max_level in ((3, 100), (5, high_max)):
        entries = {str(level): leaf([[str(level**2 - 1)]])
                   for level in range(1, max_level + 1) if (rarity, level) != (3, low_missing)}
        for (target, level), row in (xp_edits or {}).items():
            if target == rarity:
                entries[str(level)] = leaf([row])
        xp[str(rarity)] = ordered(entries)
    return {"level_cap": cap, "character_level": ordered(xp)}


def template_row(rarity, element):
    return [
        "fixture_original", "1", str(rarity), str(element), "Human", "", "1", "Male",
        "fixture_original", "3", "", "", "", "", "fixture_switch", "false", "false",
        "123", "参考队长", "1231", "1232", "1233", "1234", "1235", "1236", "0",
        "Tank", "123", "fixture_old_pedestal", "1", "false", "true", "0", "1", "", "",
        "6,6,6,6,6,6",
    ]


@pytest.fixture(params=[(3, 0, False, 60, 100), (5, 1, True, 80, 120)],
                ids=["fire-3star", "water-5star"])
def character(request):
    rarity, element, extended, base, maximum = request.param
    rules = values.load_level_rules(rarity, **level_tables(), extended_over_limit=extended)
    samples = [(1, 20, 10), (80, 1000, 510), (100, 1220, 570)]
    donor = [(10, 110, 39), (1, 10, 20), (80, 510, 120), (100, 600, 150)]
    if extended:
        samples.append((120, 1460, 650))
        donor.append((120, 690, 170))
    identity = {"id": str(190010 + rarity), "code": f"fixture_new_{rarity}", "rarity": rarity,
                "element": element, "races": ["Human", "Aquatic"], "type": 2, "gender": "Female",
                "stance": "Supporter"}
    return SimpleNamespace(
        template=template_row(rarity, element), rules=rules, samples=samples, donor=donor,
        base=base, maximum=maximum, identity=identity,
        resources={"pedestal_image": "fixture_selected_pedestal"},
        references={"action_skill": "fixture_new_skill", "leader_ability": 810,
                    "leader_name": "样例队长", "abilities": [811, None, None, 814, None, 816]},
    )


def generate(character, *, samples=None, reference_levels=None, reference_row=None):
    return values.generate_growth(
        character.rules, character.samples if samples is None else samples,
        reference_row=character.template if reference_row is None else reference_row,
        reference_levels=character.donor if reference_levels is None else reference_levels,
    )


def compile_values(character, levels, **kwargs):
    return values.build_character_values(
        character.template, identity=character.identity, resources=character.resources,
        references=character.references, rules=character.rules, levels=levels, **kwargs,
    )


def test_native_rows_round_trip_through_studio_with_old_leaves_unchanged(character):
    cid = character.identity["id"]
    template = list(character.template)
    level_rows = generate(character)
    additions = compile_values(character, level_rows, overrides=[(42, 722, 80)])
    assert additions == compile_values(character, level_rows, overrides=[(42, 722, 80)])
    assert character.template == template

    old_character = ordered({
        "123": compress(core.write_csv_lines([template]).rstrip("\n").encode(), level=1),
        "124": leaf([template]),
    })
    old_status = ordered({
        "123": ordered({"10": compress(b"110,39", level=1), "1": compress(b"10,20", level=1)}),
        "124": core.encode_status_row([("1", 3, 4)]),
    })
    originals = {values.CHAR: old_character, values.STATUS: old_status}
    assert set(additions) == set(originals)
    candidate = {logical: insert(raw, additions[logical], logical) for logical, raw in originals.items()}
    for logical, raw in originals.items():
        old_leaves, new_leaves = rows(raw), rows(candidate[logical])
        assert list(new_leaves) == ["123", "124", cid]
        assert {key: new_leaves[key] for key in old_leaves} == old_leaves
        with pytest.raises(DraftError, match="已占用"):
            insert(candidate[logical], additions[logical], logical)

    source = StudioSource(SimpleNamespace(read_raw=lambda path: (candidate[path], "fixture")))
    (row,) = source.table("character")[cid]
    assert len(row) == 37
    assert row[:9] == [character.identity["code"], "1", *template[2:4], "Human,Aquatic", "",
                       "2", "Female", "fixture_new_skill"]
    assert row[9:17] == ["(None)", "", "", "", "", "", "", ""]
    assert row[17:25] == ["810", "样例队长", "811", "(None)", "(None)", "814", "(None)", "816"]
    assert row[25:29] == ["0", "Supporter", cid, "fixture_selected_pedestal"]
    assert row[29:] == template[29:]
    assert character_levels(source, "123") == [
        {"level": 1, "hp": 10, "atk": 20}, {"level": 10, "hp": 110, "atk": 39},
    ]
    levels = character_levels(source, cid)
    assert len(levels) == character.maximum
    assert [stat["level"] for stat in levels] == list(range(1, character.maximum + 1))
    assert levels[41] == {"level": 42, "hp": 722, "atk": 80}
    for level, hp, atk in character.samples:
        assert levels[level - 1] == {"level": level, "hp": hp, "atk": atk}
    assert levels[9] == {"level": 10, "hp": 216, "atk": 105}
    expected_base = (776, 395) if character.base == 60 else (1000, 510)
    assert levels[character.base - 1] == {
        "level": character.base, "hp": expected_base[0], "atk": expected_base[1],
    }


def test_level_and_exp_boundaries_for_trial(character):
    rules = character.rules
    assert (rules.base_level, rules.max_level) == (character.base, character.maximum)
    for level in (1, rules.base_level, rules.base_level + 1, 80, 100, rules.max_level):
        trial = rules.trial_fields(level)
        step = trial["over_limit_step"]
        assert trial["level"] == level
        assert rules.caps[step] >= level
        assert step == 0 or rules.caps[step - 1] < level
        exp = rules.experience_at(level)
        assert exp == level**2 - 1
        assert rules.level_at_experience(exp, step) == level
        if level > 1:
            assert rules.level_at_experience(exp - 1, step) == level - 1
    assert rules.level_at_experience(rules.experience_at(rules.max_level), 0) == rules.base_level
    with pytest.raises(DraftError, match="level"):
        rules.trial_fields(rules.max_level + 1)
    with pytest.raises(DraftError, match="over_limit_step"):
        rules.level_at_experience(0, len(rules.caps))


@pytest.mark.parametrize(("entries", "message"), [
    (lambda cap: [(2, 1, 1)], "缺少等级"),
    (lambda cap: [(1, 1, 1), ("1", 2, 2)], "等级重复"),
    (lambda cap: [(1, -1, 1)], "/hp"),
    (lambda cap: [(1, 1, -1)], "/atk"),
    (lambda cap: [(0, 1, 1)], "/level"),
    (lambda cap: [(cap + 1, 1, 1)], "/level"),
    (lambda cap: [(1, values.INT_MAX + 1, 1)], "/hp"),
    (lambda cap: [(1, 1, True)], "/atk"),
    (lambda cap: [(1, 1, 1.5)], "/atk"),
])
def test_growth_rejects_invalid_rows(character, entries, message):
    with pytest.raises(DraftError, match=message):
        compile_values(character, entries(character.maximum))


def test_full_import_and_overrides(character):
    levels = [(level, 12, 23) for level in range(character.maximum, 0, -1)]
    output = compile_values(character, levels, overrides=[(1, 0, values.INT_MAX)])
    status = output[values.STATUS][character.identity["id"]]
    assert core.decode_status_row(status) == [("1", 0, values.INT_MAX)] + [
        (str(level), 12, 23) for level in range(2, character.maximum + 1)
    ]
    with pytest.raises(DraftError, match="overrides/1 等级重复"):
        compile_values(character, levels, overrides=[(1, 0, 1), (1, 2, 3)])


def test_reference_and_samples_must_cover_the_current_rules(character):
    with pytest.raises(DraftError, match="samples 缺少等级"):
        generate(character, samples=character.samples[1:])
    with pytest.raises(DraftError, match="额外采样"):
        generate(character, samples=[*character.samples, (10, 90, 20)])
    with pytest.raises(DraftError, match="同星级"):
        generate(character, reference_row=template_row(4, 0))
    with pytest.raises(DraftError, match="reference 必须覆盖"):
        generate(character, reference_levels=character.donor[:-1])
    with pytest.raises(DraftError, match="两端相同"):
        generate(character, reference_levels=[(1, 10, 20), (character.maximum, 10, 20)])


def test_extension_requires_matching_client_and_server_rules():
    regular = values.load_level_rules(5, **level_tables())
    assert (regular.base_level, regular.max_level, regular.sample_levels) == (80, 100, (1, 80, 100))
    with pytest.raises(DraftError, match="不支持五星超限"):
        values.load_level_rules(3, **level_tables(), extended_over_limit=True)
    with pytest.raises(DraftError, match="不支持五星超限"):
        values.load_level_rules(5, **level_tables(high_steps=4), extended_over_limit=True)
    with pytest.raises(DraftError, match="character_level/5/120"):
        values.load_level_rules(5, **level_tables(high_max=119), extended_over_limit=True)


@pytest.mark.parametrize(("tables", "message"), [
    ({"low_missing": 30}, "/30 缺少"),
    ({"xp_edits": {(3, 1): ["1"]}}, "/1 累计经验"),
    ({"xp_edits": {(3, 2): ["0"]}}, "/2 累计经验"),
    ({"xp_edits": {(3, 3): ["-1"]}}, "/3 必须是"),
    ({"xp_edits": {(3, 4): ["5", "6"]}}, "/4 必须是一列"),
])
def test_invalid_native_experience_is_rejected(tables, message):
    with pytest.raises(DraftError, match=message):
        values.load_level_rules(3, **level_tables(**tables))


def test_shared_references_are_explicit(character):
    character.resources = {}
    character.references = {"action_skill": "fixture_shared_skill",
                            "skill_switching": ["3", "", "", "", "", "fixture_shared_switch", "false", "false"]}
    character.identity["identity_character_id"] = "41"
    row = values.build_character_row(character.template, identity=character.identity,
                                     resources=character.resources, references=character.references)
    assert row[8] == "fixture_shared_skill"
    assert row[9:17] == character.references["skill_switching"]
    assert row[17:25] == ["(None)", "", "(None)", "(None)", "(None)", "(None)", "(None)", "(None)"]
    assert row[27:29] == ["41", "(None)"]
    with pytest.raises(DraftError, match="同属性、同星级"):
        values.build_character_row(template_row(4, 1), identity=character.identity,
                                   resources=character.resources, references=character.references)
