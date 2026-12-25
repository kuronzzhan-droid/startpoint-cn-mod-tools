import json
from copy import deepcopy

import pytest

from wf.studio.corridor import locales_projection as locales


@pytest.mark.parametrize(("key", "client_key"), [
    ("rogue.relic.r999.name", "relic.r999.name"),
    ("rogue.supply.s999.name", "fixture.supply.s999"),
    ("rogue.event.e999.option.0", "event.e999.option.0"),
    ("rogue.shop.s999.name", "fixture.shop.s999"),
    ("rogue.theme.t999.name", "fixture.theme.t999"),
    ("rogue.endless.d999.name", "fixture.endless.d999"),
])
def test_deterministic_sources_and_client_table_readback(key, client_key):
    pair = {"zh": "<b>获得 {0}</b>", "en": "<b>Gain {0}</b>"}
    legacy = {"zh": {key: pair["zh"]}, "en": {key: pair["en"]}}
    bindings = {} if key.startswith(("rogue.relic.", "rogue.event.")) else {key: client_key}
    result = locales.project(legacy, client_bindings=bindings)
    assert result.issues == ()
    assert result == locales.project(dict(reversed(list(legacy.items()))), client_bindings=bindings)
    assert json.loads(result.legacy) == legacy
    assert locales.lookup_client({}, client_key, "en") == client_key
    assert locales.lookup_client(json.loads(result.client), client_key, "en", ["5"]) == "<b>Gain 5</b>"
    assert locales.lookup_client(json.loads(result.client), client_key, "zh", ["5"]) == "<b>获得 5</b>"


def test_story_options_follow_stable_keys_and_named_placeholders():
    pair = {"zh": "金币 {gold}", "en": "{gold} gold"}
    options = [{"key": "leave", "label": {"zh": "离开", "en": "Leave"}, "result": {"zh": "", "en": ""}},
               {"key": "buy", "label": {"zh": "买", "en": "Buy"}, "result": pair}]
    stories = {"rogue.event.e999.story": {"title": pair, "body": pair, "options": options}}
    result = locales.project({}, stories=stories, story_order={"rogue.event.e999.story": ["buy", "leave"]})
    assert not result.issues
    assert json.loads(result.stories)["rogue.event.e999.story"]["options"] == options[::-1]
    assert stories["rogue.event.e999.story"]["options"] == options
    assert result == locales.project({}, stories=stories, story_order={"rogue.event.e999.story": ["buy", "leave"]})


def test_legacy_options_keep_both_languages_with_the_stable_id():
    prefix = "rogue.event.e999.option."
    legacy = {"zh": {prefix + "0": "买", prefix + "1": "走"}, "en": {prefix + "0": "Buy", prefix + "1": "Leave"}}
    before = deepcopy(legacy)
    reordered = locales.reorder_legacy_options(legacy, "e999", ["buy", "leave"], ["leave", "buy"])
    assert json.loads(locales.project(reordered).client)["event.e999.option.0"] == ["走", "Leave"]
    assert legacy == before
    with pytest.raises(ValueError):
        locales.reorder_legacy_options(legacy, "e999", ["buy", "leave"], ["buy", "buy"])


def test_diagnostics_include_conflicting_sources_and_invalid_bilingual_data():
    legacy = {
        "zh": {"rogue.relic.r999.name": "<b>{0}</b>", "rogue.event.e999.title": "{0}", "missing": "缺"},
        "en": {"rogue.relic.r999.name": "<i>{1}</i>", "rogue.event.e999.title": "{0}"},
    }
    result = locales.project(legacy, client_bindings={"rogue.event.e999.title": "relic.r999.name"})
    issues = {issue.code: issue for issue in result.issues}
    assert set(issues) == {"language_keys", "placeholders", "control_markers", "key_conflict"}
    assert set(issues["key_conflict"].sources) == {
        "locales_v3.json:rogue.relic.r999.name", "locales_v3.json:rogue.event.e999.title",
    }
    assert "relic.r999.name" not in json.loads(result.client)


def test_unknown_client_bindings_do_not_guess_target_keys():
    result = locales.project({"zh": {"rogue.supply.test": "补给"}, "en": {"rogue.supply.test": "Supply"}})
    assert result.unmapped == ("rogue.supply.test",)
    assert json.loads(result.client) == {}
