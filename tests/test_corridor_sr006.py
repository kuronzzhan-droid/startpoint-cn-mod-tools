from copy import deepcopy

import pytest

from tests.test_corridor_source_map import _service, config, rule_target  # shared C01 pytest fixtures
from wf.studio.corridor import sr006
from wf.studio.corridor.store import ConflictError, StoreError

EFFECT = {"channel": "damage_type", "target": "power_flip", "growth": "INC", "base": "6000",
          "unit": "bps", "stack_op": "sum_copies_same_channel", "q_growth": "linear",
          "scope": "self_party", "reset": "permanent"}
SUPPLY = dict(EFFECT, channel="combo_instant", target="self", growth="CNT", base="50", unit="combo")


@pytest.fixture
def draft():
    config = {"relics": [{"relic_id": "C01", "required_hook": "relic-v6:C01",
                         "name": "弹射核心", "desc": "强化弹射", "rarity": "common",
                         "modes": ["fixed", "all", "solo", "coop"], "enabled": True,
                         "native": [], "fields": [], "effect_rows": [deepcopy(EFFECT)]}],
              "supplies": {"start_slots": 3, "use_interval_frames": 30},
              "economy": {"relic_prices": {"common": 150}, "supply_prices": {"common": 40},
                          "duplicate_markup_bps": 2500}}
    table = {"entries": [
        {"id": "C01", "kind": "relic", "name": "弹射核心", "rarity": "common", "modes": "all",
         "effects": [deepcopy(EFFECT)], "source_limits": ["pack"], "shop_buyable": True},
        {"id": "SP03", "kind": "supply", "name": "连击药", "rarity": "common", "modes": "all",
         "use": "battle", "effects": [deepcopy(SUPPLY)], "source_limits": ["shop"], "shop_buyable": True},
    ]}
    inputs = {"relics_v6": config, "effects_v6": table, "locales": {"zh": {}, "en": {}}}
    return {"revision": 7, "source": {"rule_target": {"identity": "fixture"}},
            "data": {"effective_inputs": inputs},
            "lifecycle": {"tombstones": [{"kind": "relic", "id": "RET01"}]}}


@pytest.mark.parametrize(("kind", "template", "new_id", "channel"), [
    ("relic", "C01", "TEST01", "damage_type"), ("supply", "SP03", "SP28", "combo_instant"),
])
def test_create_candidate_from_existing_channel(draft, kind, template, new_id, channel):
    base = deepcopy(draft["data"]["effective_inputs"])
    sr006.apply(draft, {"op": "sr006.create", "kind": kind, "id": new_id, "template": template})
    view = sr006.catalog(draft, base)
    item = next(item for item in view["items"] if item["id"] == new_id)
    assert item["entry"]["effects"][0]["channel"] == channel
    assert any(f["related_ids"] == ["unknown_client_id"] for f in item["findings"])


def test_save_effect_without_narrowing_decimal_or_touching_other_inputs(draft):
    inputs = draft["data"]["effective_inputs"]
    base = deepcopy(inputs)
    row = dict(EFFECT, base="900719925474099312345")
    sr006.apply(draft, {"op": "sr006.update", "kind": "relic", "id": "C01", "entry": {"effects": [row]}})
    assert inputs["effects_v6"]["entries"][0]["effects"] == [row]
    assert inputs["effects_v6"]["entries"][1] == base["effects_v6"]["entries"][1]
    assert inputs["relics_v6"]["relics"][0]["effect_rows"] == [EFFECT]


@pytest.mark.parametrize("new_id", ["C01", "RET01"])
def test_duplicate_or_retired_id_rejected_atomically(draft, new_id):
    before = deepcopy(draft)
    with pytest.raises(sr006.EditError):
        sr006.apply(draft, {"op": "sr006.create", "kind": "relic", "id": new_id, "template": "C01"})
    assert before == draft


def test_unknown_hook_channel_and_inert_source_restriction_are_blocking(draft):
    base = deepcopy(draft["data"]["effective_inputs"])
    sr006.apply(draft, {"op": "sr006.update", "kind": "relic", "id": "C01",
                        "definition": {"required_hook": "other:unknown"},
                        "entry": {"source_limits": ["event"], "effects": [dict(EFFECT, channel="unknown")]}})
    findings = sr006.findings(draft, base)
    assert {f["related_ids"][0] for f in findings} >= {"unknown_hook", "unknown_channel", "source_not_consumed"}


def test_translations_use_c03_placeholders(draft):
    base = deepcopy(draft["data"]["effective_inputs"])
    sr006.apply(draft, {"op": "sr006.update", "kind": "relic", "id": "C01",
                        "texts": {"name": {"zh": "累计 {0}", "en": "Total {1}"}}})
    assert any(f["related_ids"] == ["locale:placeholders"] for f in sr006.findings(draft, base))


def test_fixed_battle_interval_and_supply_capacity(draft):
    base = deepcopy(draft["data"]["effective_inputs"])
    sr006.apply(draft, {"op": "sr006.capacity", "start_slots": 4, "use_interval_frames": 25})
    data = sr006.catalog(draft, base)
    assert data["capacity"]["start_slots"] == 4
    assert any(f["related_ids"] == ["client_interval"] for f in data["findings"])


def test_existing_supply_target_change_uses_candidate_only(draft):
    base = deepcopy(draft["data"]["effective_inputs"])
    sr006.apply(draft, {"op": "sr006.update", "kind": "supply", "id": "SP03",
                        "entry": {"effects": [dict(SUPPLY, target="room")]}})
    assert any(f["pointer"].endswith("/effects/0/channel") and
               f["related_ids"] == ["unknown_channel"] for f in sr006.findings(draft, base))


def test_native_damage_and_ticket_basis_points_must_agree(draft):
    rel = draft["data"]["effective_inputs"]["relics_v6"]["relics"][0]
    native = {"effect": "power_flip", "base": "0.6", "value": "0.6", "growth": "INC"}
    rel["native"] = [native]
    base = deepcopy(draft["data"]["effective_inputs"])
    sr006.apply(draft, {"op": "sr006.update", "kind": "relic", "id": "C01",
                        "entry": {"effects": [dict(EFFECT, base="7000")]}})
    assert any(f["related_ids"] == ["ticket_native_mismatch"] for f in sr006.findings(draft, base))
    sr006.apply(draft, {"op": "sr006.update", "kind": "relic", "id": "C01",
                        "definition": {"native": [dict(native, base="0.7", value="0.7")]}})
    assert not sr006.findings(draft, base)


def test_supply_text_requires_explicit_client_binding(draft):
    base = deepcopy(draft["data"]["effective_inputs"])
    sr006.apply(draft, {"op": "sr006.update", "kind": "supply", "id": "SP03",
                        "texts": {"name": {"zh": "连击 {0}", "en": "Combo {0}"}}})
    assert [f["related_ids"] for f in sr006.findings(draft, base)] == [["locale:client_binding"]]


def test_sr006_route_uses_revision_and_keeps_legacy_drafts(config, rule_target):
    old = _service(config)
    assert old.get_sr006({}) == {"available": False, "revision": 1}
    service = type(old)(app=None, config=config, rule_target=rule_target)
    service.import_source({}, {"revision": 1})
    catalogue = service.get_sr006({})
    assert catalogue["available"] and catalogue["revision"] == 2
    cmd = {"op": "sr006.create", "kind": "supply", "id": "SP28", "template": "SP01"}
    saved = service.commands({}, {"revision": 2, "commands": [cmd]})
    assert saved["revision"] == 3 and saved["results"][0]["id"] == "SP28"
    findings = service.validation(service.workspace())["findings"]
    assert any(f["entity_id"] == "SP28" and f["related_ids"] == ["unknown_client_id"] for f in findings)
    with pytest.raises(ConflictError):
        service.commands({}, {"revision": 2, "commands": [cmd]})
    assert service.get_sr006({})["revision"] == 3


def test_sr006_edit_rechecks_target_and_does_not_commit_on_drift(config, rule_target):
    from tests.test_corridor_source_map import EFFECTS

    service = _service(config, rule_target)
    before = service.workspace()
    rule_target.resolve_input(EFFECTS).write_bytes(b"{}")
    with pytest.raises(StoreError, match="SHA-256"):
        service.commands({}, {"revision": 1, "commands": [
            {"op": "sr006.update", "kind": "supply", "id": "SP01", "entry": {"name": "draft"}},
        ]})
    assert service.workspace() == before
