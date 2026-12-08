"""Editor form progress and read-only C02 growth previews."""
from copy import deepcopy

from test_studio_character_authoring import DONOR, T, member_name, put
from test_studio_character_values import leaf, ordered

from test_studio_character_authoring import CREATE, IDENTITY, SPEECH, SUBJECT, _response, formal_authoring  # noqa: F401


def test_native_templates_and_growth_preview_do_not_reserve_identity(formal_authoring):
    app = formal_authoring.new_app()
    templates = _response(app, "GET", CREATE + "/templates")["templates"]
    assert {"id": "123", "name": "Donor", "code": "fixture_original", "element": 0, "rarity": 3} in templates
    base = deepcopy(formal_authoring.data["base"])
    base["growth"]["overrides"] = [[42, 777, 123]]
    result = _response(app, "POST", CREATE + "/growth", {**IDENTITY, "base": base})
    assert len(result["levels"]) == 100
    assert result["levels"][41] == [42, 777, 123]
    assert result["levels"][79] == [80, 800, 210]
    assert app.ops.store.load(IDENTITY["characterId"]) is None


def test_editor_can_save_and_resume_incomplete_values_without_publishing_stale_candidate(formal_authoring):
    app = formal_authoring.new_app()
    inputs = deepcopy(formal_authoring.data)
    saved = _response(app, "POST", CREATE, {**IDENTITY, "inputs": inputs})["changeset"]
    partial = deepcopy(inputs["base"])
    partial["growth"]["samples"] = [[1, 100, None]]
    body = {**IDENTITY, "expectedRevision": saved["revision"], "inputs": {"base": partial}}
    _response(app, "POST", CREATE, body, status=400)
    assert _response(app, "GET", SUBJECT)["changeset"] == saved

    pending = _response(app, "POST", CREATE, {**body, "allowIncomplete": True})["changeset"]
    assert pending["revision"] > saved["revision"]
    assert pending["characterCreate"] == saved["characterCreate"]
    assert pending["characterAuthoring"]["input"] == saved["characterAuthoring"]["input"]
    assert pending["characterAuthoring"]["baseInputs"] == saved["characterAuthoring"]["baseInputs"]
    assert pending["characterAuthoring"]["progress"]["base"] == partial
    assert _response(app, "GET", SUBJECT)["changeset"] == pending
    _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": pending["revision"]}, status=400)
    _response(app, "POST", CREATE, {**body, "allowIncomplete": True}, status=400)

    corrected = _response(app, "POST", CREATE, {**IDENTITY, "expectedRevision": pending["revision"],
                          "inputs": {"base": inputs["base"]}, "allowIncomplete": True})["changeset"]
    assert "progress" not in corrected["characterAuthoring"]
    assert corrected["revision"] > pending["revision"]
    voice = _response(app, "POST", f"/api/drafts/{IDENTITY['characterId']}/speech", SPEECH)["changeset"]
    assert _response(app, "POST", SUBJECT + "/replay", {"expectedRevision": voice["revision"]})["members"]


def seed_native_mana(case):
    nodes = {
        "1": leaf([["246213", "5", "10", "ss", "2", "(None)"]]),
        "2": leaf([["246214", "5", "15", "qwa", "0", "246213"]]),
        "3": leaf([["246215", "5", "20", "ss", "0", "246214"]]),
        "4": leaf([["246216", "5", "25", "", "0", "246215"]]),
    }
    raw = ordered({DONOR: ordered({"1": ordered(nodes)})})
    put(case.cfg.store_dir, member_name("common", T.MANA_BOARD), raw)


def test_catalog_reports_caps_and_only_observed_native_mana_paths(formal_authoring):
    seed_native_mana(formal_authoring)
    app = formal_authoring.new_app()
    catalog = _response(app, "GET", CREATE + "/templates")
    assert catalog["growthCaps"] == {"3": 100, "5": 120}
    assert catalog["manaPaths"] == ["", "qwa", "ss"]
    assert app.ops.store.load(IDENTITY["characterId"]) is None
