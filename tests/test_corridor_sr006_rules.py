"""Run C05 witnesses through the C02 oracle on the pinned offline engines."""
from copy import deepcopy
from dataclasses import replace
import gzip
import json
import os
from pathlib import Path

import pytest

from wf.studio.corridor import sr006
from wf.studio.corridor.oracle import compare_case, compare_draft
from wf.studio.corridor.runner.inputs import read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs
from wf.studio.corridor.source_map import project_effective_inputs

WITNESS = Path(__file__).parent / "corridor_cases/sr006/witness.cjs"
LOCK = os.getenv("WF_CORRIDOR_ORACLE_LOCK")

ADAPTER = """
const sr006Prior = globalThis.__wf_dispatch;
globalThis.__wf_dispatch = (op, raw) => {
  if (op !== 'sr006_witness' && op !== 'room_sr006_witness') return sr006Prior(op, raw);
  return JSON.stringify(sr006Witness(globalThis.__wf_internal.makeRequire('/wf/out/lib'), JSON.parse(raw).draft));
};
"""


@pytest.fixture(scope="module")
def oracle_inputs():
    if not LOCK:
        pytest.skip("WF_CORRIDOR_ORACLE_LOCK must pin the C02 manifests and PC DLL")
    return json.loads(Path(LOCK).read_text(encoding="utf-8-sig"))


def load_engines(cfg, lane):
    bundle = read_bundle(lane=lane, **cfg[lane])
    # Test instrumentation is appended in memory after the C02 artifact check.
    source = gzip.decompress(bundle.source_gzip) + b"\n" + WITNESS.read_bytes() + b"\n" + ADAPTER.encode()
    return replace(bundle, source_gzip=gzip.compress(source, mtime=0)), QuickJs(**cfg["quickjs"])


@pytest.fixture(scope="module")
def engines(oracle_inputs):
    return load_engines(oracle_inputs, "solo")


def case(body, lane="solo"):
    op = "room_sr006_witness" if lane == "room" else "sr006_witness"
    return {"id": "sr006-witness", "seed": 606, "now_ms": 1760000000000,
            "steps": [{"op": op, "body": body}]}


def result_value(result):
    assert result["matched"], {key: value for key, value in result.items() if key != "steps"}
    return result["steps"][0]["value"]


@pytest.mark.parametrize("lane", ["solo", "room"])
def test_sr006_product_node_quickjs_ticket_catalogue_and_settlement(oracle_inputs, lane):
    bundle, quickjs = load_engines(oracle_inputs, lane)
    value = result_value(compare_case(bundle, case({}, lane), quickjs))
    relic, supply, catalogue = value["relic"], value["supply"], value["catalogue"]
    assert len(catalogue["relics"]) == 93 and len(catalogue["supplies"]) == 27
    assert value["endless"]["offers"] == [[], ["Z01", "Z02"]]
    assert [quote["price"] for quote in relic["quotes"]] == [150, 188, 225]
    assert relic["card"]["effect_rows"] == relic["ticket"]["behaviors"][0]["effects"]
    assert supply["ticket"]["sha256"] == supply["replayHash"] == supply["settlement"]["supply_ticket"]
    assert supply["ticket"]["prebattle"][0]["element"] == 4
    assert supply["ticket"]["battle"][0]["effects"][0]["value"] == "50"
    assert supply["duplicateUse"] == "SR006_SUPPLY_USAGE_INVALID"
    assert supply["replayCommit"] == "SR006_SUPPLY_INVENTORY_CHANGED"
    assert supply["shop"]["fullShopError"] == "SR006_SHOP_REPLACEMENT_REQUIRED"
    assert supply["shop"]["fullShopGold"] == supply["shop"]["beforeGold"]
    assert supply["shop"]["beforeGold"] - supply["shop"]["afterGold"] == supply["shop"]["stock"]["price"]


@pytest.mark.parametrize("register", [False, True], ids=["engine-catalog", "fixture-registration"])
def test_sr006_c01_c02_projection_of_new_relic_and_supply(engines, tmp_path, register):
    from tests.test_corridor_source_map import EFFECTS, RELICS, _write_lock
    from wf.studio.corridor.jsonio import sha256
    from wf.studio.corridor.layout import RuleTarget
    from wf.studio.corridor.source_map import load_rule_target

    bundle, quickjs = engines
    baseline = result_value(compare_case(bundle, case({}), quickjs))["catalogue"]
    config = {"relics": baseline["relics"], "supplies": baseline["capacity"]}
    js = "out/lib/rogue-relic-rules-v6.js"
    raw = {RELICS: json.dumps(config).encode(),
           EFFECTS: json.dumps(baseline["table"]).encode(), js: b"// fixture lock seam\n"}
    root = tmp_path / "inputs"
    for key, content in raw.items():
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    target = RuleTarget(tmp_path / "rules-lock.json", tmp_path / "target.json", lambda key: root / key)
    _write_lock(target, files={key: sha256(content) for key, content in raw.items()}, metadata={
        "schema_version": 1, "content_version": bundle.identity["content_version"], "profile": bundle.identity["profile"],
        "compiler_version": "fixture-v1", "data_files": {"relics_v6": RELICS, "effects_v6": EFFECTS},
        "consumers": {name: {"package_id": "fixture", "package_sha256": "2" * 64,
                             "flags": {}, "capabilities": [], "verified_fields": []}
                      for name in ("node", "solo_vm", "room_vm", "client")},
    })
    locked = load_rule_target(target)
    draft = {"revision": 9, "source": {"rule_target": locked.pin}, "data": {"effective_inputs": deepcopy(locked.data)}}
    sr006.apply(draft, {"op": "sr006.create", "kind": "relic", "id": "TEST01", "template": "C01"})
    sr006.apply(draft, {"op": "sr006.create", "kind": "supply", "id": "SP28", "template": "SP03"})
    blocks = [f for f in sr006.findings(draft, locked.data) if f["related_ids"] == ["unknown_client_id"]]
    assert {f["entity_id"] for f in blocks} == {"TEST01", "SP28"}
    projected = project_effective_inputs(draft, target)
    overlay = {"relic": json.loads(projected[RELICS])["relics"][-1],
               "entries": json.loads(projected[EFFECTS])["entries"][-2:], "registerSupplyFixture": register}

    def bundle_for_inputs(*, revision, rule_target, inputs):
        assert revision == 9 and rule_target == locked.pin and inputs == projected
        return replace(bundle, rules_id=rule_target["rules_id"])

    result = compare_draft(draft, target, case({"draft": overlay}), quickjs, bundle_for_inputs=bundle_for_inputs)
    assert result["revision"] == draft["revision"]
    assert result["rule_target_identity"] == locked.pin["identity"]
    assert result["effective_input_sha256"] == {key: sha256(value) for key, value in projected.items()}
    value = result_value(result)
    assert value["relic"]["ticket"]["behaviors"][0]["required_hook"] == "relic-v6:TEST01"
    assert value["relic"]["card"]["effect_rows"][0]["value"] == "12000"
    slot = value["supply"]["ticket"]["battle"][0]
    assert slot["supply_id"] == ("SP28" if register else "SP03")
    assert slot["effects"][0]["value"] == "50"
    assert value["supply"]["draftRegistrationError"] == (None if register else "SR006_SUPPLY_MODE_LOCKED")
